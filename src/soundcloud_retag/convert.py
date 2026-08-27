"""Convert audio to AIFF and prove the audio survived the round trip unchanged.

Verification is deliberately two-pronged. `ffmpeg -f md5 -` on its own is unsound twice over:
it hashes the whole mux (unstable interleave once cover art is embedded), and the md5 muxer
normalises everything to pcm_s16le first, so a 24-bit source truncated to 16-bit output hashes
IDENTICALLY. A caller that trusts that hash deletes the user's only full-depth copy.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"


class FFmpegNotFoundError(RuntimeError):
    """Raised when a required binary is absent: an environment fault, not a failed check."""


@dataclass(frozen=True)
class StreamInfo:
    """The audio stream properties that a lossless conversion must preserve."""

    sample_fmt: str
    sample_rate: int
    channels: int
    bit_depth: int | None = None
    """Integer depth of the samples, or None for lossy codecs that decode to float (mp3, aac)."""


@dataclass(frozen=True)
class ConvertResult:
    """Whether the transcode succeeded, and ffmpeg's own error if it did not."""

    ok: bool
    error: str

    def __bool__(self) -> bool:
        """Truthy on success, so existing `if not convert_to_aiff(...)` reads naturally."""
        return self.ok


@dataclass(frozen=True)
class VerifyResult:
    """A verdict, never an exception: callers may delete the source, so failure must be explicit."""

    ok: bool
    reason: str
    audio_md5: str | None = None
    """The verified source hash, so callers can re-check the file after tagging."""


def _require(binary: str) -> None:
    if shutil.which(binary) is None:
        raise FFmpegNotFoundError(
            f"{binary} was not found on PATH; install it (e.g. `brew install ffmpeg`) and retry"
        )


#: ffmpeg on a ~28MB file takes well under a second; ten minutes means it hung.
SUBPROCESS_TIMEOUT = 600


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a binary with no stdin and a hard timeout.

    ffmpeg reads stdin when it thinks a file might be interactive, so an
    unattended run could block forever; DEVNULL closes that. A timeout is
    reported as a normal non-zero result so callers clean up rather than
    seeing an exception escape from what they treat as a verdict.
    """
    try:
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=SUBPROCESS_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args, returncode=124, stdout="", stderr=f"timed out after {SUBPROCESS_TIMEOUT}s"
        )


def require_binaries() -> None:
    """Assert both binaries exist, so callers can fail before doing expensive work."""
    _require(FFMPEG)
    _require(FFPROBE)


def convert_to_aiff(source: Path, destination: Path) -> "ConvertResult":
    """Transcode to 16-bit big-endian PCM AIFF, dropping metadata so tags are rewritten clean.

    Writes to a `.part` staging name and renames only on success. A killed
    ffmpeg would otherwise leave a truncated file at the real destination,
    which a later run would treat as a finished conversion. `.part` is not in
    naming.AUDIO_EXTENSIONS, so a leftover is invisible to file collection.
    """
    _require(FFMPEG)
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = destination.with_name(destination.name + ".part")
    result = _run(
        [
            FFMPEG, "-v", "error", "-y",
            "-i", str(source),
            "-map_metadata", "-1",
            "-c:a", "pcm_s16be",
            # The staging name ends .part, so ffmpeg cannot infer the container
            # from the extension the way it does for a real .aiff path.
            "-f", "aiff",
            str(staging),
        ]
    )
    if result.returncode != 0:
        staging.unlink(missing_ok=True)
        # Carry ffmpeg's own words back. Reporting only "could not convert it"
        # made five transient failures indistinguishable from corrupt files.
        detail = result.stderr.strip().splitlines()
        return ConvertResult(False, detail[-1] if detail else f"ffmpeg exit {result.returncode}")
    os.replace(staging, destination)
    return ConvertResult(True, "")


def probe_stream(path: Path) -> StreamInfo | None:
    """Return the first audio stream's format, or None if the file cannot be probed."""
    _require(FFPROBE)
    result = _run(
        [
            FFPROBE, "-v", "error",
            "-select_streams", "a:0",
            "-show_entries", "stream=sample_fmt,sample_rate,channels,"
            "bits_per_sample,bits_per_raw_sample",
            "-of", "json",
            str(path),
        ]
    )
    if result.returncode != 0:
        return None
    try:
        streams = json.loads(result.stdout).get("streams", [])
    except json.JSONDecodeError:
        return None
    if not streams:
        return None
    stream = streams[0]
    try:
        return StreamInfo(
            sample_fmt=stream["sample_fmt"],
            sample_rate=int(stream["sample_rate"]),
            channels=int(stream["channels"]),
            bit_depth=_bit_depth(stream),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _bit_depth(stream: dict) -> int | None:
    """ffprobe reports depth in two fields; FLAC uses only bits_per_raw_sample, WAV only the other.

    Both read 0/absent for lossy codecs, which genuinely have no integer depth to preserve.
    """
    for key in ("bits_per_raw_sample", "bits_per_sample"):
        try:
            depth = int(stream.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if depth > 0:
            return depth
    return None


def audio_md5(path: Path) -> str | None:
    """Hash decoded audio only, pinned to one codec, so muxing cannot perturb the digest."""
    _require(FFMPEG)
    result = _run(
        [
            FFMPEG, "-v", "error",
            "-i", str(path),
            "-map", "0:a",
            "-c:a", "pcm_s16le",
            "-f", "md5", "-",
        ]
    )
    if result.returncode != 0:
        return None
    digest = result.stdout.strip().removeprefix("MD5=")
    return digest or None


def verify_lossless(source: Path, output: Path) -> VerifyResult:
    """Pass only when the audio-only PCM hash AND the stream format both survive the conversion."""
    source_hash = audio_md5(source)
    if source_hash is None:
        return VerifyResult(False, f"could not decode source audio: {source}")
    output_hash = audio_md5(output)
    if output_hash is None:
        return VerifyResult(False, f"could not decode output audio: {output}")
    if source_hash != output_hash:
        return VerifyResult(
            False, f"PCM hash mismatch: source {source_hash} != output {output_hash}"
        )

    source_info = probe_stream(source)
    if source_info is None:
        return VerifyResult(False, f"could not probe source stream: {source}")
    output_info = probe_stream(output)
    if output_info is None:
        return VerifyResult(False, f"could not probe output stream: {output}")

    if source_info.sample_rate != output_info.sample_rate:
        return VerifyResult(
            False,
            f"sample rate changed: {source_info.sample_rate} -> {output_info.sample_rate}",
        )
    if source_info.channels != output_info.channels:
        return VerifyResult(
            False, f"channel count changed: {source_info.channels} -> {output_info.channels}"
        )
    # The hash is taken at s16le on both sides, so it is blind to depth loss above 16 bits;
    # this comparison is the only thing standing between a 24-bit master and silent truncation.
    if source_info.bit_depth is not None:
        output_depth = output_info.bit_depth or 0
        if output_depth < source_info.bit_depth:
            return VerifyResult(
                False,
                f"bit depth reduced: {source_info.bit_depth}-bit {source_info.sample_fmt} -> "
                f"{output_depth}-bit {output_info.sample_fmt}",
            )

    return VerifyResult(True, f"{source_hash} @ {output_info.sample_fmt}/"
                              f"{output_info.sample_rate}Hz/{output_info.channels}ch")
