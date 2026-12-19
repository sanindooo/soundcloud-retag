"""Growth library: sort newly added tracks into per-genre vibe playlists on Spotify.

Each genre has a source playlist the user keeps adding to. `retag grow` takes the
tracks added since a cutoff date, asks Claude which vibes each one fits, and adds
them to playlists named "<prefix> <genre> <vibe>", creating any that are missing.

The sort is written to an editable file before anything touches Spotify, so the
user can move or drop tracks between the preview and the real run. In that file
`"vibes": []` drops a track on purpose; `"vibes": null` means the sort failed and
the real run refuses until it is filled in.
"""

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MODEL = "claude-sonnet-5-5"
BATCH_SIZE = 40
SORT_FORMAT = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "vibes": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}
        },
        "required": ["vibes"],
        "additionalProperties": False,
    },
}


@dataclass(frozen=True)
class Genre:
    key: str
    name: str
    source: str
    vibes: dict[str, str]
    all_playlist: bool = False


@dataclass(frozen=True)
class GrowthConfig:
    prefix: str
    genres: dict[str, Genre] = field(default_factory=dict)


def load_growth(path: Path) -> GrowthConfig:
    if not path.exists():
        raise SystemExit(f"No growth config at {path}. Copy growth.toml.example and fill it in.")
    raw = tomllib.loads(path.read_text())
    genres: dict[str, Genre] = {}
    for entry in raw.get("genre", []):
        key = str(entry.get("key", "")).strip().lower()
        if not key or not entry.get("source") or not entry.get("vibes"):
            raise SystemExit(f"{path}: every [[genre]] needs key, source and vibes.")
        if key in genres:
            raise SystemExit(f"{path}: genre '{key}' is defined twice.")
        genres[key] = Genre(
            key=key,
            name=entry.get("name", key.upper()),
            source=entry["source"],
            vibes=dict(entry["vibes"]),
            all_playlist=bool(entry.get("all", False)),
        )
    return GrowthConfig(prefix=raw.get("prefix", "DJ"), genres=genres)


def playlist_name(prefix: str, genre: Genre, vibe: str) -> str:
    return " ".join(part for part in (prefix, genre.name, vibe) if part)


def new_tracks(entries: list[tuple[str, dict[str, Any]]], since: str) -> list[dict[str, str]]:
    """Tracks added on or after `since` (YYYY-MM-DD), oldest first, each once."""
    seen: set[str] = set()
    picked: list[dict[str, str]] = []
    for added_at, track in sorted(entries, key=lambda pair: pair[0]):
        if added_at[:10] < since or track["id"] in seen:
            continue
        seen.add(track["id"])
        picked.append(
            {
                "id": track["id"],
                "uri": track.get("uri") or f"spotify:track:{track['id']}",
                "artists": ", ".join(artist["name"] for artist in track.get("artists", [])),
                "title": track.get("name", ""),
                "added_at": added_at[:10],
            }
        )
    return picked


def system_prompt(genre: Genre) -> str:
    descriptions = "\n".join(f"- {vibe}: {text}" for vibe, text in genre.vibes.items())
    return f"""You sort {genre.name} tracks into a DJ's vibe playlists.

The vibes, with what each one sounds like:
{descriptions}

Rules:
- Give each track one vibe, or two when it genuinely sits across both. Never more than two.
- Use the vibe names exactly as written above.
- Judge each track on what you know of the track and artist, not on its neighbours.
- If you do not know a track, pick the closest vibe from the artist's usual sound.

Respond with JSON only: {{"vibes": [["<vibe>"], ["<vibe>", "<vibe>"], ...]}}
with exactly one list per track, in the order given."""


