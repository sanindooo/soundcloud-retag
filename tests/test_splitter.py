"""Playlist splitting and unripped-track reporting.

Everything here runs on temp dirs and stub track data: the split's whole risk
surface is *file operations on the user's real library*, so the tests must never
touch it, and Spotify is never called — `run_split` takes tracks as data.

Fixture audio files are plain files with audio extensions. `collect_audio_files`
filters on suffix and `match_files` matches on filename, so nothing here needs
to be decodable; the split only ever copies bytes.
"""

import csv
from pathlib import Path

import pytest

from soundcloud_retag.matching import SpotifyTrack
from soundcloud_retag import splitter
from soundcloud_retag.splitter import (
    MARKER_NAME,
    REPORT_NAME,
    VibeSelection,
    run_split,
)

# Distinctive artist/title pairs: fuzzy matching is score-banded, so fixtures
# named "Artist One"/"Artist Two" would cross-match and hide real failures.
CATALOGUE = [
    ("Kolter", "Be Real"),
    ("Mylo", "Drop the Pressure"),
    ("KETTAMA", "Yosemite"),
    ("Sammy Virji", "Shell Suit"),
    ("Interplanetary Criminal", "Tell Me"),
    ("Overmono", "Gunk"),
    ("Chase & Status", "Baddadan"),
    ("Bicep", "Glue"),
    ("Salute", "Wake Up"),
    ("Hamdi", "Skanka"),
    ("Nia Archives", "Baianá"),
    ("Piri", "Soft Spot"),
]


def make_track(index: int) -> SpotifyTrack:
    artist, title = CATALOGUE[index]
    return SpotifyTrack(
        track_id=f"track{index:02d}",
        title=title,
        artists=[artist],
        primary_artist_id=f"artist{index:02d}",
        album="Album",
        release_date="2024-01-01",
        artwork_url="",
    )


def write_audio(folder: Path, index: int, extension: str = ".wav") -> Path:
    """Drop a fixture file named the way the tagger names a ripped track."""
    artist, title = CATALOGUE[index]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{artist}_{title}{extension}"
    path.write_bytes(b"\0" * 2048)
    return path


@pytest.fixture
def library(tmp_path: Path) -> Path:
    (tmp_path / "OP001").mkdir()
    return tmp_path


def master_of(library: Path) -> Path:
    return library / "OP001"


def rip(library: Path, indexes: list[int]) -> list[SpotifyTrack]:
    """Create the master folder's files for `indexes` and return their tracks."""
    for index in indexes:
        write_audio(master_of(library), index)
    return [make_track(index) for index in indexes]


def vibe(folder: str, indexes: list[int]) -> VibeSelection:
    return VibeSelection(folder=folder, track_ids=[f"track{i:02d}" for i in indexes], name=folder)


def read_tsv(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.reader(handle, delimiter="\t"))


def audio_names(folder: Path) -> set[str]:
    return {p.name for p in folder.iterdir() if p.is_file() and p.name != MARKER_NAME}


# --- U6: the split ---------------------------------------------------------


def test_five_vibes_produce_five_sibling_folders_with_expected_counts(library: Path):
    tracks = rip(library, list(range(10)))
    vibes = [
        vibe("OP001 HOUSE", [0, 1, 2, 3]),
        vibe("OP001 DANCY", [4, 5, 6]),
        vibe("OP001 SWEET", [7, 8]),
        vibe("OP001 HEAVY", [9, 0]),
        vibe("OP001 WOBBLY", [1]),
    ]

    report = run_split(master_of(library), tracks, vibes)

    assert [split.refusal for split in report.vibes] == [None] * 5
    counts = {split.folder: len(split.copied) for split in report.vibes}
    assert counts == {
        "OP001 HOUSE": 4,
        "OP001 DANCY": 3,
        "OP001 SWEET": 2,
        "OP001 HEAVY": 2,
        "OP001 WOBBLY": 1,
    }
    for folder, count in counts.items():
        destination = library / folder
        assert destination.is_dir(), f"{folder} was never created"
        assert len(audio_names(destination)) == count
        assert (destination / MARKER_NAME).is_file()


def test_a_track_in_two_vibes_is_copied_into_both(library: Path):
    tracks = rip(library, [0, 1, 2])
    vibes = [vibe("OP001 HOUSE", [0, 1]), vibe("OP001 HEAVY", [0, 2])]

    run_split(master_of(library), tracks, vibes)

    shared = write_audio(master_of(library), 0).name
    assert shared in audio_names(library / "OP001 HOUSE")
    assert shared in audio_names(library / "OP001 HEAVY")


