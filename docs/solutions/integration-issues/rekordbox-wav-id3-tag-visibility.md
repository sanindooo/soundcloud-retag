---
module: soundcloud_retag
date: 2026-08-26
problem_type: integration_issue
component: tooling
severity: high
symptoms:
  - "Rekordbox shows blank Artist and Genre columns for roughly half the imported tracks"
  - "Album artwork does not display for some imported WAV files"
  - "mutagen reads every tag back correctly, so the files appear correctly tagged on disk"
root_cause: config_error
resolution_type: code_fix
related_components:
  - documentation
tags:
  - rekordbox
  - id3
  - id3v2
  - wav
  - metadata
  - mutagen
  - dj-software
---

# Rekordbox does not reliably read ID3v2.4 tags in WAV files

## Problem

Tags written into WAV files as ID3v2.4 are read back perfectly by `mutagen` but appear
blank in Rekordbox for a large share of tracks. The files look correctly tagged by every
local check, so the failure appears to be in the writing step when it is actually in the
consuming application's parser.

## Symptoms

- Rekordbox shows empty Artist and Genre columns on roughly half the imported tracks.
- Some tracks show no album artwork.
- Verification on disk contradicts this completely — for the affected batch,
  `missing TPE1: 0`, `missing TCON: 0`, and artwork present on 63 of 63 tagged files.

The contradiction is the diagnostic signal: **the data is present, the reader is not
consuming it.**

## What Didn't Work

- **Verifying with the same library that wrote the tags.** `mutagen` reading its own output
  proves the bytes round-trip; it says nothing about whether a third-party parser accepts
  them. This is the core mistake — it produced false confidence that the write step was fine.
- **Assuming the tag write had partially failed.** The natural reading of "about 50% missing"
  is a flaky writer. Frame-level counts ruled this out immediately and should have been the
  first check, not a later one.

## Solution

Write **ID3v2.3**, not v2.4, into WAV files:

```python
# Rekordbox's WAV support for ID3v2.4 is unreliable — it silently drops
# frames. v2.3 is read correctly, so downgrade before saving. update_to_v23()
# also converts the v2.4-only TDRC year frame into TYER.
tags.update_to_v23()
container.save(v2_version=3)
```

See `src/soundcloud_retag/tagger.py:70-76`. Verify the version actually landed rather than
assuming the call took effect:

```python
from mutagen.wave import WAVE
assert WAVE(path).tags.version == (2, 3, 0)
```

**Re-import after any rename.** Rekordbox tracks files by path. Renaming orphans existing
collection entries, which then display stale or empty metadata regardless of what the file
now contains. Remove the affected tracks from the collection and re-add the folder — a
refresh is not sufficient.

## Why This Works

`mutagen` defaults to writing ID3v2.4. Rekordbox's WAV ID3 parser is built around v2.3 and
handles v2.4 frames inconsistently — it reads some and silently drops others, which is why
the failure is partial rather than total and looks like flakiness.

Two frames are version-specific, so a straight version downgrade is not enough on its own:
`TDRC` (the v2.4 date frame) has no v2.3 equivalent and must become `TYER`. `update_to_v23()`
performs that conversion; saving with `v2_version=3` without it would drop the year.

The partial-failure pattern is what disguises the root cause. A parser that rejected v2.4
outright would produce zero populated tracks and point straight at the version. One that
half-accepts it looks like an intermittent bug in the writer.

## Status — partially unresolved

The version fix is confirmed applied: all 63 files verified at `(2, 3, 0)` with artist,
genre and artwork frames present. **Some tracks still showed missing artist and artwork in
Rekordbox afterwards**, so v2.4 was not the only cause. Open hypotheses, untested:

1. **Stale collection entries.** The files were renamed twice, so entries may still point at
   old paths. A full remove-and-re-add has not yet been confirmed as performed.
2. **Rekordbox WAV artwork support is independently limited.** Embedded `APIC` in a RIFF ID3
   chunk is poorly supported across DJ software irrespective of ID3 version. AIFF or FLAC
   carry artwork far more reliably; converting is the likely fix if this is the cause.
3. **Untagged files in the same folder.** Four files in this batch were deliberately never
   tagged (no playlist match) and will legitimately show blank — they may be inflating the
   perceived failure count.

Check (1) first, since it is free. If artwork alone remains missing while artist and genre
populate, that isolates the cause to (2).

## Prevention

- **Never verify a tag write with the library that produced it.** Confirm in the consuming
  application, or at minimum assert the on-disk container version explicitly.
- **Assert the format, not just the content**: `WAVE(path).tags.version == (2, 3, 0)`.
- **Prefer a container built for metadata.** WAV carries ID3 in a bolted-on RIFF chunk with
  uneven support. AIFF and FLAC handle tags and artwork far more predictably; choose them
  when the pipeline controls the format.
- **Treat "roughly half" as a parser-compatibility signal**, not a flaky writer. Partial,
  reproducible failure across a uniform batch points at the reader.
- **Re-import rather than refresh after renaming** anything a path-indexed library tracks.

## References

- Implementation: `src/soundcloud_retag/tagger.py:70-76`
- Related: `docs/solutions/integration-issues/spotify-web-api-february-2026-breaking-changes.md`
