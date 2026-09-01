"""Playlist-file generation: the reference-instead-of-copy split.

The whole point of this module is that it does NOT copy audio, so the tests
assert absences as much as presences: no bytes moved, no folder created, no
ownership marker written. See
`docs/solutions/design-patterns/reference-over-copy-for-path-keyed-libraries.md`.

Fixture files are plain files with audio extensions — nothing here decodes
audio, and a playlist only ever holds paths.
"""

from pathlib import Path

import pytest

from soundcloud_retag.m3u import (
    PlaylistWrite,
    render_m3u8,
    write_vibe_playlists,
)
from soundcloud_retag.splitter import MARKER_NAME, VibeSelection


def make_files(folder: Path, names: list[str]) -> dict[str, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = {}
    for i, name in enumerate(names):
        path = folder / f"{name}.mp3"
        path.write_bytes(b"\0" * 512)
        out[f"track{i:02d}"] = path
    return out


@pytest.fixture
def library(tmp_path: Path) -> Path:
    (tmp_path / "OP001").mkdir()
    return tmp_path


def vibe(folder: str, ids: list[str]) -> VibeSelection:
    return VibeSelection(folder=folder, track_ids=ids, name=folder)


# --- render_m3u8 -----------------------------------------------------------


def test_render_emits_extm3u_header_then_one_absolute_path_per_line(tmp_path: Path):
    a, b = tmp_path / "A.mp3", tmp_path / "B.mp3"
    a.touch()
    b.touch()

    lines = render_m3u8([a, b]).split("\n")

    assert lines[0] == "#EXTM3U"
    assert lines[1:3] == [str(a.resolve()), str(b.resolve())]


def test_render_ends_with_a_trailing_newline(tmp_path: Path):
    path = tmp_path / "A.mp3"
    path.touch()

    assert render_m3u8([path]).endswith("\n")


def test_render_absolutises_a_relative_path(tmp_path: Path, monkeypatch):
    """A relative entry would resolve against the playlist's location, not the
    collection's — which is a different question with a different answer."""
    target = tmp_path / "A.mp3"
    target.touch()
    monkeypatch.chdir(tmp_path)

    body = render_m3u8([Path("A.mp3")])

    assert str(target.resolve()) in body
    assert "\nA.mp3\n" not in body


def test_render_with_no_paths_is_a_header_only_playlist():
    assert render_m3u8([]) == "#EXTM3U\n"


# --- write_vibe_playlists --------------------------------------------------


def test_one_playlist_written_per_vibe_named_for_the_folder(library: Path):
    files = make_files(library / "OP001", ["Be Real", "Glue", "Skanka"])
    vibes = [vibe("OP001 HOUSE", ["track00", "track01"]), vibe("OP001 HEAVY", ["track02"])]

    results = write_vibe_playlists(vibes, files, output_dir=library)

    assert [r.path.name for r in results] == ["OP001 HOUSE.m3u8", "OP001 HEAVY.m3u8"]
    assert [r.written for r in results] == [2, 1]
    assert (library / "OP001 HOUSE.m3u8").exists()


def test_a_track_in_two_vibes_is_referenced_twice_and_copied_never(library: Path):
    """The reason this module exists: one file, many groupings."""
    master = library / "OP001"
    files = make_files(master, ["Be Real", "Glue"])
    vibes = [vibe("OP001 HOUSE", ["track00"]), vibe("OP001 HEAVY", ["track00"])]

    write_vibe_playlists(vibes, files, output_dir=library)

    shared = str(files["track00"].resolve())
    assert shared in (library / "OP001 HOUSE.m3u8").read_text()
    assert shared in (library / "OP001 HEAVY.m3u8").read_text()
    # No second copy of the audio anywhere, and no vibe folder at all.
    assert sorted(p.name for p in master.iterdir()) == ["Be Real.mp3", "Glue.mp3"]
    assert not (library / "OP001 HOUSE").exists()
    assert not (library / "OP001 HEAVY").exists()


def test_no_split_marker_is_written(library: Path):
    """A playlist claims no ownership: it is not a container that could hold
    someone else's files."""
    files = make_files(library / "OP001", ["Be Real"])

    write_vibe_playlists([vibe("OP001 HOUSE", ["track00"])], files, output_dir=library)

    assert not (library / MARKER_NAME).exists()
    assert not (library / "OP001" / MARKER_NAME).exists()


def test_an_unmatched_track_id_is_recorded_as_missing_not_dropped(library: Path):
    files = make_files(library / "OP001", ["Be Real"])
    vibes = [vibe("OP001 HOUSE", ["track00", "nosuchtrack"])]

    (result,) = write_vibe_playlists(vibes, files, output_dir=library)

    assert result.written == 1
    assert result.missing == ["nosuchtrack"]


def test_written_plus_missing_accounts_for_every_requested_track(library: Path):
    """Every id lands in exactly one of the two buckets — this is what makes the
    on-screen counts add up to the vibe's size."""
    files = make_files(library / "OP001", ["Be Real", "Glue"])
    ids = ["track00", "track01", "ghost1", "ghost2", "ghost3"]

    (result,) = write_vibe_playlists([vibe("OP001 HOUSE", ids)], files, output_dir=library)

    assert result.written + len(result.missing) == len(ids)


def test_a_vibe_whose_tracks_are_all_missing_still_writes_a_playlist(library: Path):
    files = make_files(library / "OP001", ["Be Real"])

    (result,) = write_vibe_playlists([vibe("OP001 HOUSE", ["ghost"])], files, output_dir=library)

    assert result.written == 0
    assert (library / "OP001 HOUSE.m3u8").read_text() == "#EXTM3U\n"


def test_dry_run_writes_nothing_but_reports_the_same_counts(library: Path):
    files = make_files(library / "OP001", ["Be Real", "Glue"])
    vibes = [vibe("OP001 HOUSE", ["track00", "track01", "ghost"])]

    dry = write_vibe_playlists(vibes, files, output_dir=library, dry_run=True)
    real = write_vibe_playlists(vibes, files, output_dir=library)

    assert [(r.written, r.missing) for r in dry] == [(r.written, r.missing) for r in real]
    # The dry run named the same path it would later write.
    assert dry[0].path == real[0].path


def test_dry_run_does_not_create_the_output_directory(tmp_path: Path):
    absent = tmp_path / "not-created-yet"

    write_vibe_playlists([vibe("V", [])], {}, output_dir=absent, dry_run=True)

    assert not absent.exists()


def test_output_directory_is_created_when_absent(tmp_path: Path):
    target = tmp_path / "made-on-demand"

    write_vibe_playlists([vibe("V", [])], {}, output_dir=target)

    assert (target / "V.m3u8").exists()


def test_rerunning_replaces_the_playlist_wholesale(library: Path):
    """Regeneration is a replace, not an append — which is why a playlist split
    has no orphan condition."""
    files = make_files(library / "OP001", ["Be Real", "Glue"])
    write_vibe_playlists([vibe("OP001 HOUSE", ["track00", "track01"])], files, output_dir=library)

    write_vibe_playlists([vibe("OP001 HOUSE", ["track00"])], files, output_dir=library)

    body = (library / "OP001 HOUSE.m3u8").read_text()
    assert str(files["track00"].resolve()) in body
    assert str(files["track01"].resolve()) not in body


def test_utf8_is_written_without_a_bom(library: Path):
    """`.m3u8` is by definition the UTF-8 variant; a BOM breaks naive readers."""
    master = library / "OP001"
    master.mkdir(exist_ok=True)
    path = master / "Baianá.mp3"
    path.write_bytes(b"\0")

    write_vibe_playlists(
        [vibe("OP001 HOUSE", ["track00"])], {"track00": path}, output_dir=library
    )

    raw = (library / "OP001 HOUSE.m3u8").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert "Baianá" in raw.decode("utf-8")


@pytest.mark.parametrize(
    "folder, expected",
    [
        ("OP001 HOUSE", "OP001 HOUSE.m3u8"),
        ("a/b", "a-b.m3u8"),
        ("a\\b", "a-b.m3u8"),
        ("  padded  ", "padded.m3u8"),
        ("", "playlist.m3u8"),
    ],
)
def test_folder_names_are_reduced_to_safe_filenames(
    tmp_path: Path, folder: str, expected: str
):
    """A vibe folder name comes from user config, so it must not be able to
    steer the write out of the output directory."""
    (result,) = write_vibe_playlists([vibe(folder, [])], {}, output_dir=tmp_path)

    assert result.path.name == expected
    assert result.path.parent == tmp_path


def test_result_is_a_playlistwrite_carrying_folder_and_path(library: Path):
    files = make_files(library / "OP001", ["Be Real"])

    (result,) = write_vibe_playlists([vibe("OP001 HOUSE", ["track00"])], files, output_dir=library)

    assert isinstance(result, PlaylistWrite)
    assert result.folder == "OP001 HOUSE"
    assert result.path == library / "OP001 HOUSE.m3u8"


def test_no_vibes_writes_nothing_and_returns_empty(tmp_path: Path):
    assert write_vibe_playlists([], {}, output_dir=tmp_path) == []
    assert list(tmp_path.iterdir()) == []
