---
module: soundcloud_retag
date: 2026-08-28
problem_type: best_practice
component: tooling
severity: high
applies_when:
  - "Verifying that an audio format conversion was lossless"
  - "Any check whose verdict authorises deleting the original file"
  - "Working with audio files that carry embedded cover art"
  - "Converting between formats with different bit-depth support"
symptoms:
  - "The same unchanged file produces a different hash on consecutive runs"
  - "A 24-bit source truncated to 16-bit passes a hash-based losslessness check"
  - "Comparing ffprobe sample_fmt strings rejects legitimate MP3 conversions"
tags:
  - "ffmpeg"
  - "audio-verification"
  - "bit-depth"
  - "md5-muxer"
  - "destructive-operations"
  - "test-design"
---


## Problem

`retag apply --to-aiff --delete-source` converts a track to AIFF and then removes the original:
`src/soundcloud_retag/cli.py:409` calls `source.unlink()`. The only thing standing between that
call and a destroyed track is the verdict returned twelve lines earlier at
`src/soundcloud_retag/cli.py:387`:

```python
verdict = verify_lossless(source, output)
if not verdict.ok:
    output.unlink(missing_ok=True)
    _fail(source, f"not lossless — {verdict.reason}")
    return None
```

The library this runs against is 4.4GB of DJ rips with no backup. A false pass does not produce a
warning or a corrupt file the user can re-download — it deletes the only copy of a track and leaves
a plausible-looking AIFF in its place. The verification gate is therefore not a nicety; it is the
entire safety argument for the feature.

The obvious implementation is the recipe every StackOverflow answer, blog post and ffmpeg wiki page
recommends for "check two audio files are identical":

```bash
ffmpeg -i source.wav -f md5 -
ffmpeg -i out.aiff  -f md5 -
# same digest => same audio, right?
```

It reads as airtight. It decodes both files, hashes the decoded result, and compares. It is also
unsound in two independent ways, and each one on its own is enough to authorise deleting a track
that was not losslessly converted.

## Symptoms

- **The same file hashes differently on consecutive runs.** Four runs of `ffmpeg -i track.mp3 -f md5 -`
  over one unchanged 7MB file with embedded cover art produced three distinct digests
  (`02bee59f…`, `803a06bd…`, `f52f8b6c…`, `f52f8b6c…`). On the real library the first observation was
  four different hashes in four runs (`02582635…`, `c5c05f2a…`, `beb5aaa8…`, `5529b244…`).
- **This was the common case, not an edge case.** 14 of 15 sampled files in the library carried an
  embedded APIC image.
- **A 24-bit source truncated to 16-bit output hashes identically.** A `pcm_s24le` WAV and the
  `pcm_s16be` AIFF written from it both return `MD5=2ca5f7b2f389f4ca91af7ddedcf70943` while ffprobe
  reports `s32 / 24-bit` against `s16 / 16-bit`. The check passes; 8 bits per sample are gone; the
  source is then unlinked.
- **The first naive fix — comparing `sample_fmt` strings — false-fails every MP3**, which probes as
  `fltp` against an `s16` output. That is a legitimate conversion being rejected.

## Reproduce it in under a minute

Both failures, end to end, with nothing but ffmpeg. The sizes matter for failure 1: a short
clip with a small image interleaves stably and will **not** reproduce it — the 180-second
audio and 1400x1400 cover below are what make the ordering vary. A first attempt with a
one-second sine and a 320x320 image produced four identical hashes and looked like a refutation.

```bash
cd "$(mktemp -d)"

# --- Failure 1: non-determinism with embedded cover art ---
ffmpeg -v error -y -f lavfi -i testsrc=size=1400x1400:duration=1:rate=1 -frames:v 1 big.png
ffmpeg -v error -y -f lavfi -i sine=f=440:d=180 -ar 44100 -c:a libmp3lame -b:a 320k long.mp3
ffmpeg -v error -y -i long.mp3 -i big.png -map 0:a -map 1:v -c copy \
       -id3v2_version 3 -disposition:v attached_pic art.mp3

echo "BROKEN — hashes the whole mux:"
for i in 1 2 3 4; do ffmpeg -v error -i art.mp3 -f md5 - ; done
# MD5=02bee59f2796f9846d07993cc82b2ffc
# MD5=803a06bdf3c05a3fee3382e9fd430263
# MD5=f52f8b6ca8cb47c65425ee5503f82232
# MD5=f52f8b6ca8cb47c65425ee5503f82232   <- same file, three answers

echo "CORRECT — audio stream only, pinned codec:"
for i in 1 2 3 4; do ffmpeg -v error -i art.mp3 -map 0:a -c:a pcm_s16le -f md5 - ; done
# MD5=80dffd901301a744602c2974748295a1  (x4, stable)

# --- Failure 2: bit-depth truncation is invisible to the hash ---
ffmpeg -v error -y -f lavfi -i sine=f=440:d=1 -ar 48000 -c:a pcm_s24le s24.wav
ffmpeg -v error -y -i s24.wav -map_metadata -1 -c:a pcm_s16be -f aiff out.aiff

ffmpeg -v error -i s24.wav  -f md5 -    # MD5=2ca5f7b2f389f4ca91af7ddedcf70943
ffmpeg -v error -i out.aiff -f md5 -    # MD5=2ca5f7b2f389f4ca91af7ddedcf70943  <- IDENTICAL

# The pinned invocation agrees with it. It has to: it also hashes at s16le.
ffmpeg -v error -i s24.wav  -map 0:a -c:a pcm_s16le -f md5 -
ffmpeg -v error -i out.aiff -map 0:a -c:a pcm_s16le -f md5 -

# Only the stream properties see the loss:
ffprobe -v error -select_streams a:0 \
  -show_entries stream=sample_fmt,bits_per_sample,bits_per_raw_sample -of csv=p=0 s24.wav
# s32,24,24
ffprobe -v error -select_streams a:0 \
  -show_entries stream=sample_fmt,bits_per_sample,bits_per_raw_sample -of csv=p=0 out.aiff
# s16,16,N/A
```

