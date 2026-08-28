---
module: soundcloud_retag
date: 2026-08-26
last_updated: 2026-08-28
problem_type: integration_issue
component: tooling
severity: high
symptoms:
  - "Rekordbox shows blank Artist, Album and Genre columns for WAV files lacking RIFF LIST/INFO, and no artwork on any WAV"
  - "mutagen reads every tag back correctly, so the files look correctly tagged on disk"
  - "The same metadata displays fully once the audio is in an AIFF container"
root_cause: wrong_api
resolution_type: code_fix
related_components:
  - documentation
tags:
  - rekordbox
  - id3
  - wav
  - aiff
  - riff-info
  - metadata
  - mutagen
  - dj-software
---

# Rekordbox does not read ID3 tags inside a WAV

## Problem

Tags written into WAV files are read back perfectly by `mutagen` but display blank in
Rekordbox. The first investigation blamed ID3 version: `mutagen` defaults to ID3v2.4, and
downgrading to v2.3 is a real and necessary fix for other players, so it was applied. Tags
were **still** missing in Rekordbox afterwards, and the doc was left at "partially
unresolved" with three untested hypotheses.

A controlled test on 2026-08-27 settled it. Rekordbox does not read the ID3 chunk in a WAV
at all. It reads the RIFF `LIST/INFO` chunk. The version work was correct and irrelevant to
this reader: no ID3 version is readable in a WAV, because the chunk is never consulted.

## Symptoms

- Rekordbox shows empty Artist, Album and Genre columns for every WAV lacking a populated
  RIFF `LIST/INFO` chunk — roughly half the batch — and no artwork on any of them.
- Verification on disk contradicts this completely — `missing TPE1: 0`, `missing TCON: 0`,
  artwork present on all 63 tagged files, every one at `(2, 3, 0)`. The folder held 66 WAVs;
  the other three carried no ID3 chunk because the matcher never paired them with a track.
- The failure survives the ID3v2.3 downgrade, a rename, and a fresh import.
- The same metadata displays fully the moment the audio is in an AIFF or FLAC container.

The contradiction is the diagnostic signal: **the data is present, the reader is not
consuming it.** What the first pass got wrong was assuming the reader was consuming it
*badly* rather than not at all.

## What Didn't Work

- **Verifying with the same library that wrote the tags.** `mutagen` reading its own output
  proves the bytes round-trip; it says nothing about whether a third-party parser accepts
  them. This produced false confidence twice — once about the write step, and again about
  the v2.3 fix.
- **ID3v2.3 instead of ID3v2.4.** Applied, verified on disk at `(2, 3, 0)`, and it changed
  nothing in Rekordbox. Not wrong — v2.3 is the safer wire format and the code still writes
  it (`src/soundcloud_retag/tagger.py:78-85`) — just not the cause here.
- **Stale collection entries — DISPROVEN.** This was hypothesis (1) of the previous pass and
  the one it recommended checking first "since it is free". `TEST-D-wav-untouched.wav`, a
  byte-identical copy of a live blank-displaying file, was imported fresh after its prior
  collection entry was deleted. It still showed nothing. Path staleness is a real Rekordbox
  behaviour after a rename, but it was not what was happening here.
