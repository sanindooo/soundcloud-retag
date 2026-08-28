---
module: soundcloud_retag
date: 2026-08-28
problem_type: integration_issue
component: tooling
severity: high
symptoms:
  - "TimeoutError Errno 60 Operation timed out from shutil.copy2 on a local-looking path"
  - "A run appears to hang with no output, then is killed"
  - "A few files fail an operation and then succeed on retry, with no pattern in the files themselves"
  - "ls -lO reports a file as compressed,dataless"
root_cause: incomplete_setup
resolution_type: config_change
related_components:
  - documentation
tags:
  - icloud
  - macos
  - file-provider
  - etimedout
  - dataless
  - partial-failure
---

# ETIMEDOUT on a local path means the file is cloud-evicted, not that the disk is broken

## Problem

A 4.4GB music library lived under `~/Documents` on macOS with "Desktop & Documents Folders"
iCloud sync enabled. When space runs low, macOS evicts a file's *contents* to iCloud and
leaves a stub behind: the path still exists, `os.stat` still works, `st_size` is still the
real size. Only the bytes are gone. Reading one blocks while macOS fetches it from iCloud,
and raises `TimeoutError: [Errno 60] Operation timed out` when that fetch stalls.

Nothing about that failure looks like a network problem. The path is local, the metadata is
intact, and the errno — `ETIMEDOUT` — is the one you associate with sockets, not with a
folder you can see in Finder. So the failure gets attributed to whatever else was in the
frame: a slow copy, a flaky encoder, a corrupt source file.

Identifying it cost most of a day, across three separate failures that each looked like a
different bug.

## Symptoms

- `shutil.copy2` raises `TimeoutError: [Errno 60]` through `_fastcopy_fcopyfile`, aborting a
  multi-gigabyte run partway and losing 19 already-copied files plus every queued folder.
- A conversion run produces no output for a long stretch and looks hung. It is not hung; it
  is blocked inside a read while macOS downloads the file.
- A small subset of files (5 of 99) fail conversion with `ffmpeg could not convert it`
  (`src/soundcloud_retag/cli.py:384`) and then convert cleanly on retry — because the first
  attempt triggered the download that the second attempt benefited from.
- `os.stat(path)` returns correct size and mtime for a file whose bytes are not on disk.
- `ls -lO` prints `compressed,dataless` for the affected files.

## What Didn't Work

Each of these was internally plausible. That is the point — the failure mode wears whatever
costume the surrounding code provides.

**1. "The hang is a silent 4.5GB backup copy."** A conversion run stalled with no output and
was killed. The tool does touch large amounts of data, so a theory that some step was quietly
duplicating the library explained the wall-clock time and the silence perfectly. It was
wrong: the process was blocked inside a single read waiting on iCloud. The tell that was
missed — a backup copy would have grown a destination on disk, and nothing was growing.

**2. "ffmpeg is flaky, or those five sources are corrupt."** Five of 99 files failed
conversion and then succeeded on retry. Transient encoder failure is a real phenomenon, and
the repo even documents retrying before concluding a file is broken (`CLAUDE.md:103-107`). A
false correlation then hardened the theory: those five files were 44.1kHz where the rest were
48kHz. A sample-rate-specific encoder bug is a *good* hypothesis. It is also unfalsifiable
from the failure text alone, and it sent the investigation into ffmpeg rather than into the
filesystem. The retry "fix" worked for the wrong reason — the first attempt had kicked off
the download.

**3. "The disk or the file is faulty."** The `split` crash produced a Python traceback ending
in `TimeoutError: [Errno 60]` inside `shutil.copy2` -> `_fastcopy_fcopyfile`. A raw errno at
the bottom of a stdlib copy path reads as hardware or filesystem corruption. `ETIMEDOUT` is
the signature of a *file provider* that could not materialise the file in time, but nothing
in the traceback says so, and the path being local argues against it.

**4. The check that returned zero — the false negative that mattered most.** An early
hypothesis *was* iCloud eviction, and it was tested: count files carrying the dataless flag.
The answer was zero, and the hypothesis was dropped for the rest of the day.

That check was correct when it ran, and useless anyway. Everything in the folder had just
been read by the previous step, so everything was materialised. Eviction happened
*afterwards*: the conversion wrote 4.3GB of new files, iCloud began uploading them, and macOS
reclaimed space by evicting the sources. The check measured a state that the very next
operation would change. Confirmed live while writing this: hours after a full manual
download, 75 of the 103 files were dataless again.

## Solution

Detection. The stub carries the `SF_DATALESS` flag (`0x40000000`) in `st_flags`:

```python
SF_DATALESS = 0x40000000

def is_dataless(path: Path) -> bool:
    try:
        return bool(os.stat(path).st_flags & SF_DATALESS)
    except OSError:
        return False
```

That is `src/soundcloud_retag/splitter.py:63-75`. From a shell, `ls -lO` prints
`compressed,dataless` on the same files.

