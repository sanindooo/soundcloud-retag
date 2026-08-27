"""Preflight checks that stop a run before it can exhaust disk or lose files.

The data volume this tool runs against sits at 96-97% capacity with only a
few GiB free, and the music library it retags has no existing backup. These
checks exist to fail loudly and early rather than leave a half-converted
library with no way back.
"""

import os
import shutil
import subprocess
from pathlib import Path

#: Extra headroom required above the raw estimate, so a run doesn't land
#: exactly on the wire and get killed by some other process's disk usage.
SPACE_MARGIN = 0.10


def estimate_bytes(paths: list[Path], factor: float) -> int:
    """Sum the on-disk size of `paths` and scale by `factor`.

    `factor` captures the expected growth from source format to output
    format (1.0 for WAV -> AIFF, which is roughly the same size; ~4.8 for
    MP3 -> AIFF, since decompressing to PCM inflates the file). Missing
    files contribute nothing rather than raising, since callers are
    estimating a batch, not verifying it exists.
    """
    total = 0
    for path in paths:
        if path.is_file():
            total += path.stat().st_size
    return int(total * factor)


def check_free_space(target: Path, needed: int) -> None:
    """Abort the run if `target`'s filesystem can't fit `needed` bytes plus margin.

    Raises SystemExit rather than returning a bool so callers can't
    accidentally proceed after ignoring the result.
    """
    free = shutil.disk_usage(target).free
    required = int(needed * (1 + SPACE_MARGIN))
    if free < required:
        raise SystemExit(
            f"Not enough free space at {target}: need {_human(required)} "
            f"(including {SPACE_MARGIN:.0%} margin), only {_human(free)} available."
        )


def ensure_backup(folder: Path) -> Path:
    """Copy `folder` to `<folder>.backup` if that doesn't already exist.

    Never overwrites an existing backup — once one exists it's the only
    rollback path, so silently recopying over it could destroy the one
    known-good copy of the library.
    """
    backup = folder.with_name(folder.name + ".backup")
    if backup.exists():
        return backup

    # Copy into a staging name first. A run killed mid-copytree would otherwise
    # leave a partial <folder>.backup that the next run trusts as a complete
    # rollback — the one failure mode a backup exists to prevent.
    staging = folder.with_name(folder.name + ".backup.partial")
    if staging.exists():
        shutil.rmtree(staging)
    _clone_or_copy(folder, staging)
    os.replace(staging, backup)
    return backup


def _clone_or_copy(source: Path, destination: Path) -> None:
    """Prefer an APFS clone; fall back to a byte copy elsewhere.

    shutil.copytree does real byte copies — measured at under 3 MB/s against
    this library, so a 4.5GB backup took ~25 minutes with no output and read as
    a hang. `cp -c` asks APFS for copy-on-write clones instead: near-instant,
    and it costs no extra space until one side is modified. Since the backup is
    only ever read, that space is never spent.
    """
    result = subprocess.run(
        ["cp", "-Rc", str(source), str(destination)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return
    # Not APFS, or cp lacks -c: correctness matters more than speed.
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination)


def _human(num_bytes: int) -> str:
    """Render a byte count as a human-readable size, e.g. '4.4GB'."""
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f}{unit}"
        value /= 1024
    return f"{value:.1f}TB"