def test_a_master_track_in_no_vibe_stays_only_in_the_master(library: Path):
    tracks = rip(library, [0, 1, 2])
    lonely = write_audio(master_of(library), 2).name

    report = run_split(master_of(library), tracks, [vibe("OP001 HOUSE", [0, 1])])

    assert [t.track_id for t in report.master_only] == ["track02"]
    assert lonely in audio_names(master_of(library))
    assert lonely not in audio_names(library / "OP001 HOUSE")


def test_existing_non_empty_destination_without_a_marker_is_refused(library: Path):
    tracks = rip(library, [0, 1, 2])
    # The user's real library holds 58 sibling folders of unrelated MP3s.
    occupied = library / "OP001 HOUSE"
    occupied.mkdir()
    stranger = write_audio(occupied, 11, extension=".mp3")
    before = stranger.read_bytes()

    report = run_split(
        master_of(library),
        tracks,
        [vibe("OP001 HOUSE", [0, 1]), vibe("OP001 HEAVY", [2])],
    )

    refused = {split.folder: split for split in report.vibes if split.refused}
    assert set(refused) == {"OP001 HOUSE"}
    assert "OP001 HOUSE" in refused["OP001 HOUSE"].refusal
    assert not report.ok
    # Nothing added, nothing altered, no marker planted.
    assert audio_names(occupied) == {stranger.name}
    assert stranger.read_bytes() == before
    assert not (occupied / MARKER_NAME).exists()
    assert refused["OP001 HOUSE"].orphans == [], "a refused folder's files are not our orphans"
    # The healthy vibe still runs.
    assert len(audio_names(library / "OP001 HEAVY")) == 1


def test_existing_destination_with_a_marker_is_refreshed(library: Path):
    tracks = rip(library, [0, 1])
    destination = library / "OP001 HOUSE"
    destination.mkdir()
    (destination / MARKER_NAME).write_text("previous run\n", encoding="utf-8")
    write_audio(destination, 0)

    report = run_split(master_of(library), tracks, [vibe("OP001 HOUSE", [0, 1])])

    split = report.vibes[0]
    assert split.refusal is None
    assert split.refreshed is True
    # The file already present is recognised, not rewritten: re-copying every
    # file on each run means re-uploading gigabytes on a cloud-synced library.
    assert len(split.copied) == 1
    assert len(split.unchanged) == 1
    assert len(audio_names(destination)) == 2


def test_a_vibe_track_with_no_local_file_is_reported_not_fabricated(library: Path):
    tracks = rip(library, [0, 1])
    tracks.append(make_track(2))  # in the playlist, never ripped

    report = run_split(master_of(library), tracks, [vibe("OP001 HOUSE", [0, 2])])

    split = report.vibes[0]
    assert [t.track_id for t in split.missing] == ["track02"]
    assert [t.title for t in split.missing] == ["Yosemite"]
    assert len(split.copied) == 1
    assert len(audio_names(library / "OP001 HOUSE")) == 1


def test_orphans_from_a_previous_run_are_reported_and_left_in_place(library: Path):
    tracks = rip(library, [0, 1])
    destination = library / "OP001 HOUSE"
    destination.mkdir()
    (destination / MARKER_NAME).write_text("previous run\n", encoding="utf-8")
    orphan = write_audio(destination, 11)  # dropped from the vibe playlist since

    report = run_split(master_of(library), tracks, [vibe("OP001 HOUSE", [0])])

    split = report.vibes[0]
    assert [p.name for p in split.orphans] == [orphan.name]
    assert orphan.exists(), "orphans are reported, never deleted"


def test_dry_run_writes_nothing(library: Path):
    tracks = rip(library, [0, 1, 2])
    tracks.append(make_track(3))  # unripped, so the report path is exercised too
    before = sorted(p.relative_to(library) for p in library.rglob("*"))

    report = run_split(
        master_of(library),
        tracks,
        [vibe("OP001 HOUSE", [0, 1]), vibe("OP001 HEAVY", [2])],
        dry_run=True,
    )

    assert report.dry_run is True
    assert sum(len(split.copied) for split in report.vibes) == 3
    assert report.unripped, "a dry run still reports what is missing"
    assert sorted(p.relative_to(library) for p in library.rglob("*")) == before