Three changes, all of them resilience rather than cure:

1. **Per-file failure instead of an aborted run.** `shutil.copy2` is wrapped per source in
   `run_split`, and an `OSError` records a `CopyFailure` and continues
   (`src/soundcloud_retag/splitter.py:319-334`). The partial target is unlinked so no stub is
   left behind. `CopyFailure` is at `splitter.py:84-89`, collected on
   `VibeSplit.failures` (`splitter.py:102`) and rendered as a `failed` column
   (`src/soundcloud_retag/cli.py:596-598`).
2. **`ETIMEDOUT` is translated, not surfaced raw.** `_explain`
   (`src/soundcloud_retag/splitter.py:78-81`) turns errno 60 into
   `"timed out fetching from iCloud — the file is evicted, not local"`. A user who sees that
   string does not spend a day on ffmpeg.
3. **An up-front count and warning at the point of use.** Before the split runs, the CLI
   counts dataless files in the master folder and warns with the Finder remedy
   (`src/soundcloud_retag/cli.py:568-575`).

Regression coverage: `tests/test_splitter.py:296-325` injects `OSError(errno.ETIMEDOUT)` for
one source and asserts the other two still copy, the failure is recorded, the reason names
iCloud rather than a bare errno, and no stub is left in the destination.

**None of this makes an un-downloaded file readable.** The real fix is environmental: move
the library out of the synced folder (`~/Music` is not synced), or Finder -> right-click ->
**Download Now**, then **Keep Downloaded**. Documented at `README.md:96-99` and
`CLAUDE.md:74-90`.

## Why This Works

`SF_DATALESS` is the kernel's own answer to the exact question being asked — "are this file's
bytes actually here?" — so it distinguishes an evicted stub from a real file without reading
anything, which is the only way to ask cheaply. Everything else the tool can observe (path
exists, `st_size`, mtime) is metadata the stub deliberately preserves, which is why every
earlier diagnostic came back clean.

Translating the errno works because `ETIMEDOUT` from a `copy2` on a local path has exactly
one realistic cause on macOS: a file provider that could not materialise the file. Naming
that cause in the message converts an eight-hour investigation into a one-line read.

Per-item degradation works because the failure is per-file and transient by nature. One
unreachable source says nothing about the next one, so aborting the batch throws away good
work in response to information that does not generalise. Recording and continuing preserves
the 19 copies that succeeded and still surfaces the problem in the report. It composes with
the existing size-plus-mtime skip in `_already_copied`
(`src/soundcloud_retag/splitter.py:182-193`), so a re-run after downloading the stragglers
copies only what actually failed rather than re-writing gigabytes and provoking a fresh round
of eviction.

The up-front warning works precisely *because* it is not trusted as a gate. It runs
immediately before the copy loop and only reports; the per-file handler is what actually
catches the files that get evicted between the warning and their turn in the loop.

## Prevention

- **`ETIMEDOUT` (errno 60) from a local-looking path is a network filesystem or a file
  provider — not a disk fault.** iCloud Drive, OneDrive, Dropbox smart-sync, Google Drive
  File Stream, and NFS/SMB mounts all produce it. Check for it *before* diagnosing anything
  else. On macOS the specific test is the `SF_DATALESS` flag in `st_flags`, or
  `ls -lO | grep dataless`.
- **A point-in-time check for a transient state proves only that the state was absent at that
  instant.** Eviction, cache expiry, lock contention, and quota exhaustion all move on their
  own schedule — and a preceding step that reads or writes bulk data can *cause* the state to
  appear. Re-check at the point of failure, not once at the start, and never retire a
  hypothesis on a single negative sample of a moving quantity.
- **A plausible correlation found inside a small failing subset is usually a coincidence.**
  Five failures sharing a 44.1kHz sample rate out of 99 files is the kind of pattern that
  feels like evidence and is not. Before building on a correlation drawn from a handful of
  cases, check whether the property is actually causal — here, converting one of those files
  in isolation would have succeeded, which kills the theory in a minute.
- **Bulk file operations should degrade per item, not abort, whenever one unreachable input
  is a realistic condition.** Catch per item, record what failed and why, continue, and report
  at the end. An exception that escapes the loop discards every unit of work already done and
  every unit still queued, and the larger the batch the more expensive that trade gets.
- **Translate errnos into causes at the boundary where the cause is known.** The layer that
  knows the operation was "copy an audio file out of the user's library" is the layer that can
  say "iCloud". Passing a bare errno up costs the reader the entire diagnosis.
- **Large working data does not belong in a cloud-synced folder.** `~/Documents` and
  `~/Desktop` are synced by default on macOS with that option on. The failure mode is silent
  until it is expensive, and it is not confined to scripts: DJ software indexes tracks by
  absolute path and loads the audio on demand, so an evicted track can fail to load mid-set.
  Keep working libraries in `~/Music` or another unsynced location.
