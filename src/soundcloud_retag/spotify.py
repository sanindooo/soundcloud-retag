"""Minimal Spotify Web API client.

Two things changed in Spotify's February 2026 API revision, and both bite here:

1. `/playlists/{id}/tracks` was removed and renamed to `/playlists/{id}/items`.
   The old path now returns 403, and the `tracks` field is stripped from the
   playlist object entirely.
2. `/playlists/{id}/items` requires *user* authentication — a Client Credentials
   token gets 401 "Valid user authentication required".

So we use the Authorization Code flow against the /items endpoint.
See https://developer.spotify.com/documentation/web-api/references/changes/february-2026
"""

import re
import time
from pathlib import Path
from typing import Any

import httpx

from .auth import get_user_token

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
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        token_cache_path: Path,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._token_cache_path = token_cache_path
        self._token = ""
        self._http = httpx.Client(timeout=30.0)
        self._artist_genre_cache: dict[str, list[str]] = {}

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "SpotifyClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _authorize(self, reauthenticate: bool = False) -> str:
        if self._token and not reauthenticate:
            return self._token
        self._token = get_user_token(
            self._client_id,
            self._client_secret,
            self._redirect_uri,
            self._token_cache_path,
            reauthenticate=reauthenticate,
        )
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
                self._authorize(reauthenticate=True)
                continue
            if response.status_code in (401, 403) and attempt >= 1:
                raise SystemExit(
                    f"Spotify returned {response.status_code} for {url}.\n"
                    "Check that your redirect URI is saved in the app settings, "
                    "then run `retag login --force`."
                )
            if response.status_code == 404:
                raise SystemExit(
                    "Spotify returned 404 — that playlist ID does not resolve for your account."
                )
            response.raise_for_status()
            return response.json()
        raise SystemExit("Spotify kept rate-limiting us; try again shortly.")

    def playlist_name(self, playlist_id: str) -> str:
        return self._get(f"{API}/playlists/{playlist_id}", {"fields": "name"}).get("name", "")

    def playlist_tracks(self, playlist_id: str) -> list[dict[str, Any]]:
        """Every track object in the playlist, following pagination."""
        return [track for _added_at, track in self.playlist_entries(playlist_id)]

    def playlist_entries(self, playlist_id: str) -> list[tuple[str, dict[str, Any]]]:
        """(added_at, track) for every track in the playlist, following pagination.

        Uses /items — /tracks was removed in the February 2026 API revision.
        """
        collected: list[tuple[str, dict[str, Any]]] = []
        url = f"{API}/playlists/{playlist_id}/items"
        params: dict[str, Any] | None = {"limit": 100}
        while url:
            page = self._get(url, params)
            for entry in page.get("items", []):
                # Feb 2026: the payload moved from entry["track"] to entry["item"],
                # and entry["track"] is now a boolean type-discriminator.
                candidate = entry.get("item")
                if not isinstance(candidate, dict):
                    candidate = entry.get("track")
                if not isinstance(candidate, dict):
                    continue
                if candidate.get("type") not in (None, "track"):
                    continue  # skip podcast episodes
                if candidate.get("id"):
                    collected.append((entry.get("added_at") or "", candidate))
            url = page.get("next") or ""
            params = None
        return collected

    def my_playlists(self) -> dict[str, str]:
        """{name: id} for every playlist in the user's library."""
        found: dict[str, str] = {}
        url = f"{API}/me/playlists"
        params: dict[str, Any] | None = {"limit": 50}
        while url:
            page = self._get(url, params)
            for playlist in page.get("items", []):
                if playlist and playlist.get("name") not in found:
                    found[playlist["name"]] = playlist["id"]
            url = page.get("next") or ""
            params = None
        return found

    def _post(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        for _attempt in range(5):
            response = self._http.post(
                url, json=payload, headers={"Authorization": f"Bearer {self._authorize()}"}
            )
            if response.status_code == 429:
                time.sleep(float(response.headers.get("Retry-After", "2")) + 1)
                continue
            if response.status_code == 403:
                raise SystemExit(
                    f"Spotify returned 403 for {url}: {response.text}\n"
                    "If it says 'Insufficient client scope', run `retag login --force`."
                )
            response.raise_for_status()
            return response.json()
        raise SystemExit("Spotify kept rate-limiting us; try again shortly.")

    def create_playlist(self, name: str) -> str:
        """Create a private playlist and return its ID.

        Feb 2026: POST /users/{id}/playlists was replaced by POST /me/playlists.
        """
        return self._post(f"{API}/me/playlists", {"name": name, "public": False})["id"]

    def add_to_playlist(self, playlist_id: str, uris: list[str]) -> None:
        for start in range(0, len(uris), 100):
            self._post(f"{API}/playlists/{playlist_id}/items", {"uris": uris[start : start + 100]})

    # NOTE: artist genres are gone. Spotify removed the `genres` field from the
    # artist object in the Feb 2026 revision, and /artists?ids= (batch) now 403s
    # for development-mode apps. Genre comes from genre.GenreResolver instead.