# --- U8: unripped reporting -------------------------------------------------


def test_a_track_with_no_file_anywhere_is_reported_as_unripped(library: Path):
    tracks = rip(library, [0, 1])
    tracks.append(make_track(2))

    report = run_split(master_of(library), tracks, [vibe("OP001 HOUSE", [0])])

    assert [t.track_id for t in report.unripped] == ["track02"]
    assert report.unripped[0].url == "https://open.spotify.com/track/track02"
    assert report.owned_elsewhere == []

    rows = read_tsv(master_of(library) / REPORT_NAME)
    assert rows[1] == ["KETTAMA", "Yosemite", "https://open.spotify.com/track/track02"]


def test_a_track_held_elsewhere_in_the_tree_is_not_reported_as_unripped(library: Path):
    tracks = rip(library, [0, 1])
    tracks.append(make_track(2))
    write_audio(library / "140 DNB", 2, extension=".mp3")

    report = run_split(master_of(library), tracks, [vibe("OP001 HOUSE", [0])])

    assert report.unripped == []
    assert [t.track_id for t in report.owned_elsewhere] == ["track02"]
    assert report.owned_elsewhere[0].found_at == library / "140 DNB" / "KETTAMA_Yosemite.mp3"

    rows = read_tsv(master_of(library) / REPORT_NAME)
    assert len(rows) == 1, "already-owned tracks stay out of the unripped file"


def test_a_fully_ripped_playlist_writes_a_header_only_report(library: Path):
    tracks = rip(library, [0, 1, 2])

    report = run_split(master_of(library), tracks, [vibe("OP001 HOUSE", [0, 1])])

    assert report.unripped == []
    assert report.ok
    assert report.report_path == master_of(library) / REPORT_NAME
    assert report.report_path.read_text(encoding="utf-8") == "artist\ttitle\tspotify_url\n"


def test_the_report_is_valid_tsv_with_exactly_one_header_row(library: Path):
    tracks = rip(library, [0])
    tracks += [make_track(1), make_track(2)]

    report = run_split(master_of(library), tracks, [vibe("OP001 HOUSE", [0])])

    rows = read_tsv(report.report_path)
    assert rows[0] == ["artist", "title", "spotify_url"]
    assert len(rows) == 3
    assert all(len(row) == 3 for row in rows)
    assert sum(1 for row in rows if row[0] == "artist") == 1


def test_an_unreadable_source_does_not_abort_the_whole_split(
    library: Path, monkeypatch: pytest.MonkeyPatch
):
    """One evicted file must not take down a multi-gigabyte split.

    A source macOS has evicted to iCloud raises ETIMEDOUT from copy2 while it
    tries to fetch it. That crashed the run with a traceback partway through a
    vibe, losing the copies already made and every vibe still queued.
    """
    import errno
    import shutil as shutil_module

    tracks = rip(library, [0, 1, 2])
    unreachable = write_audio(master_of(library), 1)
    real_copy = shutil_module.copy2

    def evicted(src, dst, *args, **kwargs):
        if Path(src).name == unreachable.name:
            raise OSError(errno.ETIMEDOUT, "Operation timed out")
        return real_copy(src, dst, *args, **kwargs)

    monkeypatch.setattr(splitter.shutil, "copy2", evicted)

    report = run_split(master_of(library), tracks, [vibe("OP001 HOUSE", [0, 1, 2])])

    split = report.vibes[0]
    assert len(split.copied) == 2, "the reachable files still copy"
    assert len(split.failures) == 1
    assert "iCloud" in split.failures[0].reason, "names the cloud cause, not a bare errno"
    assert unreachable.name not in audio_names(split.destination), "no stub left behind"


def test_a_second_run_copies_only_what_changed(library: Path):
    """Adding a track to a vibe should copy that track, not the whole folder again."""
    tracks = rip(library, [0, 1])
    vibes = [vibe("OP001 HOUSE", [0, 1])]
    first = run_split(master_of(library), tracks, vibes)
    assert len(first.vibes[0].copied) == 2

    # The user adds a third track to the master folder and the vibe playlist.
    tracks = rip(library, [0, 1, 2])
    second = run_split(master_of(library), tracks, [vibe("OP001 HOUSE", [0, 1, 2])])

    split = second.vibes[0]
    assert len(split.copied) == 1, "only the new track is copied"
    assert len(split.unchanged) == 2, "the two already there are left alone"
    assert len(audio_names(split.destination)) == 3
