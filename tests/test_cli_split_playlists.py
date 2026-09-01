"""`retag split --playlists` routing: the branch must return before it copies or reads.

The structural claim the design doc makes is an *ordering* one — the playlist
branch returns ahead of both the iCloud dataless scan and `run_split`. That is
invisible to a unit test of `m3u.py` and is exactly the kind of thing that
regresses silently when the surrounding command is edited, so it is pinned here.

Spotify is stubbed: the command's network calls are the part these tests are
not about.
"""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from soundcloud_retag import cli
from soundcloud_retag.matching import SpotifyTrack
from soundcloud_retag.playlists import ValidationReport
from soundcloud_retag.splitter import VibeSelection

runner = CliRunner()


def _track(index: int, artist: str, title: str) -> SpotifyTrack:
    return SpotifyTrack(
        track_id=f"track{index:02d}",
        title=title,
        artists=[artist],
        primary_artist_id=f"artist{index:02d}",
        album="Album",
        release_date="2024-01-01",
        artwork_url="",
    )


CATALOGUE = [("Kolter", "Be Real"), ("Bicep", "Glue"), ("Hamdi", "Skanka")]


@pytest.fixture
def library(tmp_path: Path) -> Path:
    master = tmp_path / "OP001"
    master.mkdir()
    for artist, title in CATALOGUE:
        (master / f"{artist}_{title}.mp3").write_bytes(b"\0" * 512)
    return tmp_path


def _stub_spotify(monkeypatch: pytest.MonkeyPatch, library: Path, vibes: list[VibeSelection]):
    """Replace every network-touching part of `split` with data."""
    tracks = [_track(i, a, t) for i, (a, t) in enumerate(CATALOGUE)]

    monkeypatch.setattr(cli.settings, "spotify_client_id", "x", raising=False)
    monkeypatch.setattr(cli.settings, "spotify_client_secret", "y", raising=False)
    monkeypatch.setattr(cli.settings, "music_dir", library / "OP001", raising=False)
    # a method on the Settings model, not a field — patch the class, not the instance
    monkeypatch.setattr(type(cli.settings), "require_credentials", lambda self: None)

    class _Config:
        class master:  # noqa: N801 - mirrors the real attribute shape
            folder = "OP001"
            playlist_id = "masterid"

    monkeypatch.setattr(cli, "load_config", lambda *a, **k: _Config())

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def playlist_tracks(self, playlist_id):
            return [{"id": t.track_id} for t in tracks]

    monkeypatch.setattr(cli, "SpotifyClient", lambda *a, **k: _Client())
    monkeypatch.setattr(cli, "build_track", lambda raw: next(
        t for t in tracks if t.track_id == raw["id"]
    ))
    monkeypatch.setattr(
        cli, "validate_against_spotify", lambda config, client: ValidationReport()
    )
    monkeypatch.setattr(cli, "selections_from_report", lambda report: vibes)
    return tracks


def _vibe(folder: str, ids: list[str]) -> VibeSelection:
    return VibeSelection(folder=folder, track_ids=ids, name=folder)


def _run(library: Path, *flags: str):
    return runner.invoke(cli.app, ["split", "-d", str(library / "OP001"), *flags])


def test_playlists_flag_writes_playlists_and_never_calls_run_split(
    library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_spotify(monkeypatch, library, [_vibe("OP001 HOUSE", ["track00", "track01"])])

    def _boom(*args, **kwargs):
        raise AssertionError("run_split must not run in --playlists mode")

    monkeypatch.setattr(cli, "run_split", _boom)

    result = _run(library, "--playlists")

    assert result.exit_code == 0, result.output
    assert (library / "OP001 HOUSE.m3u8").exists()


def test_playlists_flag_never_touches_the_dataless_scan(
    library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is read, so the eviction warning would be pure noise — and the
    scan itself stats every file in the library."""
    _stub_spotify(monkeypatch, library, [_vibe("OP001 HOUSE", ["track00"])])

    def _boom(path):
        raise AssertionError("is_dataless must not run in --playlists mode")

    monkeypatch.setattr(cli, "is_dataless", _boom)

    result = _run(library, "--playlists")

    assert result.exit_code == 0, result.output


def test_playlists_dry_run_writes_no_file(
    library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_spotify(monkeypatch, library, [_vibe("OP001 HOUSE", ["track00"])])

    result = _run(library, "--playlists", "--dry")

    assert result.exit_code == 0, result.output
    assert not (library / "OP001 HOUSE.m3u8").exists()
    assert list(library.glob("*.m3u8")) == []


def test_playlists_land_beside_the_master_folder_not_inside_it(
    library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_spotify(monkeypatch, library, [_vibe("OP001 HOUSE", ["track00"])])

    _run(library, "--playlists")

    assert (library / "OP001 HOUSE.m3u8").exists()
    assert not (library / "OP001" / "OP001 HOUSE.m3u8").exists()


def test_without_the_flag_the_folder_split_still_runs(
    library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The playlist branch is additive: the copy mode is untouched."""
    _stub_spotify(monkeypatch, library, [_vibe("OP001 HOUSE", ["track00"])])
    called: list[bool] = []

    def _record(*args, **kwargs):
        called.append(True)
        raise SystemExit(0)  # stop before the renderer; reaching it is the assertion

    monkeypatch.setattr(cli, "run_split", _record)

    _run(library)

    assert called == [True]
