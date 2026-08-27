"""Write ID3 metadata and embedded artwork, then rename the file on disk."""

import hashlib
from pathlib import Path

import httpx
from mutagen.aiff import AIFF
from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, ID3NoHeaderError
from mutagen.wave import WAVE

from .matching import MatchResult, SpotifyTrack
from .naming import build_filename


def fetch_artwork(artwork_url: str, artwork_dir: Path) -> Path | None:
    """Download cover art once and cache it by URL hash."""
    if not artwork_url:
        return None
    artwork_dir.mkdir(parents=True, exist_ok=True)
    cached = artwork_dir / f"{hashlib.sha1(artwork_url.encode()).hexdigest()}.jpg"
    if cached.exists():
        return cached
    try:
        response = httpx.get(artwork_url, timeout=30.0, follow_redirects=True)
        response.raise_for_status()
    except httpx.HTTPError:
        return None
    cached.write_bytes(response.content)
    return cached


def _open_id3(path: Path) -> tuple[ID3, object]:
    """WAV keeps ID3 in a RIFF chunk; mutagen's WAVE handles that for us."""
    if path.suffix.lower() in {".wav", ".wave"}:
        container = WAVE(path)
        if container.tags is None:
            container.add_tags()
        return container.tags, container
    # AIFF is the same story: ID3 lives in an "ID3 " chunk inside the FORM
    # container. Bare ID3(path).save() would write the tag at byte 0, clobbering
    # the FORM header and leaving a file no decoder will open.
    if path.suffix.lower() in {".aiff", ".aif"}:
        container = AIFF(path)
        if container.tags is None:
            container.add_tags()
        return container.tags, container
    try:
        return ID3(path), None
    except ID3NoHeaderError:
        tags = ID3()
        tags.save(path)
        return ID3(path), None


def write_tags(path: Path, track: SpotifyTrack, artwork_path: Path | None) -> None:
    tags, container = _open_id3(path)
    tags.setall("TIT2", [TIT2(encoding=3, text=track.title)])
    tags.setall("TPE1", [TPE1(encoding=3, text=track.artist_display)])
    if track.artists:
        tags.setall("TPE2", [TPE2(encoding=3, text=track.artists[0])])
    if track.album:
        tags.setall("TALB", [TALB(encoding=3, text=track.album)])
    if track.genres:
        tags.setall("TCON", [TCON(encoding=3, text="; ".join(track.genres))])
    if track.release_date:
        tags.setall("TDRC", [TDRC(encoding=3, text=track.release_date[:4])])
    if artwork_path and artwork_path.exists():
        tags.delall("APIC")
        tags.add(
            APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,  # front cover
                desc="Cover",
                data=artwork_path.read_bytes(),
            )
        )
    # Rekordbox's WAV support for ID3v2.4 is unreliable — it silently drops
    # frames. v2.3 is read correctly, so downgrade before saving. update_to_v23()
    # also converts the v2.4-only TDRC year frame into TYER.
    tags.update_to_v23()
    if container is not None:
        container.save(v2_version=3)
    else:
        tags.save(path, v2_version=3)


def target_path(result: MatchResult) -> Path:
    assert result.track is not None
    filename = build_filename(
        result.track.artist_display, result.track.title, result.path.suffix.lower()
    )
    return result.path.with_name(filename)


def _is_same_file(destination: Path, source: Path) -> bool:
    """True when both paths name one file on disk.

    macOS is case-insensitive, so renaming `one.wav` to `One.wav` finds the
    destination already "existing" while the resolved strings still differ.
    Comparing resolve() alone reads that as a collision and invents a
    spurious ' (2)' suffix. samefile() compares inode identity instead.
    """
    try:
        return destination.samefile(source)
    except OSError:
        return False


def resolve_collision(destination: Path, source: Path | None) -> Path:
    """Never clobber: append ' (2)', ' (3)' … if the target name is taken.

    `source` is the file allowed to already occupy `destination` — a rename onto
    itself is not a collision. Pass None when there is no such exemption, as when
    resolving a *new* output path: granting the exemption there would hand back
    the source's own path and authorise overwriting the input.
    """
    if not destination.exists():
        return destination
    if source is not None and _is_same_file(destination, source):
        return destination
    counter = 2
    while True:
        candidate = destination.with_name(f"{destination.stem} ({counter}){destination.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1