def parse_vibes(text: str, count: int, allowed: set[str]) -> list[list[str] | None]:
    """Model reply -> one vibe list per track; None where the reply was unusable."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```")[1].removeprefix("json").strip()
    try:
        rows = json.loads(text).get("vibes", [])
    except (json.JSONDecodeError, AttributeError):
        rows = []
    parsed: list[list[str] | None] = []
    for index in range(count):
        row = rows[index] if index < len(rows) and isinstance(rows[index], list) else []
        vibes = list(dict.fromkeys(v for v in row if isinstance(v, str) and v in allowed))[:2]
        parsed.append(vibes or None)
    return parsed


def classify(tracks: list[dict[str, str]], genre: Genre, api_key: str) -> list[list[str] | None]:
    from anthropic import Anthropic

    client = Anthropic(api_key=api_key)
    allowed = set(genre.vibes)
    result: list[list[str] | None] = []
    for start in range(0, len(tracks), BATCH_SIZE):
        batch = tracks[start : start + BATCH_SIZE]
        listing = "\n".join(
            f"{index + 1}. {track['artists']} - {track['title']}"
            for index, track in enumerate(batch)
        )
        message = client.messages.create(
            model=MODEL,
            max_tokens=4000,
            system=system_prompt(genre),
            messages=[{"role": "user", "content": f"Sort these {len(batch)} tracks:\n\n{listing}"}],
            # Structured output: free-text replies came back wrapped in stray markup.
            output_config={"format": SORT_FORMAT},
        )
        text = "".join(block.text for block in message.content if block.type == "text")
        result.extend(parse_vibes(text, len(batch), allowed))
    return result


def plan_additions(
    sorted_tracks: list[dict[str, Any]],
    genre: Genre,
    prefix: str,
    already_in: dict[str, set[str]],
) -> dict[str, list[str]]:
    """{playlist name: [uri, ...]} to add, skipping tracks a playlist already holds.

    Every vibe playlist appears, even with nothing to add, so the preview shows the
    whole genre. Dropped tracks (`vibes: []`) go nowhere, not even the All playlist.
    """
    plan: dict[str, list[str]] = {}
    names = [playlist_name(prefix, genre, vibe) for vibe in genre.vibes]
    if genre.all_playlist:
        names.insert(0, playlist_name(prefix, genre, "All"))
    for name in names:
        plan[name] = []
    for track in sorted_tracks:
        vibes = track.get("vibes") or []
        targets = [playlist_name(prefix, genre, vibe) for vibe in vibes]
        if vibes and genre.all_playlist:
            targets.insert(0, playlist_name(prefix, genre, "All"))
        for name in targets:
            if track["id"] not in already_in.get(name, set()) and track["uri"] not in plan[name]:
                plan[name].append(track["uri"])
    return plan


def load_sort(path: Path, since: str, track_ids: list[str]) -> list[dict[str, Any]] | None:
    """A saved sort, but only if it covers exactly these tracks from this cutoff."""
    if not path.exists():
        return None
    try:
        saved = json.loads(path.read_text())
    except json.JSONDecodeError:
        return None
    tracks = saved.get("tracks", [])
    if saved.get("since") != since or [t.get("id") for t in tracks] != track_ids:
        return None
    return tracks


def save_sort(path: Path, genre: Genre, since: str, tracks: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"genre": genre.key, "since": since, "vibes": list(genre.vibes), "tracks": tracks}
    path.write_text(json.dumps(payload, indent=1, ensure_ascii=False))


def last_runs(path: Path) -> dict[str, str]:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def record_run(path: Path, genre_key: str, date: str) -> None:
    runs = last_runs(path)
    runs[genre_key] = date
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(runs, indent=1))


def dropped(path: Path, genre_key: str) -> set[str]:
    """Track IDs the user dropped from this genre, so later top-ups skip them."""
    try:
        return set(json.loads(path.read_text()).get(genre_key, []))
    except (FileNotFoundError, json.JSONDecodeError):
        return set()


def record_dropped(path: Path, genre_key: str, track_ids: set[str]) -> None:
    try:
        everything = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        everything = {}
    everything[genre_key] = sorted(set(everything.get(genre_key, [])) | track_ids)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(everything, indent=1))
