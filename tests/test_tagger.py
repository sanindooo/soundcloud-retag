"""Container-level tagging tests: a tagged file must still parse as its own format."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from mutagen.aiff import AIFF
from mutagen.id3 import ID3
from mutagen.wave import WAVE

from soundcloud_retag.matching import SpotifyTrack
from soundcloud_retag.tagger import resolve_collision, write_tags

FFMPEG = shutil.which("ffmpeg") or "/usr/local/bin/ffmpeg"
FFPROBE = shutil.which("ffprobe") or "/usr/local/bin/ffprobe"

pytestmark = pytest.mark.skipif(
    not (Path(FFMPEG).exists() and Path(FFPROBE).exists()),
    reason="ffmpeg/ffprobe required to build and inspect real audio fixtures",
)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=True)


def _make_audio(path: Path, codec: str) -> Path:
    """One second of sine — small enough to keep the suite fast, real enough to parse."""
    _run(FFMPEG, "-y", "-f", "lavfi", "-i", "sine=f=440:d=1", "-c:a", codec, str(path))
    return path


def _make_jpeg(path: Path) -> bytes:
    _run(FFMPEG, "-y", "-f", "lavfi", "-i", "color=c=red:s=32x32:d=1", "-frames:v", "1", str(path))
    return path.read_bytes()


def _ffprobe(path: Path) -> dict:
    """ffprobe is the arbiter here: mutagen will happily read a corrupt container."""
    result = _run(
        FFPROBE,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    )
    return json.loads(result.stdout)


@pytest.fixture
def track() -> SpotifyTrack:
    return SpotifyTrack(
        track_id="1a2b3c",
        title="Test Title",
        artists=["Test Artist", "Second Artist"],
        primary_artist_id="artist-id",
        album="Test Album",
        release_date="2019-05-01",
        artwork_url="https://example.invalid/cover.jpg",
        genres=["deep house", "melodic techno"],
    )


@pytest.fixture
def artwork(tmp_path: Path) -> Path:
    cover = tmp_path / "cover.jpg"
    _make_jpeg(cover)
    return cover


def _assert_all_frames(tags: ID3, track: SpotifyTrack) -> None:
    assert tags.version[:2] == (2, 3)
    assert tags["TIT2"].text == [track.title]
    assert tags["TPE1"].text == [track.artist_display]
    assert tags["TPE2"].text == [track.artists[0]]
    assert tags["TALB"].text == [track.album]
    assert tags["TCON"].text == ["; ".join(track.genres)]
    assert len(tags.getall("APIC")) == 1


def test_aiff_round_trips_through_mutagen(tmp_path: Path, track: SpotifyTrack, artwork: Path):
    path = _make_audio(tmp_path / "clip.aiff", "pcm_s16be")

    write_tags(path, track, artwork)

    tags = AIFF(path).tags
    assert tags.version == (2, 3, 0)
    _assert_all_frames(tags, track)


def test_aiff_container_survives_tagging(tmp_path: Path, track: SpotifyTrack, artwork: Path):
    path = _make_audio(tmp_path / "clip.aiff", "pcm_s16be")

    write_tags(path, track, artwork)

    probed = _ffprobe(path)
    assert "aiff" in probed["format"]["format_name"]
    assert any(
        stream.get("disposition", {}).get("attached_pic") == 1 for stream in probed["streams"]
    )


def test_aif_extension_is_handled(tmp_path: Path, track: SpotifyTrack, artwork: Path):
    path = _make_audio(tmp_path / "clip.aif", "pcm_s16be")

    write_tags(path, track, artwork)

    assert "aiff" in _ffprobe(path)["format"]["format_name"]
    _assert_all_frames(AIFF(path).tags, track)


def test_retagging_aiff_overwrites_rather_than_duplicating(
    tmp_path: Path, track: SpotifyTrack, artwork: Path
):
    path = _make_audio(tmp_path / "clip.aiff", "pcm_s16be")
    write_tags(path, track, artwork)

    second = SpotifyTrack(
        track_id="9z8y7x",
        title="Second Title",
        artists=["Other Artist"],
        primary_artist_id="other-id",
        album="Other Album",
        release_date="2021-02-03",
        artwork_url="https://example.invalid/other.jpg",
        genres=["ambient"],
    )
    write_tags(path, second, artwork)

    tags = AIFF(path).tags
    _assert_all_frames(tags, second)
    assert len(tags.getall("TIT2")) == 1
    assert len(tags.getall("TPE1")) == 1
    assert "aiff" in _ffprobe(path)["format"]["format_name"]


def test_wav_still_round_trips(tmp_path: Path, track: SpotifyTrack, artwork: Path):
    path = _make_audio(tmp_path / "clip.wav", "pcm_s16le")

    write_tags(path, track, artwork)

    _assert_all_frames(WAVE(path).tags, track)
    assert "wav" in _ffprobe(path)["format"]["format_name"]


def test_case_only_rename_is_not_treated_as_a_collision(tmp_path):
    """macOS is case-insensitive: `one.wav` -> `One.wav` is a rename, not a clash.

    Comparing resolve() alone saw the destination as "existing" with a
    different string and invented a ' (2)' suffix, so a track whose title
    differed from its filename only in capitalisation gained a duplicate
    marker it never earned.
    """
    source = tmp_path / "one.wav"
    source.write_bytes(b"audio")
    assert resolve_collision(tmp_path / "One.wav", source).name == "One.wav"


def test_a_genuine_collision_still_gets_a_suffix(tmp_path):
    source = tmp_path / "source.wav"
    source.write_bytes(b"audio")
    (tmp_path / "taken.wav").write_bytes(b"other")
    assert resolve_collision(tmp_path / "taken.wav", source).name == "taken (2).wav"
