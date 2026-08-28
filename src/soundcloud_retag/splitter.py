"""Copy a tagged master folder into sibling vibe folders, and report what is missing.

Two jobs, one pass, because they share one expensive fact: the map from Spotify
track id to local file.

* The split copies the master folder's files into a sibling folder per vibe.
  The map is built **once**, against the master playlist, and reused for every
  vibe. Re-matching per vibe by title would be wrong as well as slow:
  `naming.build_filename` deliberately drops the artist, and
  `tagger.resolve_collision` disambiguates repeats with a " (2)" suffix, so two
  different tracks can share a title and titles alone cannot tell them apart.
* Inverting that same map answers "what have I not ripped?" — every playlist
  track that claimed no file.

Nothing here prints. Results come back as dataclasses so the CLI can render
them, and so the tests can assert on them without parsing terminal output.
"""

import csv
import errno
import os
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .matching import SpotifyTrack, collect_audio_files, match_files
from .naming import AUDIO_EXTENSIONS
from .playlists import TRACK_URL, ValidationReport
from .safety import check_free_space, estimate_bytes

#: Written into every folder this tool creates. Its absence in a non-empty
#: folder is what makes that folder off-limits (R17).
MARKER_NAME = ".retag-split"

REPORT_NAME = "unripped.tsv"
REPORT_HEADER = ("artist", "title", "spotify_url")

#: Vibe folders hold copies, so output size is simply input size.
COPY_SIZE_FACTOR = 1.0


@dataclass
class VibeSelection:
    """One vibe reduced to what the split needs: a folder name and its track ids."""

    folder: str
    track_ids: list[str]
    name: str = ""


@dataclass
class TrackReport:
    """A playlist track the split could not place, with enough detail to act on."""

    track_id: str
    artist: str
    title: str
    url: str
    found_at: Path | None = None


SF_DATALESS = 0x40000000


def is_dataless(path: Path) -> bool:
    """True when macOS has evicted the file's contents to iCloud.

    Reading one blocks while it downloads and fails with ETIMEDOUT when that
    stalls — a very different problem from a corrupt or missing file.
    """
    try:
        return bool(os.stat(path).st_flags & SF_DATALESS)
    except OSError:
        return False


def _explain(error: OSError) -> str:
    if error.errno == errno.ETIMEDOUT:
        return "timed out fetching from iCloud — the file is evicted, not local"
    return str(error.strerror or error)


@dataclass
class CopyFailure:
    """A source that could not be copied, and why."""

    source: Path
    reason: str


@dataclass
class VibeSplit:
    """What happened (or would happen) for one vibe folder."""

    folder: str
    destination: Path
    copied: list[Path] = field(default_factory=list)
    unchanged: list[Path] = field(default_factory=list)
    missing: list[TrackReport] = field(default_factory=list)
    orphans: list[Path] = field(default_factory=list)
    failures: list["CopyFailure"] = field(default_factory=list)
    refusal: str | None = None
    refreshed: bool = False

    @property
    def refused(self) -> bool:
        return self.refusal is not None


@dataclass
class SplitReport:
    """The whole run, as data for the CLI to render."""

    master_dir: Path
    library_root: Path
    dry_run: bool = False
    matched: dict[str, Path] = field(default_factory=dict)
    vibes: list[VibeSplit] = field(default_factory=list)
    master_only: list[TrackReport] = field(default_factory=list)
    unripped: list[TrackReport] = field(default_factory=list)
    owned_elsewhere: list[TrackReport] = field(default_factory=list)
    report_path: Path | None = None
    estimated_bytes: int = 0

    @property
    def refusals(self) -> list[VibeSplit]:
        return [split for split in self.vibes if split.refused]

    @property
    def copied_total(self) -> int:
        return sum(len(split.copied) for split in self.vibes)

    @property
    def ok(self) -> bool:
        return not self.refusals


def selections_from_report(report: ValidationReport) -> list[VibeSelection]:
    """Adapt `playlists.validate_against_spotify` output into split input."""
    return [
        VibeSelection(folder=vibe.folder, track_ids=list(vibe.track_ids), name=vibe.name)
        for vibe in report.vibes
    ]


