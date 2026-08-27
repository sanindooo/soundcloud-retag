"""Load and validate `playlists.toml` — the master playlist plus its vibe splits.

Everything here runs *before* `retag split` touches a single file. A vibe
playlist that does not resolve, or that contains a track the master never had,
means files that can never be copied; finding that out halfway through a 2.3G
copy is worse than finding it out up front.

Two deliberate shapes:

* Parsing failures raise (`ConfigError`) — a malformed config cannot be worked
  around, so the run must stop.
* Spotify findings are *returned* as a `ValidationReport`. A vibe holding three
  tracks the master lacks is a real, expected state of the user's library, and
  the caller wants to report all of them and carry on with the rest, not die on
  the first one.
"""

import tomllib
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .matching import SpotifyTrack, build_track
from .spotify import extract_playlist_id

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "playlists.toml"

TRACK_URL = "https://open.spotify.com/track/{}"


class ConfigError(SystemExit):
    """A `playlists.toml` that cannot be used.

    Subclasses SystemExit to match the rest of the codebase (`spotify.py`,
    `config.Settings.require_credentials`): uncaught, Typer prints the message
    and exits 1 with no traceback, and a caller that wants to handle it can
    still catch `ConfigError` by name.
    """


class _Entry(BaseModel):
    """Shared shape: a Spotify playlist URL and the folder it maps to."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    url: str
    folder: str

    @field_validator("url")
    @classmethod
    def _url_carries_a_playlist_id(cls, value: str) -> str:
        try:
            extract_playlist_id(value)
        except SystemExit as exc:  # extract_playlist_id exits; we want a named field error
            raise ValueError(str(exc)) from exc
        return value

    @field_validator("folder")
    @classmethod
    def _folder_is_a_plain_name(cls, value: str) -> str:
        """Folders are created as siblings of the master, so a name — not a path.

        A `/` or `..` here would let the config write outside the music library.
        """
        if not value:
            raise ValueError("must not be empty")
        if "/" in value or "\\" in value or value in {".", ".."}:
            raise ValueError(f"must be a plain folder name, not a path: {value!r}")
        return value

    @property
    def playlist_id(self) -> str:
        return extract_playlist_id(self.url)


class MasterEntry(_Entry):
    """The one playlist every vibe must be a subset of."""


class VibeEntry(_Entry):
    """A subset of the master, copied into its own sibling folder."""


class SplitConfig(BaseModel):
    """One master, N vibes. `extra="forbid"` so a typo'd `[[vibes]]` table is a
    loud error rather than a silent zero-vibe run."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    master: MasterEntry
    vibes: list[VibeEntry] = Field(default_factory=list, alias="vibe")

    @model_validator(mode="after")
    def _folders_are_unique(self) -> "SplitConfig":
        """Two vibes sharing a folder would interleave two playlists in one place.

        Compared case-insensitively: the target volume is macOS/HFS+, where
        "OP001 House" and "OP001 HOUSE" are the same directory.
        """
        seen: dict[str, str] = {self.master.folder.casefold(): "[master]"}
        for index, vibe in enumerate(self.vibes, start=1):
            key = vibe.folder.casefold()
            if key in seen:
                raise ValueError(
                    f'[[vibe]] #{index} folder "{vibe.folder}" '
                    f"duplicates the folder already used by {seen[key]}"
                )
            seen[key] = f"[[vibe]] #{index}"
        return self


class PlaylistResolution(BaseModel):
    """A playlist that Spotify answered for."""

    folder: str
    url: str
    playlist_id: str
    name: str
    track_ids: list[str] = Field(default_factory=list)

    @property
    def track_count(self) -> int:
        return len(self.track_ids)


class ResolutionFailure(BaseModel):
    """A playlist Spotify would not return, named by the entry that asked for it."""

    entry: str
    folder: str
    url: str
    reason: str


class SubsetViolation(BaseModel):
    """A vibe track absent from the master, so it was never downloaded (R15).

    Carries the Spotify URL alongside artist/title because the report is what
    the user acts on: they add the track to the master and re-download.
    """

    folder: str
    track_id: str
    artist: str
    title: str
    url: str


class ValidationReport(BaseModel):
    master: PlaylistResolution | None = None
    vibes: list[PlaylistResolution] = Field(default_factory=list)
    failures: list[ResolutionFailure] = Field(default_factory=list)
    violations: list[SubsetViolation] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures and not self.violations

    def violations_for(self, folder: str) -> list[SubsetViolation]:
        return [v for v in self.violations if v.folder == folder]


