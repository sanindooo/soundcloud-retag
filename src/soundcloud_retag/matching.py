"""Match local audio files against the tracks in a Spotify playlist."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz, process

from .naming import (
    AUDIO_EXTENSIONS,
    normalise_for_matching,
    split_uploader_and_title,
    strip_duplicate_suffix,
)

CONFIDENT_SCORE = 88.0
REVIEW_SCORE = 68.0


@dataclass
class SpotifyTrack:
    track_id: str
    title: str
    artists: list[str]
    primary_artist_id: str
    album: str
    release_date: str
    artwork_url: str
    genres: list[str] = field(default_factory=list)

    @property
    def artist_display(self) -> str:
        return ", ".join(self.artists)

    @property
    def match_keys(self) -> list[str]:
        primary = self.artists[0] if self.artists else ""
        return [
            normalise_for_matching(f"{primary} {self.title}"),
            normalise_for_matching(self.title),
            normalise_for_matching(f"{self.artist_display} {self.title}"),
        ]


@dataclass
class MatchResult:
    path: Path
    track: SpotifyTrack | None
    score: float
    confidence: str  # confident | review | unmatched


def build_track(raw: dict[str, Any]) -> SpotifyTrack:
    artists = raw.get("artists") or []
    album = raw.get("album") or {}
    images = album.get("images") or []
    return SpotifyTrack(
        track_id=raw["id"],
        title=raw.get("name", ""),
        artists=[a.get("name", "") for a in artists if a.get("name")],
        primary_artist_id=(artists[0].get("id", "") if artists else ""),
        album=album.get("name", ""),
        release_date=album.get("release_date", ""),
        artwork_url=(images[0].get("url", "") if images else ""),
    )


def collect_audio_files(music_dir: Path) -> list[Path]:
    return sorted(
        path
        for path in music_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS
    )


def _candidate_queries(path: Path) -> list[str]:
    stem = strip_duplicate_suffix(path.stem)
    uploader, title = split_uploader_and_title(stem)
    queries = [normalise_for_matching(title)]
    if uploader:
        queries.append(normalise_for_matching(f"{uploader} {title}"))
    queries.append(normalise_for_matching(stem))
    return [q for q in dict.fromkeys(queries) if q]


def match_files(paths: list[Path], tracks: list[SpotifyTrack]) -> list[MatchResult]:
    """Greedy best-match, one Spotify track consumed per file."""
    lookup: dict[str, SpotifyTrack] = {}
    for track in tracks:
        for key in track.match_keys:
            lookup.setdefault(key, track)

    scored: list[tuple[float, Path, SpotifyTrack]] = []
    for path in paths:
        best_score = 0.0
        best_track: SpotifyTrack | None = None
        for query in _candidate_queries(path):
            hit = process.extractOne(query, lookup.keys(), scorer=fuzz.token_set_ratio)
            if hit and hit[1] > best_score:
                best_score, best_track = float(hit[1]), lookup[hit[0]]
        if best_track:
            scored.append((best_score, path, best_track))

    scored.sort(key=lambda row: row[0], reverse=True)
    claimed_tracks: set[str] = set()
    resolved: dict[Path, MatchResult] = {}
    for score, path, track in scored:
        if path in resolved or track.track_id in claimed_tracks:
            continue
        confidence = (
            "confident" if score >= CONFIDENT_SCORE
            else "review" if score >= REVIEW_SCORE
            else "unmatched"
        )
        if confidence != "unmatched":
            claimed_tracks.add(track.track_id)
        resolved[path] = MatchResult(
            path=path,
            track=track if confidence != "unmatched" else None,
            score=score,
            confidence=confidence,
        )

    for path in paths:
        resolved.setdefault(path, MatchResult(path=path, track=None, score=0.0, confidence="unmatched"))
    return [resolved[path] for path in paths]