def build_match_map(master_dir: Path, tracks: list[SpotifyTrack]) -> dict[str, Path]:
    """Map Spotify track id -> local file, for every file the matcher claims.

    Unmatched results carry `track is None`, so this keeps exactly the files the
    matcher was willing to attribute to a track.
    """
    results = match_files(collect_audio_files(master_dir), tracks)
    return {result.track.track_id: result.path for result in results if result.track}


def inspect_destination(destination: Path) -> str | None:
    """Return why `destination` must not be written to, or None if it is safe.

    This is the destructive-risk surface of the whole command. The library holds
    58 sibling folders with vibe-shaped names (`140 DNB`, `Amapiano Sweet`) and
    3,081 unrelated MP3s; copying a split into one would silently mix a playlist
    into a folder the user curated by hand. So: an empty or absent folder is
    fine, a folder we previously wrote (marker present) is ours to refresh, and
    anything else is refused.
    """
    if not destination.exists():
        return None
    if not destination.is_dir():
        return f"{destination.name} exists and is not a folder ({destination})"
    # Finder writes .DS_Store into any folder the user opens, so a folder holding
    # only that is empty for our purposes; counting it would refuse our own folders.
    entries = [e for e in destination.iterdir() if e.name != ".DS_Store"]
    if not entries or (destination / MARKER_NAME).is_file():
        return None
    return (
        f'"{destination.name}" already holds {len(entries)} item(s) and carries no '
        f"{MARKER_NAME} marker — refusing to mix a vibe split into it ({destination})"
    )


def _already_copied(source: Path, target: Path) -> bool:
    """True when `target` is already a copy of `source`.

    Re-running a split otherwise rewrites every file, which on a cloud-synced
    library means re-uploading gigabytes and triggering a fresh round of
    eviction. Size plus mtime is what copy2 preserves, so it is the honest
    comparison; hashing gigabytes to save a copy would cost more than the copy.
    """
    if not target.exists():
        return False
    src, dst = source.stat(), target.stat()
    return src.st_size == dst.st_size and int(src.st_mtime) == int(dst.st_mtime)


def find_orphans(destination: Path, expected: set[str]) -> list[Path]:
    """Audio in a vibe folder that its playlist no longer holds.

    Reported, never deleted: the folder is the user's, and a track dropped from a
    playlist is not consent to delete the file (settled decision).
    """
    if not destination.is_dir():
        return []
    return sorted(
        path
        for path in destination.iterdir()
        if path.is_file()
        and path.name not in expected
        and path.suffix.lower() in AUDIO_EXTENSIONS
    )


def _track_report(track: SpotifyTrack, found_at: Path | None = None) -> TrackReport:
    return TrackReport(
        track_id=track.track_id,
        artist=track.artist_display,
        title=track.title,
        url=TRACK_URL.format(track.track_id),
        found_at=found_at,
    )


def _missing_report(track_id: str, lookup: dict[str, SpotifyTrack]) -> TrackReport:
    """A vibe id with no file. Unknown ids (not in the master) report bare."""
    track = lookup.get(track_id)
    if track is not None:
        return _track_report(track)
    return TrackReport(track_id=track_id, artist="", title="", url=TRACK_URL.format(track_id))


