"""Genre lookup.

Spotify removed `genres` from the artist object in the February 2026 API
revision — the field is simply absent now, on both /artists and /search. So
genre has to come from somewhere else. Deezer needs no auth and no API key,
which makes it the cheapest usable source, though its genres are coarse
("Dance" covers most of this library).

Anything already in the CSV plan wins over a lookup, so you can correct genres
by hand and re-run.
"""

import json
from pathlib import Path

import httpx

DEEZER_SEARCH = "https://api.deezer.com/search"
DEEZER_ALBUM = "https://api.deezer.com/album/{album_id}"


class GenreResolver:
    def __init__(self, cache_path: Path) -> None:
        self._cache_path = cache_path
        self._cache: dict[str, list[str]] = {}
        if cache_path.exists():
            try:
                self._cache = json.loads(cache_path.read_text())
            except json.JSONDecodeError:
                self._cache = {}
        self._http = httpx.Client(timeout=20.0)

    def close(self) -> None:
        self._http.close()
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._cache_path.write_text(json.dumps(self._cache, indent=1, ensure_ascii=False))

    def lookup(self, artist: str, title: str) -> list[str]:
        key = f"{artist}|{title}".lower()
        if key in self._cache:
            return self._cache[key]
        genres: list[str] = []
        try:
            response = self._http.get(
                DEEZER_SEARCH,
                params={"q": f'artist:"{artist}" track:"{title}"', "limit": 1},
            )
            hits = (response.json() or {}).get("data") or []
            if hits:
                album_id = (hits[0].get("album") or {}).get("id")
                if album_id:
                    album = self._http.get(DEEZER_ALBUM.format(album_id=album_id)).json()
                    genres = [
                        entry["name"]
                        for entry in ((album.get("genres") or {}).get("data") or [])
                        if entry.get("name")
                    ]
        except (httpx.HTTPError, json.JSONDecodeError, KeyError, TypeError):
            genres = []
        self._cache[key] = genres
        return genres