Note what the last block means: **no hash-based check, however carefully written, can catch failure 2.**
The md5 muxer normalises its input to `pcm_s16le` before digesting, so 24-bit and 16-bit renderings of
the same audio are the same bytes by the time the hash sees them. The fix for failure 1 does not
touch failure 2 — they need separate mechanisms.

## What Didn't Work

**Hash-only verification (`ffmpeg -i X -f md5 -` on both sides).** The recipe everyone recommends.
It compares *muxed output*, not audio: with a second (image) stream present the interleave is not
stable, so the digest is not reproducible, and a file compared against itself can fail. Worse, its
one true statement — "these two decode to the same s16le PCM" — is much weaker than the statement it
is read as, which is "no audio information was lost."

**Comparing `sample_fmt` strings.** The intuitive way to add format checking on top of the hash, and
it rejects correct conversions: an MP3 probes as `fltp`, the AIFF output as `s16`. Strings differ,
conversion is fine. Roughly the whole library would have failed verification.

**Reading one bit-depth field.** `bits_per_sample` alone reads `0` for FLAC; `bits_per_raw_sample`
alone is absent for WAV and AIFF. Verified on this ffmpeg (8.1):

| source | `sample_fmt` | `bits_per_sample` | `bits_per_raw_sample` |
|---|---|---|---|
| `pcm_s24le` WAV | `s32` | 24 | 24 |
| FLAC (16-bit) | `s16` | 0 | 16 |
| AIFF `pcm_s16be` | `s16` | 16 | absent |
| MP3 | `fltp` | 0 | absent |
| `pcm_f32le` WAV | `flt` | 32 | absent |

Either field on its own produces false failures on half the formats in the library.

## Solution

Two independent checks, because one artifact cannot answer both questions.

**1. Pin the hash to audio only, at a canonical format** — `src/soundcloud_retag/convert.py:180-195`:

```python
result = _run(
    [
        FFMPEG, "-v", "error",
        "-i", str(path),
        "-map", "0:a",
        "-c:a", "pcm_s16le",
        "-f", "md5", "-",
    ]
)
```

`-map 0:a` drops the image stream, which is what makes the digest reproducible; `-c:a pcm_s16le`
states the normalisation explicitly rather than relying on the muxer's default, so both sides are
known to be compared at the same format.

**2. Compare stream properties separately**, since the hash structurally cannot see depth.
`probe_stream` (`src/soundcloud_retag/convert.py:132-162`) collects `sample_fmt`, `sample_rate`,
`channels` and a derived `bit_depth` into the `StreamInfo` record at
`src/soundcloud_retag/convert.py:26-34`. The derivation is at
`src/soundcloud_retag/convert.py:165-177`:

```python
def _bit_depth(stream: dict) -> int | None:
    """ffprobe reports depth in two fields; FLAC uses only bits_per_raw_sample, WAV only the other.

    Both read 0/absent for lossy codecs, which genuinely have no integer depth to preserve.
    """
    for key in ("bits_per_raw_sample", "bits_per_sample"):
        ...
```

`verify_lossless` (`src/soundcloud_retag/convert.py:198-239`) then runs both prongs in order: hash
first (`:200-209`), then sample rate (`:218`), channels (`:223`), and finally depth
(`src/soundcloud_retag/convert.py:229-236`):

```python
if source_info.bit_depth is not None:
    output_depth = output_info.bit_depth or 0
    if output_depth < source_info.bit_depth:
        return VerifyResult(False, f"bit depth reduced: ...")
```

Three deliberate choices in those eight lines: the rule is `>=`, not `==`, so widening is allowed;
it is skipped entirely when the source reports no integer depth (lossy codecs, which have none to
preserve); and it still fires for `pcm_f32le`, which reports `bits_per_sample=32` and so is correctly
rejected against a 16-bit output.

