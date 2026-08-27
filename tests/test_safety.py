"""Preflight safety checks: disk space and backups must fail closed."""

import re
import shutil
from pathlib import Path

import pytest

from soundcloud_retag.safety import check_free_space, ensure_backup, estimate_bytes

_SIZE_RE = re.compile(r"\d+(?:\.\d+)?[KMGT]?B")


def _write(path: Path, size: int) -> Path:
    path.write_bytes(b"x" * size)
    return path


def test_estimate_bytes_wav_to_aiff_is_roughly_input_size(tmp_path: Path):
    files = [_write(tmp_path / "a.wav", 1_000_000), _write(tmp_path / "b.wav", 2_000_000)]

    assert estimate_bytes(files, factor=1.0) == 3_000_000


def test_estimate_bytes_mp3_to_aiff_is_roughly_4_8x(tmp_path: Path):
    mp3 = _write(tmp_path / "clip.mp3", 9_300_000)

    estimated = estimate_bytes([mp3], factor=4.8)

    # measured: a 9.3MB MP3 becomes ~44.7MB as AIFF
    assert 44_000_000 <= estimated <= 45_000_000


class _DiskUsage:
    def __init__(self, free: int):
        self.total = free * 10
        self.used = self.total - free
        self.free = free


def test_check_free_space_aborts_when_needed_exceeds_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: _DiskUsage(free=1_000_000_000))

    with pytest.raises(SystemExit) as exc_info:
        check_free_space(tmp_path, needed=2_000_000_000)

    message = str(exc_info.value)
    # message must name both the needed and available figures in human-readable units
    assert len(_SIZE_RE.findall(message)) >= 2, message


def test_check_free_space_aborts_when_needed_is_inside_the_margin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # 1_000_000_000 free; needed is under that, but needed * 1.10 exceeds it,
    # so this must still abort rather than run right up to the wire.
    free = 1_000_000_000
    needed = 950_000_000
    assert needed < free
    assert needed * 1.10 > free
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: _DiskUsage(free=free))

    with pytest.raises(SystemExit):
        check_free_space(tmp_path, needed=needed)


def test_check_free_space_passes_when_comfortably_below_margin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: _DiskUsage(free=1_000_000_000))

    check_free_space(tmp_path, needed=500_000_000)  # should not raise


def test_ensure_backup_creates_full_copy_when_none_exists(tmp_path: Path):
    folder = tmp_path / "music"
    folder.mkdir()
    _write(folder / "track1.wav", 1000)
    (folder / "sub").mkdir()
    _write(folder / "sub" / "track2.wav", 500)

    backup = ensure_backup(folder)

    assert backup == folder.with_name("music.backup")
    assert (backup / "track1.wav").read_bytes() == b"x" * 1000
    assert (backup / "sub" / "track2.wav").read_bytes() == b"x" * 500


def test_ensure_backup_does_not_recopy_existing_backup(tmp_path: Path):
    folder = tmp_path / "music"
    folder.mkdir()
    _write(folder / "track1.wav", 1000)

    first = ensure_backup(folder)
    marker = first / "track1.wav"
    original_mtime = marker.stat().st_mtime

    # mutate the source after the first backup, so a recopy would be detectable
    _write(folder / "track1.wav", 9999)
    _write(folder / "new_track.wav", 42)

    second = ensure_backup(folder)

    assert second == first
    assert marker.stat().st_mtime == original_mtime
    assert marker.read_bytes() == b"x" * 1000  # untouched by the later mutation
    assert not (second / "new_track.wav").exists()  # new file never copied over


def test_partial_backup_is_not_accepted_as_the_rollback(tmp_path, monkeypatch):
    """A run killed mid-copy must not leave a partial backup the next run trusts.

    ensure_backup stages into <folder>.backup.partial and renames only on
    success, so an interrupted copy leaves the staging name — not a
    half-populated <folder>.backup that looks complete.
    """
    folder = tmp_path / "music"
    folder.mkdir()
    (folder / "a.wav").write_bytes(b"a")
    (folder / "b.wav").write_bytes(b"b")

    from soundcloud_retag import safety

    real_clone = safety._clone_or_copy

    def die_midway(src, dst):
        real_clone(src, dst)
        raise KeyboardInterrupt("killed mid-copy")

    monkeypatch.setattr(safety, "_clone_or_copy", die_midway)
    with pytest.raises(KeyboardInterrupt):
        ensure_backup(folder)

    assert not (tmp_path / "music.backup").exists(), (
        "an interrupted copy must not leave a backup that looks complete"
    )


def test_stale_partial_backup_is_discarded_and_retried(tmp_path):
    """Leftover staging from a previous kill must be rebuilt, not reused."""
    folder = tmp_path / "music"
    folder.mkdir()
    (folder / "a.wav").write_bytes(b"a")
    stale = tmp_path / "music.backup.partial"
    stale.mkdir()
    (stale / "junk.wav").write_bytes(b"stale")

    backup = ensure_backup(folder)

    assert {p.name for p in backup.iterdir()} == {"a.wav"}
    assert not stale.exists()