- **Chunk-id casing — DISPROVEN.** `mutagen` deliberately writes the chunk id in lowercase
  (`.venv/lib/python3.11/site-packages/mutagen/wave.py:43-45`, "Normalize ID3v2-tag-chunk to
  lowercase"), while much of the ecosystem writes `ID3 `. That made a two-byte fix look
  plausible and cheap. `TEST-E-wav-uppercase-ID3.wav` differed from D by exactly those two
  bytes and behaved identically: nothing displayed.
- **Trusting a matching percentage.** The RIFF-INFO theory was originally motivated by 30 of
  the folder's 66 files lacking `IART` (45%) against a user report of "about 50% missing". A rival
  hypothesis — stale entries after a double rename — predicted the same split, so the
  correlation discriminated nothing. Two reviewers flagged this before the test ran.

## Solution

**Convert to AIFF.** AIFF carries the identical ID3 frames in a container Rekordbox actually
reads, artwork included.

```bash
retag apply --to-aiff
```

Three pieces make that safe:

- `src/soundcloud_retag/convert.py:99-129` transcodes to `pcm_s16be` AIFF via a `.part`
  staging name, renaming only on success so a killed ffmpeg cannot leave a truncated file
  that a later run mistakes for a finished conversion.
- `src/soundcloud_retag/convert.py:198-239` refuses to call a conversion lossless unless the
  audio-only PCM hash **and** sample rate, channel count and bit depth all survive. The
  depth check is not redundant: the hash is taken at `s16le` on both sides and is therefore
  blind to a 24-bit master being truncated to 16-bit (`convert.py:1-7`).
- `src/soundcloud_retag/tagger.py:39-46` gives `_open_id3` an AIFF branch. This is
  load-bearing — a bare `ID3(path).save()` writes the tag at byte 0 and clobbers the FORM
  header, producing a file that looks fine on disk and opens in nothing. `cli.py:291-304`
  reopens and re-probes every tagged AIFF before the source becomes a deletion candidate.

**If you must stay on WAV**, populate the RIFF `LIST/INFO` chunk (`IART`, `INAM`, `IGNR`,
`IPRD`). `TEST-B-wav-riffinfo.wav` displayed artist, album and genre from INFO alone. This
tool does not write INFO, because it does not need to.

**Cover art in a WAV is not achievable.** RIFF INFO has no image field. Text is fixable in
WAV; artwork is not.

**Do not use FLAC.** `TEST-C-flac.flac` displayed everything, but Rekordbox itself raised a
device-compatibility warning on import: the XDJ-700 plays MP3, AAC, WAV and AIFF only.

**Re-import after any conversion or rename.** Rekordbox indexes by absolute path. Remove the
affected tracks from the collection and re-add the folder — a refresh is not sufficient.
`.retag-paths.tsv` maps old paths to new.

## Why This Works

The test was five files differing by one variable each, imported fresh:

| File | Differs how | Rekordbox shows |
|---|---|---|
| `TEST-D-wav-untouched.wav` | byte-identical copy of a live blank file | nothing |
| `TEST-E-wav-uppercase-ID3.wav` | 2 bytes: `id3 ` -> `ID3 ` chunk id | nothing |
| `TEST-B-wav-riffinfo.wav` | RIFF LIST/INFO populated | artist, album, genre — no artwork |
| `TEST-A-aiff.aiff` | AIFF container | everything, artwork included |
| `TEST-C-flac.flac` | FLAC container | everything, plus a CDJ/XDJ warning |

D and E isolate chunk-id case. B isolates the chunk Rekordbox reads. A and C isolate the
container. Together they say: the `id3 ` chunk is ignored in a WAV regardless of case, and
`LIST/INFO` is the only text source Rekordbox consults there.

Reading the chunk layout directly is what made this visible — WAV is a flat sequence of
`<4-byte id><4-byte little-endian size><payload>` chunks after the 12-byte RIFF header, with
odd sizes padded to even:

```python
import struct
with open(path, "rb") as f:
    f.seek(12)
    while (h := f.read(8)) and len(h) == 8:
        cid, size = struct.unpack("<4sI", h)
        print(cid, size)
        f.seek(size + (size % 2), 1)
```

On a real file that printed `fmt `, `LIST` (26 bytes, holding only the encoder string),
`data`, then `id3 ` — 99KB of correct, complete, v2.3 tags sitting 28MB into the file,
entirely ignored. Every local check was reading that 99KB. Rekordbox was reading the 26-byte
`LIST`.

The partial-failure pattern is what disguised this for a full round. Files that happened to
carry a populated `LIST/INFO` from an earlier tool displayed; files whose `LIST` held only an
encoder string did not. That split has nothing to do with the ID3 chunk, but it reads exactly
like a flaky writer or a half-compatible parser — which is how the investigation ended up on
ID3 versions.

The ID3v2.3 finding stands on its own merits for every other consumer, and `update_to_v23()`
is still required to convert the v2.4-only `TDRC` frame into `TYER` before a `v2_version=3`
save. It was simply never the reason Rekordbox showed blanks.

## Prevention

- **Never verify a tag write with the library that produced it.** Confirm in the consuming
  application. A round-trip through `mutagen` proves the bytes are well-formed, not that
  anything else will read them. This cost two rounds here: once believing the write was fine,
  once believing the v2.3 fix had worked.
- **A correlation a rival hypothesis predicts equally well is not evidence.** 45% missing
  `IART` against "about 50% missing" felt like confirmation, but stale collection entries
  predicted the identical number. Before running a test, ask which outcome would distinguish
  the hypotheses — then run *that* test. Five single-variable files settled in one session
  what a matching percentage could not have settled at all.
- **Test one variable per file.** D vs E is two bytes. B vs D is one chunk. A vs D is the
  container. Any file differing in two ways would have proved nothing.
- **Read the container layout before theorising about the tag.** Eight lines of `struct`
  showed the chunk order, and the 26-byte `LIST` next to the 99KB `id3 ` chunk made the
  answer obvious.
- **Prefer a container built for metadata.** WAV carries ID3 in a bolted-on chunk that a
  major consumer simply ignores, and has no artwork field at all. AIFF and FLAC carry tags
  and artwork natively; choose them when the pipeline controls the format.
- **Check target-device support before switching container.** FLAC displayed perfectly in
  Rekordbox and would not have played on the XDJ-700. Rekordbox's own import warning caught
  it — read those warnings.
- **Re-import rather than refresh after renaming** anything a path-indexed library tracks.

## References

- AIFF tagging branch: `src/soundcloud_retag/tagger.py:32-52`
- ID3v2.3 downgrade: `src/soundcloud_retag/tagger.py:78-85`
- Conversion and losslessness verification: `src/soundcloud_retag/convert.py:99-129`,
  `src/soundcloud_retag/convert.py:198-239`
- Post-tag AIFF readability gate: `src/soundcloud_retag/cli.py:291-304`
- `--to-aiff` flag and conversion flow: `src/soundcloud_retag/cli.py:377-410`,
  `src/soundcloud_retag/cli.py:432`
- Why that verification needs two mechanisms, and why a bare `ffmpeg -f md5 -` would have
  passed on a truncated file: `docs/solutions/best-practices/audio-losslessness-verification-pitfalls.md`
- Related: `docs/solutions/integration-issues/spotify-web-api-february-2026-breaking-changes.md`
