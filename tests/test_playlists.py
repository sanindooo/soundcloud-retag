"""`playlists.toml` parsing and pre-flight validation.

Spotify is stubbed throughout: validation is fetch-and-compare, and the point of
this unit is that it runs before any file operation, offline CI included.
"""

from pathlib import Path
from typing import Any

import pytest

from soundcloud_retag.playlists import (
    ConfigError,
    SplitConfig,
    load_config,
    validate_against_spotify,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_CONFIG = REPO_ROOT / "playlists.toml"

MASTER_ID = "0MasterPlaylistIdAAAAA"
HOUSE_ID = "0VibeHousePlaylistAAAA"
DANCY_ID = "0VibeDancyPlaylistAAAA"

# The three tracks the user's HOUSE playlist holds but the master does not, so
# they were never downloaded and can never be copied.
KNOWN_NON_SUBSET = [
    ("Kolter", "Be Real"),
    ("Mylo", "Drop the Pressure - Club Mix"),
    ("KETTAMA", "Yosemite - Philip George Remix"),
]

WELL_FORMED = """
[master]
url    = "https://open.spotify.com/playlist/0MasterPlaylistIdAAAAA"
folder = "OP001"

[[vibe]]
url    = "https://open.spotify.com/playlist/0VibeHousePlaylistAAAA"
folder = "OP001 HOUSE"

[[vibe]]
url    = "https://open.spotify.com/playlist/0VibeDancyPlaylistAAAA"
folder = "OP001 DANCY"

[[vibe]]
url    = "https://open.spotify.com/playlist/0VibeSweetPlaylistAAAA"
folder = "OP001 SWEET"

[[vibe]]
url    = "https://open.spotify.com/playlist/0VibeHeavyPlaylistAAAA"
folder = "OP001 HEAVY"

[[vibe]]
url    = "https://open.spotify.com/playlist/0VibeWobblyPlaylistAAA"
folder = "OP001 WOBBLY"
"""


def write_config(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "playlists.toml"
    path.write_text(body, encoding="utf-8")
    return path


def raw_track(track_id: str, artist: str, title: str) -> dict[str, Any]:
    """The shape `SpotifyClient.playlist_tracks` returns, trimmed to what matters."""
    return {
        "id": track_id,
        "name": title,
        "type": "track",
        "artists": [{"id": f"artist-{artist.lower()}", "name": artist}],
        "album": {"name": "Album", "release_date": "2024-01-01", "images": []},
    }


def all_playlists(
    config: SplitConfig, tracks: list[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """Every playlist in the config resolving to the same track list."""
    ids = [config.master.playlist_id, *(vibe.playlist_id for vibe in config.vibes)]
    return {playlist_id: list(tracks) for playlist_id in ids}


class StubSpotifyClient:
    """Stands in for `spotify.SpotifyClient` — same two methods, no OAuth."""

    def __init__(
        self,
        playlists: dict[str, list[dict[str, Any]]],
        names: dict[str, str] | None = None,
        unresolvable: set[str] | None = None,
    ) -> None:
        self._playlists = playlists
        self._names = names or {}
        self._unresolvable = unresolvable or set()

    def _check(self, playlist_id: str) -> None:
        if playlist_id in self._unresolvable or playlist_id not in self._playlists:
            # Mirrors the real client, which exits on a 404 from Spotify.
            raise SystemExit(
                "Spotify returned 404 — that playlist ID does not resolve for your account."
            )

    def playlist_name(self, playlist_id: str) -> str:
        self._check(playlist_id)
        return self._names.get(playlist_id, playlist_id)

    def playlist_tracks(self, playlist_id: str) -> list[dict[str, Any]]:
        self._check(playlist_id)
        return self._playlists[playlist_id]


# --- parsing -----------------------------------------------------------------


def test_well_formed_file_parses_into_one_master_and_five_vibes(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, WELL_FORMED))

    assert isinstance(config, SplitConfig)
    assert config.master.folder == "OP001"
    assert config.master.playlist_id == MASTER_ID
    assert [vibe.folder for vibe in config.vibes] == [
        "OP001 HOUSE",
        "OP001 DANCY",
        "OP001 SWEET",
        "OP001 HEAVY",
        "OP001 WOBBLY",
    ]
    assert config.vibes[0].playlist_id == HOUSE_ID


def test_missing_url_names_the_offending_entry(tmp_path: Path) -> None:
    body = WELL_FORMED.replace(f'url    = "https://open.spotify.com/playlist/{DANCY_ID}"\n', "")

    with pytest.raises(ConfigError) as excinfo:
        load_config(write_config(tmp_path, body))

    message = str(excinfo.value)
    assert "[[vibe]] #2" in message
    assert "OP001 DANCY" in message
    assert "url" in message


def test_missing_folder_names_the_offending_entry(tmp_path: Path) -> None:
    body = WELL_FORMED.replace('folder = "OP001 HEAVY"\n', "")

    with pytest.raises(ConfigError) as excinfo:
        load_config(write_config(tmp_path, body))

    message = str(excinfo.value)
    assert "[[vibe]] #4" in message
    assert "0VibeHeavyPlaylistAAAA" in message  # named by its url, having no folder
    assert "folder" in message


def test_missing_master_table_is_reported(tmp_path: Path) -> None:
    body = WELL_FORMED.split("[[vibe]]", 1)[1]

    with pytest.raises(ConfigError) as excinfo:
        load_config(write_config(tmp_path, "[[vibe]]" + body))

    assert "master" in str(excinfo.value)


def test_duplicate_vibe_folder_is_rejected(tmp_path: Path) -> None:
    body = WELL_FORMED.replace('folder = "OP001 DANCY"', 'folder = "OP001 house"')

    with pytest.raises(ConfigError) as excinfo:
        load_config(write_config(tmp_path, body))

    message = str(excinfo.value)
    assert "duplicates" in message
    assert "OP001 house" in message


def test_vibe_folder_colliding_with_master_is_rejected(tmp_path: Path) -> None:
    body = WELL_FORMED.replace('folder = "OP001 SWEET"', 'folder = "OP001"')

    with pytest.raises(ConfigError) as excinfo:
        load_config(write_config(tmp_path, body))

    assert "[master]" in str(excinfo.value)


def test_folder_may_not_escape_the_library(tmp_path: Path) -> None:
    body = WELL_FORMED.replace('folder = "OP001 SWEET"', 'folder = "../OP001 SWEET"')

    with pytest.raises(ConfigError) as excinfo:
        load_config(write_config(tmp_path, body))

    assert "plain folder name" in str(excinfo.value)


def test_unreadable_url_names_the_entry(tmp_path: Path) -> None:
    body = WELL_FORMED.replace(
        "https://open.spotify.com/playlist/0VibeSweetPlaylistAAAA", "not-a-playlist"
    )

    with pytest.raises(ConfigError) as excinfo:
        load_config(write_config(tmp_path, body))

    message = str(excinfo.value)
    assert "OP001 SWEET" in message
    assert "url" in message


def test_missing_file_points_at_the_template(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as excinfo:
        load_config(tmp_path / "nope.toml")

    assert "playlists.toml.example" in str(excinfo.value)


# --- validation against Spotify ----------------------------------------------


def test_unresolvable_playlist_is_reported_naming_the_entry(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, WELL_FORMED))
    master = [raw_track("t1", "Artist One", "Track One")]
    client = StubSpotifyClient(
        playlists=all_playlists(config, master),
        unresolvable={DANCY_ID},
    )

    report = validate_against_spotify(config, client)

    assert not report.ok
    assert [failure.folder for failure in report.failures] == ["OP001 DANCY"]
    failure = report.failures[0]
    assert "[[vibe]] #2" in failure.entry
    assert failure.url.endswith(DANCY_ID)
    assert "404" in failure.reason
    # Every other entry still resolved, so the caller can report everything at once.
    assert [resolution.folder for resolution in report.vibes] == [
        "OP001 HOUSE",
        "OP001 SWEET",
        "OP001 HEAVY",
        "OP001 WOBBLY",
    ]


def test_unresolvable_master_short_circuits(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, WELL_FORMED))
    client = StubSpotifyClient(playlists={}, unresolvable={MASTER_ID})

    report = validate_against_spotify(config, client)

    assert report.master is None
    assert [failure.entry for failure in report.failures] == ["[master]"]
    assert report.violations == []


def test_vibe_tracks_absent_from_master_come_back_as_data(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, WELL_FORMED))
    shared = [
        raw_track("t1", "Artist One", "Track One"),
        raw_track("t2", "Artist Two", "Track Two"),
    ]
    orphan = raw_track("t9", "Kolter", "Be Real")
    playlists = all_playlists(config, shared)
    playlists[HOUSE_ID] = [*shared, orphan]
    client = StubSpotifyClient(
        playlists=playlists,
        names={MASTER_ID: "OP001", HOUSE_ID: "OP001 HOUSE"},
    )

    report = validate_against_spotify(config, client)  # no exception

    assert [(v.artist, v.title) for v in report.violations] == [("Kolter", "Be Real")]
    violation = report.violations[0]
    assert violation.folder == "OP001 HOUSE"
    assert violation.url == "https://open.spotify.com/track/t9"
    assert report.violations_for("OP001 DANCY") == []
    assert report.master is not None
    assert report.master.name == "OP001"
    assert report.master.track_count == 2


def test_a_relinked_id_is_not_a_false_violation(tmp_path: Path) -> None:
    """Spotify hands out different IDs per market; artist+title is the fallback key."""
    config = load_config(write_config(tmp_path, WELL_FORMED))
    playlists = all_playlists(config, [raw_track("gb-1", "Mylo", "Drop the Pressure - Club Mix")])
    playlists[HOUSE_ID] = [raw_track("us-1", "Mylo", "Drop the Pressure - Club Mix")]
    client = StubSpotifyClient(playlists=playlists)

    report = validate_against_spotify(config, client)

    assert report.violations == []


def test_a_clean_split_validates(tmp_path: Path) -> None:
    body = """
[master]
url    = "https://open.spotify.com/playlist/0MasterPlaylistIdAAAAA"
folder = "OP001"

[[vibe]]
url    = "https://open.spotify.com/playlist/0VibeHousePlaylistAAAA"
folder = "OP001 HOUSE"
"""
    config = load_config(write_config(tmp_path, body))
    master = [raw_track("t1", "A", "One"), raw_track("t2", "B", "Two")]
    client = StubSpotifyClient(playlists={MASTER_ID: master, HOUSE_ID: master[:1]})

    report = validate_against_spotify(config, client)

    assert report.ok
    assert report.master is not None and report.master.track_count == 2
    assert report.vibes[0].track_count == 1


# --- the user's real config ---------------------------------------------------


@pytest.mark.skipif(not REAL_CONFIG.exists(), reason="playlists.toml is gitignored")
def test_real_config_parses_and_reports_the_three_known_house_tracks() -> None:
    """End-to-end over the user's actual file, with Spotify stubbed to the known state."""
    config = load_config(REAL_CONFIG)
    assert config.master.folder == "OP001"
    assert len(config.vibes) == 5

    master = [raw_track(f"m{i}", "Shared Artist", f"Shared Track {i}") for i in range(38)]
    house_extra = [
        raw_track("h1", "Kolter", "Be Real"),
        raw_track("h2", "Mylo", "Drop the Pressure - Club Mix"),
        raw_track("h3", "KETTAMA", "Yosemite - Philip George Remix"),
    ]
    playlists = all_playlists(config, master)
    playlists[config.vibes[0].playlist_id] = [*master, *house_extra]

    report = validate_against_spotify(config, StubSpotifyClient(playlists=playlists))

    assert report.failures == []
    assert [(v.artist, v.title) for v in report.violations] == KNOWN_NON_SUBSET
    assert {v.folder for v in report.violations} == {"OP001 HOUSE"}
    assert not report.ok