class PlaylistClient(Protocol):
    """The slice of `spotify.SpotifyClient` this module needs.

    Narrow on purpose: validation is pure fetch-and-compare, so the tests hand
    it a stub instead of an OAuth flow.
    """

    def playlist_name(self, playlist_id: str) -> str: ...

    def playlist_tracks(self, playlist_id: str) -> list[dict[str, Any]]: ...


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> SplitConfig:
    """Parse `playlists.toml` into a validated `SplitConfig`.

    Uses stdlib `tomllib` (Python is pinned >=3.11) so the split config costs no
    dependency.
    """
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(
            f"No playlists.toml at {path}. Copy playlists.toml.example and fill it in."
        ) from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: not valid TOML — {exc}") from exc

    try:
        return SplitConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(path, raw, exc)) from exc


def validate_against_spotify(config: SplitConfig, client: PlaylistClient) -> ValidationReport:
    """Fetch every playlist and check each vibe is a subset of the master.

    Returns findings as data rather than raising: the caller prints the whole
    picture once, instead of the user fixing one playlist per run.
    """
    report = ValidationReport()

    resolved_master = _resolve(client, "[master]", config.master, report)
    if resolved_master is None:
        return report  # no master, no subset question to answer
    master_name, master_tracks = resolved_master
    report.master = _resolution(config.master, master_name, master_tracks)

    master_ids = {track.track_id for track in master_tracks}
    master_keys = {_identity_key(track) for track in master_tracks}

    for index, vibe in enumerate(config.vibes, start=1):
        label = f'[[vibe]] #{index} "{vibe.folder}"'
        resolved = _resolve(client, label, vibe, report)
        if resolved is None:
            continue
        vibe_name, vibe_tracks = resolved
        report.vibes.append(_resolution(vibe, vibe_name, vibe_tracks))
        for track in vibe_tracks:
            # ID first; fall back to a normalised artist+title because Spotify
            # hands out different IDs for the same recording across markets.
            if track.track_id in master_ids or _identity_key(track) in master_keys:
                continue
            report.violations.append(
                SubsetViolation(
                    folder=vibe.folder,
                    track_id=track.track_id,
                    artist=track.artist_display,
                    title=track.title,
                    url=TRACK_URL.format(track.track_id),
                )
            )
    return report


def _resolve(
    client: PlaylistClient,
    label: str,
    entry: _Entry,
    report: ValidationReport,
) -> tuple[str, list[SpotifyTrack]] | None:
    """Fetch one playlist's name and tracks, recording a failure instead of raising.

    Catches SystemExit as well as Exception: `SpotifyClient._get` exits on 404
    and on a bad token, and here that is a finding to report, not a shutdown.
    """
    try:
        playlist_id = entry.playlist_id
        name = client.playlist_name(playlist_id)
        return name, [build_track(raw) for raw in client.playlist_tracks(playlist_id)]
    except (SystemExit, Exception) as exc:
        report.failures.append(
            ResolutionFailure(
                entry=label,
                folder=entry.folder,
                url=entry.url,
                reason=str(exc) or exc.__class__.__name__,
            )
        )
        return None


def _resolution(entry: _Entry, name: str, tracks: list[SpotifyTrack]) -> PlaylistResolution:
    return PlaylistResolution(
        folder=entry.folder,
        url=entry.url,
        playlist_id=entry.playlist_id,
        name=name,
        track_ids=[track.track_id for track in tracks],
    )


def _identity_key(track: SpotifyTrack) -> str:
    """Normalised `primary artist + title`, the same key the file matcher uses."""
    return track.match_keys[0]


def _format_validation_error(path: Path, raw: dict[str, Any], error: ValidationError) -> str:
    """Turn Pydantic locs into messages that name the offending TOML entry."""
    lines = [f"{path}:"]
    for detail in error.errors():
        location = _describe_location(raw, detail["loc"])
        lines.append(f"  {location}: {detail['msg']}")
    return "\n".join(lines)


def _describe_location(raw: dict[str, Any], loc: tuple[Any, ...]) -> str:
    if not loc:
        return "config"

    head = loc[0]
    entry: Any = None
    if head == "master":
        label = "[master]"
        entry = raw.get("master")
    elif head in ("vibe", "vibes") and len(loc) > 1 and isinstance(loc[1], int):
        label = f"[[vibe]] #{loc[1] + 1}"
        entries = raw.get("vibe") or []
        if loc[1] < len(entries):
            entry = entries[loc[1]]
    else:
        return f"[{head}]"

    if isinstance(entry, dict):
        for hint in ("folder", "url"):
            value = entry.get(hint)
            if isinstance(value, str) and value:
                label += f' ({hint}="{value}")'
                break

    field = loc[-1]
    return f"{label} key '{field}'" if isinstance(field, str) else label
