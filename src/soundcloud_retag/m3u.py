"""Write one .m3u8 per vibe, pointing at the master folder.

The folder split copies audio into sibling vibe folders. That is right for a USB
export and wrong for a Rekordbox collection: Rekordbox keys the collection on
absolute path, so the same song at two paths becomes two tracks with two
analyses and two sets of cue points.

A playlist file carries no audio — only paths. Every vibe references the single
copy in the master folder, so a track can appear in five playlists and still be
one entry in the collection.
"""

from dataclasses import dataclass
from pathlib import Path

from .splitter import VibeSelection


@dataclass
class PlaylistWrite:
    """One generated playlist file and what went into it."""

    folder: str
    path: Path
    written: int
    missing: list[str]


def _sanitise(folder: str) -> str:
    """A vibe folder name reduced to a safe filename stem."""
    cleaned = folder.strip().replace("/", "-").replace("\\", "-")
    return cleaned or "playlist"


def render_m3u8(paths: list[Path]) -> str:
    """The #EXTM3U body for `paths`, one absolute path per line.

    Absolute paths, not relative: Rekordbox resolves each entry against the
    collection by path, and a relative entry would resolve against wherever the
    playlist file happens to sit.
    """
    lines = ["#EXTM3U"]
    lines.extend(str(path.resolve()) for path in paths)
    return "\n".join(lines) + "\n"


def write_vibe_playlists(
    selections: list[VibeSelection],
    match_map: dict[str, Path],
    output_dir: Path,
    dry_run: bool = False,
) -> list[PlaylistWrite]:
    """Write one playlist per vibe into `output_dir`.

    `match_map` is the same track-id -> local-file mapping the folder split
    uses, so a track the matcher could not attribute is reported as missing
    here exactly as it would be skipped there.
    """
    results: list[PlaylistWrite] = []
    for selection in selections:
        paths: list[Path] = []
        missing: list[str] = []
        for track_id in selection.track_ids:
            found = match_map.get(track_id)
            if found is None:
                missing.append(track_id)
            else:
                paths.append(found)

        target = output_dir / f"{_sanitise(selection.folder)}.m3u8"
        if not dry_run:
            output_dir.mkdir(parents=True, exist_ok=True)
            # utf-8 without BOM; .m3u8 is by definition the UTF-8 variant.
            target.write_text(render_m3u8(paths), encoding="utf-8")
        results.append(
            PlaylistWrite(
                folder=selection.folder,
                path=target,
                written=len(paths),
                missing=missing,
            )
        )
    return results