def write_unripped_report(path: Path, tracks: list[TrackReport]) -> Path:
    """Write the TSV. Always one header row, even when there is nothing to rip."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(REPORT_HEADER)
        for track in tracks:
            writer.writerow([track.artist, track.title, track.url])
    return path


def find_elsewhere(
    library_root: Path,
    tracks: list[SpotifyTrack],
    exclude: list[Path],
) -> dict[str, Path]:
    """Hunt the whole library tree for tracks the master folder did not yield.

    Without this the report would tell the user to re-rip music they already own:
    thousands of MP3s live in sibling folders of the master.
    """
    if not tracks or not library_root.is_dir():
        return {}
    excluded = [folder.resolve() for folder in exclude]
    candidates = [
        path
        for path in collect_audio_files(library_root)
        if not any(folder == path.parent or folder in path.parents for folder in excluded)
    ]
    if not candidates:
        return {}
    return {
        result.track.track_id: result.path
        for result in match_files(candidates, tracks)
        if result.track
    }


def run_split(
    master_dir: Path,
    master_tracks: list[SpotifyTrack],
    vibes: list[VibeSelection],
    *,
    library_root: Path | None = None,
    dry_run: bool = False,
) -> SplitReport:
    """Copy the master folder's files into one sibling folder per vibe.

    `master_tracks` is passed in rather than fetched so the whole split is
    testable offline and so one Spotify round trip serves validation and split.
    """
    root = library_root or master_dir.parent
    report = SplitReport(master_dir=master_dir, library_root=root, dry_run=dry_run)
    report.matched = build_match_map(master_dir, master_tracks)
    lookup = {track.track_id: track for track in master_tracks}

    plans: list[tuple[VibeSplit, list[Path]]] = []
    for vibe in vibes:
        split = VibeSplit(folder=vibe.folder, destination=master_dir.parent / vibe.folder)
        sources: list[Path] = []
        for track_id in vibe.track_ids:
            source = report.matched.get(track_id)
            if source is None:
                split.missing.append(_missing_report(track_id, lookup))
            else:
                sources.append(source)
        split.refusal = inspect_destination(split.destination)
        split.refreshed = split.refusal is None and (split.destination / MARKER_NAME).is_file()
        report.vibes.append(split)
        if split.refused:
            # A refused folder is not ours: its contents are the user's, not
            # leftovers of a previous split, so they are not orphans.
            continue
        split.orphans = find_orphans(split.destination, {source.name for source in sources})
        plans.append((split, sources))

    report.estimated_bytes = estimate_bytes(
        [source for _, sources in plans for source in sources], COPY_SIZE_FACTOR
    )
    if not dry_run and report.estimated_bytes:
        check_free_space(master_dir.parent, report.estimated_bytes)

    for split, sources in plans:
        if not dry_run:
            split.destination.mkdir(parents=True, exist_ok=True)
            # Mark before copying. A split killed mid-copy would otherwise leave a
            # non-empty unmarked folder that the next run refuses as "the user's",
            # deadlocking the tool against its own leftovers.
            _write_marker(split.destination)
        for source in sources:
            target = split.destination / source.name
            if _already_copied(source, target):
                split.unchanged.append(target)
                continue
            if not dry_run:
                try:
                    shutil.copy2(source, target)
                except OSError as error:
                    # A cloud-evicted source raises ETIMEDOUT here while macOS
                    # tries to fetch it. One unreachable file must not abort a
                    # multi-gigabyte split that has already copied real work.
                    target.unlink(missing_ok=True)
                    split.failures.append(CopyFailure(source, _explain(error)))
                    continue
            split.copied.append(target)

    _report_unripped(report, master_tracks, vibes)
    return report


def _write_marker(destination: Path) -> None:
    """Stamp the folder as ours, so the next run may refresh rather than refuse."""
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    (destination / MARKER_NAME).write_text(
        f"Written by `retag split` at {stamp}.\nDelete this file to lock the folder.\n",
        encoding="utf-8",
    )


def _report_unripped(
    report: SplitReport,
    master_tracks: list[SpotifyTrack],
    vibes: list[VibeSelection],
) -> None:
    """Fill in master-only, unripped and already-owned lists, and write the TSV."""
    in_a_vibe = {track_id for vibe in vibes for track_id in vibe.track_ids}
    report.master_only = [
        _track_report(track) for track in master_tracks if track.track_id not in in_a_vibe
    ]

    unplaced = [track for track in master_tracks if track.track_id not in report.matched]
    elsewhere = find_elsewhere(
        report.library_root,
        unplaced,
        # Only folders this run wrote into are excluded. A *refused* folder is
        # untouched library, and a track sitting in one is owned, not unripped.
        exclude=[
            report.master_dir,
            *(split.destination for split in report.vibes if not split.refused),
        ],
    )
    for track in unplaced:
        found_at = elsewhere.get(track.track_id)
        if found_at is not None:
            report.owned_elsewhere.append(_track_report(track, found_at=found_at))
        else:
            report.unripped.append(_track_report(track))

    report.report_path = report.master_dir / REPORT_NAME
    if report.dry_run:
        return
    write_unripped_report(report.report_path, report.unripped)


