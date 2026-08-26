"""Minimal Spotify Web API client using the Client Credentials flow.

Client Credentials is enough to read a *public* playlist and the artist objects
that carry genre. It needs no redirect URI and no user login. If the playlist is
private, Spotify returns 404 here — make it public, or share it via link.
"""

import base64
import re
import time
from typing import Any

import httpx

API = "https://api.spotify.com/v1"
TOKEN_URL = "https://accounts.spotify.com/api/token"

PLAYLIST_ID_PATTERN = re.compile(r"playlist[/:]([A-Za-z0-9]{22})")


def extract_playlist_id(playlist_url: str) -> str:
    """Accept a share link, a spotify: URI, or a bare 22-char ID."""
    candidate = playlist_url.strip()
    match = PLAYLIST_ID_PATTERN.search(candidate)
    if match:
        return match.group(1)
    if re.fullmatch(r"[A-Za-z0-9]{22}", candidate):
        return candidate
    raise SystemExit(f"Could not read a playlist ID from: {playlist_url!r}")


class SpotifyClient:
    def __init__(self, client_id: str, client_secret: str) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._token = ""
        self._token_expires_at = 0.0
        self._http = httpx.Client(timeout=30.0)
        self._artist_genre_cache: dict[str, list[str]] = {}

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "SpotifyClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _authorize(self) -> str:
        if self._token and time.time() < self._token_expires_at - 60:
            return self._token
        basic = base64.b64encode(
            f"{self._client_id}:{self._client_secret}".encode()
        ).decode()
        response = self._http.post(
            TOKEN_URL,
            data={"grant_type": "client_credentials"},
            headers={"Authorization": f"Basic {basic}"},
        )
        if response.status_code != 200:
            raise SystemExit(
                f"Spotify auth failed ({response.status_code}). "
                f"Check SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET. Body: {response.text[:300]}"
            )
        payload = response.json()
        self._token = payload["access_token"]
        self._token_expires_at = time.time() + payload.get("expires_in", 3600)
        return self._token

    def _get(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        for attempt in range(5):
            response = self._http.get(
                url,
                params=params,
                headers={"Authorization": f"Bearer {self._authorize()}"},
            )
            if response.status_code == 429:
                time.sleep(float(response.headers.get("Retry-After", "2")) + 1)
                continue
            if response.status_code == 401 and attempt == 0:
                self._token = ""
                continue
            if response.status_code == 404:
                raise SystemExit(
                    "Spotify returned 404. The playlist is most likely private — "
                    "Client Credentials can only read public playlists. "
                    "Set it to public (or 'anyone with the link') and retry."
                )
            response.raise_for_status()
            return response.json()
        raise SystemExit("Spotify kept rate-limiting us; try again shortly.")

    def playlist_name(self, playlist_id: str) -> str:
        return self._get(f"{API}/playlists/{playlist_id}", {"fields": "name"}).get("name", "")

    def playlist_tracks(self, playlist_id: str) -> list[dict[str, Any]]:
        """Every track object in the playlist, following pagination."""
        collected: list[dict[str, Any]] = []
        url = f"{API}/playlists/{playlist_id}/tracks"
        params: dict[str, Any] | None = {"limit": 100, "additional_types": "track"}
        while url:
            page = self._get(url, params)
            for item in page.get("items", []):
                track = item.get("track")
                if track and track.get("id"):
                    collected.append(track)
            url = page.get("next") or ""
            params = None
        return collected

    def artist_genres(self, artist_ids: list[str]) -> dict[str, list[str]]:
        """Genres live on the artist object, never on the track. Batched 50 at a time."""
        unknown = [a for a in dict.fromkeys(artist_ids) if a and a not in self._artist_genre_cache]
        for start in range(0, len(unknown), 50):
            batch = unknown[start : start + 50]
            payload = self._get(f"{API}/artists", {"ids": ",".join(batch)})
            for artist in payload.get("artists") or []:
                if artist:
                    self._artist_genre_cache[artist["id"]] = artist.get("genres", [])
        return self._artist_genre_cache
