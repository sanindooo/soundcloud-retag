"""Verification tests.

The 24-bit case is the load-bearing one: a naive `ffmpeg -f md5 -` recipe PASSES it incorrectly,
because the md5 muxer normalises to pcm_s16le before hashing. A false pass there means the caller
deletes the user's only full-depth copy.
"""

import subprocess
from pathlib import Path

import pytest

from soundcloud_retag.convert import (
    FFmpegNotFoundError,
    convert_to_aiff,
    probe_stream,
    verify_lossless,
)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, capture_output=True)


def _sine(path: Path, *encode_args: str) -> Path:
    """One second of 440Hz keeps every fixture fast enough to regenerate per test."""
    _ffmpeg("-f", "lavfi", "-i", "sine=f=440:d=1", "-ar", "48000", *encode_args, str(path))
    return path


def _sine_with_cover(directory: Path) -> Path:
    cover = directory / "cover.png"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc=size=64x64:duration=1:rate=1",
        "-frames:v", "1", str(cover),
    )
    bare = _sine(directory / "bare.mp3", "-c:a", "libmp3lame", "-b:a", "192k")
    with_art = directory / "with_art.mp3"
    _ffmpeg(
        "-i", str(bare), "-i", str(cover),
        "-map", "0:a", "-map", "1:v", "-c", "copy",
        "-id3v2_version", "3", "-disposition:v", "attached_pic",
        str(with_art),
    )
    return with_art


def test_16bit_wav_converts_and_verifies(tmp_path: Path) -> None:
    source = _sine(tmp_path / "source.wav", "-c:a", "pcm_s16le")
    output = tmp_path / "out.aiff"

    assert convert_to_aiff(source, output)
    assert output.exists()
    assert verify_lossless(source, output).ok


def test_24bit_source_truncated_to_16bit_fails_verification(tmp_path: Path) -> None:
    """The PCM hashes MATCH here, so only the format comparison catches the lost 8 bits."""
    from soundcloud_retag.convert import audio_md5

    source = _sine(tmp_path / "source24.wav", "-c:a", "pcm_s24le")
    output = tmp_path / "out.aiff"
    assert convert_to_aiff(source, output)

    assert audio_md5(source) == audio_md5(output), "precondition: the naive hash check passes"

    result = verify_lossless(source, output)
    assert not result.ok
    assert "bit depth" in result.reason
    assert "24" in result.reason


def test_embedded_cover_art_verifies_deterministically(tmp_path: Path) -> None:
    """Hashing the whole mux is unstable with a second stream; we pin to `-map 0:a`."""
    source = _sine_with_cover(tmp_path)
    output = tmp_path / "out.aiff"
    assert convert_to_aiff(source, output)

    results = [verify_lossless(source, output) for _ in range(4)]
    assert all(result.ok for result in results)
    assert len({result.reason for result in results}) == 1


def test_flac_converts_and_verifies(tmp_path: Path) -> None:
    source = _sine(tmp_path / "source.flac", "-c:a", "flac")
    output = tmp_path / "out.aiff"

    assert convert_to_aiff(source, output)
    assert verify_lossless(source, output).ok


def test_mp3_converts_and_verifies(tmp_path: Path) -> None:
    """A lossy decode is bit-exact into PCM, so AIFF adds no further generation loss."""
    source = _sine(tmp_path / "source.mp3", "-c:a", "libmp3lame", "-b:a", "192k")
    output = tmp_path / "out.aiff"

    assert convert_to_aiff(source, output)
    assert probe_stream(source).bit_depth is None, "lossy sources have no integer depth to preserve"
    assert verify_lossless(source, output).ok


def test_truncated_output_fails_without_raising(tmp_path: Path) -> None:
    source = _sine(tmp_path / "source.wav", "-c:a", "pcm_s16le")
    output = tmp_path / "out.aiff"
    assert convert_to_aiff(source, output)
    output.write_bytes(output.read_bytes()[:5000])

    result = verify_lossless(source, output)
    assert not result.ok
    assert "mismatch" in result.reason


def test_corrupt_output_fails_without_raising(tmp_path: Path) -> None:
    source = _sine(tmp_path / "source.wav", "-c:a", "pcm_s16le")
    output = tmp_path / "out.aiff"
    output.write_bytes(b"not audio at all")

    result = verify_lossless(source, output)
    assert not result.ok
    assert "could not decode output audio" in result.reason


def test_missing_ffmpeg_names_the_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(FFmpegNotFoundError, match="ffmpeg"):
        convert_to_aiff(tmp_path / "source.wav", tmp_path / "out.aiff")

    with pytest.raises(FFmpegNotFoundError, match="ffprobe"):
        probe_stream(tmp_path / "source.wav")