**3. The verdict is a value, not an exception** — `VerifyResult` at
`src/soundcloud_retag/convert.py:49-56`. A caller that may delete the user's data should not be able
to mistake a raised error, a timeout, or an unprobeable file for a pass. Every failure path in
`verify_lossless` returns `VerifyResult(False, reason)` with the reason spelled out, and `_run`
(`src/soundcloud_retag/convert.py:70-90`) converts even a subprocess timeout into a non-zero result
rather than letting an exception escape.

**4. The test that caught it keeps the false pass as an explicit precondition** —
`tests/test_convert.py:57-71`:

```python
def test_24bit_source_truncated_to_16bit_fails_verification(tmp_path: Path) -> None:
    """The PCM hashes MATCH here, so only the format comparison catches the lost 8 bits."""
    ...
    assert audio_md5(source) == audio_md5(output), "precondition: the naive hash check passes"

    result = verify_lossless(source, output)
    assert not result.ok
    assert "bit depth" in result.reason
```

Line 65 is the load-bearing one. It asserts that the two hashes *do* match — it pins the false pass
in place as a fact about the world. Anyone who later "simplifies" verification back to hash-only
fails on the verdict assertions below it, rather than quietly changing what the test means. A test
that only asserted `not result.ok` could be satisfied by an implementation that fails for an
unrelated reason.

`tests/test_convert.py:73-81` covers the other half, running `verify_lossless` four times over a
cover-art source and asserting all four agree.

## Why This Works

The naive recipe conflates three different questions that happen to share one answer format:

| Question | What answers it |
|---|---|
| Are these the same *file*? | a hash of the bytes |
| Do these decode to the same *waveform at 16-bit*? | `-map 0:a -c:a pcm_s16le -f md5 -` |
| Was any audio *information* lost? | stream properties: depth, rate, channels |

`ffmpeg -f md5 -` answers something close to the first, is read as answering the second, and is
trusted as answering the third. Pinning `-map 0:a -c:a pcm_s16le` makes it genuinely answer the
second — which is worth having, since it catches truncation, corruption, resampling and channel
mangling. The depth comparison answers the third, and nothing else can: the information the hash
would need has already been discarded by the muxer before the digest is computed.

The `>=`-with-a-`None`-escape shape of the depth rule is what makes it usable across a mixed library.
It rejects real loss (24 -> 16, float32 -> 16) and permits everything that is not loss (equal depth,
widening, and lossy sources that have no integer depth at all). Without the `None` escape it would
reject every MP3; without the `>=` it would reject legitimate widening; without it entirely, the gate
that authorises `source.unlink()` is blind to the single most likely way a conversion silently loses
data.

## Prevention

The specific lesson is "don't use `-f md5 -` bare." The general one is larger, and it is the one worth
carrying to the next project:

**A verification gate needs a test that proves it FAILS on the thing it exists to catch.** Not a test
that it passes on good input — that only proves the gate is not *always* false. This gate had passing
tests for WAV, FLAC and MP3 round trips before anyone wrote the truncation case. All of them were
green against an implementation that would have deleted a 24-bit master. The truncation test was
written first, watched fail against the hash-only implementation, and only then made to pass. The bug
was never observed in production; it was found by writing the adversarial test.

Concretely, before shipping any check whose verdict authorises a destructive action:

1. **Enumerate what the gate is supposed to catch**, then write one failing test per item before the
   implementation exists. If you cannot construct an input that the gate rejects, you do not have a
   gate.
2. **Pin the near-miss as a precondition assertion inside the test** (as
   `tests/test_convert.py:65` does). It documents *why* the extra mechanism exists and makes a future
   simplification fail loudly instead of silently.
3. **Ask what the tool actually compared, not what it reported.** "Exit 0" and "the digests matched"
   are statements about the tool's own contract, not about your invariant. Read the tool's docs for
   its normalisation step — the md5 muxer's conversion to `pcm_s16le` is documented, unsurprising,
   and completely invisible at the call site.
4. **Be suspicious of the popular one-liner precisely because it is popular.** This recipe is widely
   recommended and looks correct; it is correct for the question its authors were asking ("did my
   remux change the audio?"), which is not the question here ("is it safe to delete the original?").
   The failure mode of a copied recipe is that it silently answers the neighbouring question.
5. **Prefer a verdict value over an exception or a boolean** for anything gating data destruction
   (`VerifyResult` at `src/soundcloud_retag/convert.py:49-56`), so that "could not check" can never
   be confused at the call site with "checked and fine."

Related: `docs/solutions/logic-errors/case-insensitive-samefile-data-loss.md` — the other way this
same conversion path could destroy a source.

Related: `docs/solutions/integration-issues/rekordbox-wav-id3-tag-visibility.md` — why the conversion
to AIFF exists at all.
