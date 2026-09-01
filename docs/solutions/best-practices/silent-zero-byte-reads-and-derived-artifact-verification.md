---
module: soundcloud_retag
date: 2026-08-31
problem_type: best_practice
component: tooling
severity: high
applies_when:
  - "Reading files from any lazily-materialised filesystem (iCloud Drive, OneDrive, Dropbox smart sync, Google Drive File Stream, NFS/SMB)"
  - "Copying or exporting a library to a derived artifact (USB stick, backup drive, DJ export, upload)"
  - "A downstream tool reports a format error for a file the local pipeline believes it produced correctly"
  - "Validating media that decodes cleanly but may be incomplete"
symptoms:
  - "open(path).read() returns b'' with no exception on a file whose st_size is tens of megabytes"
  - "dd reports 0 bytes transferred and exits 0"
  - "Rekordbox reports unsupported file format for a file that ffmpeg decodes without error"
  - "Files on an exported USB stick return Invalid argument (EINVAL) from stat and cat"
  - "A track decodes cleanly end to end but is minutes shorter than the release it came from"
root_cause: missing_validation
resolution_type: workflow_improvement
related_components:
  - documentation
tags:
  - "silent-failure"
  - "icloud"
  - "dataless"
  - "zero-byte-read"
  - "derived-artifacts"
  - "verification"
  - "truncation"
---

# A read that returns zero bytes without raising is invisible to error handling

## Context

A DJ reported five broken tracks in Rekordbox. Three failed with **"unsupported file format"**
(At Night, Little Things x Gypsy Woman, Afraid To Feel) and two played "cut short"
(If I Can't Get Down, Feelin' Love). The natural reading of that split — and the one the user
arrived at — was two bugs in our own tooling: the AIFF conversion had produced malformed
containers, and the downloader had produced short files.

The conversion was innocent, and proving it took the entire front half of the session. Every
readable AIFF in the master folder — 78 of its 99, the rest already evicted — had its RIFF/AIFF
chunk structure walked: COMM/SSND/ID3 layout intact, `FORM` size equal to file size,
`COMM.numSampleFrames * 4` equal to the SSND payload byte for byte in every one. Every ID3
chunk was parsed: the failing files were structurally identical to the working ones — chunk id
`'ID3 '`, v2.3.0, flags `0x00`, frames TIT2/TPE1/TALB/TCON/TYER/TPE2/APIC, `image/jpeg` APIC
type 3, correct odd-size pad byte. A full ffmpeg decode of every readable file returned zero
errors — and later, after the recovery described below, 172 of the 177 files across all six
folders decoded clean, the remaining five still unreadable. There was no defect in the tagger
and none in the converter.

The actual cause was a failure mode worse than the one already documented in
`docs/solutions/integration-issues/icloud-eviction-etimedout.md`. That doc's central claim is
that iCloud eviction announces itself as `TimeoutError: [Errno 60] Operation timed out`, and
its *resilience* strategy — catch `OSError`, translate the errno, degrade per item — depends on
an exception existing to catch. Its `SF_DATALESS` detection does not, and remains correct for
both modes. On the same machine, same library, this session observed eviction
producing **no error at all**:

```
$ ls -lO "OP001 HOUSE/Work Dub.aiff"
compressed,dataless   33768134          # metadata insists there are 33MB here

$ python3 -c "print(repr(open(f,'rb').read(32)))"
b''                                     # zero bytes, no exception

$ dd if="$f" of=/dev/null bs=1m
0+0 records in / 0+0 records out / 0 bytes transferred   # exit code 0
```

No exception, no non-zero exit, no stderr. `brctl download` also failed to materialise the
files. 35 of 177 files were in this state. Every error-handling strategy in the existing doc is
useless here — there is nothing to catch, and a `try/except OSError` around the read is
decoration.

That silence then propagated. The user had already exported the library to a FAT32 USB stick
(msdos via macOS fskit) for CDJ/XDJ use. Scanning all 177 AIFFs on the stick found **35
broken, resolving to 34 distinct tracks — precisely the set that was evicted on the Mac, with no
broken file on the stick outside it**. (The two counts of 35 are not the same 35 files: the
stick's set includes re-export duplicates, the Mac's counts the same track evicted in two
folders. The correspondence is track for track, and it is total.) On the stick they are not
even zero-byte files: the FAT32 directory entry is malformed. `stat` and `cat` both return
`Invalid argument` (EINVAL), `find` lists the name but `ls -la` does not show the entry at all.
The only surviving trace is the 4096-byte `._<name>.aiff` AppleDouble sidecar macOS writes
*before* it copies the data fork — the fingerprint of a copy that started, read zero bytes, and
died. Rekordbox reported no error at export time. The corruption outlived the eviction, crossed
a filesystem boundary, and became durable.

Three things then obscured the diagnosis, and all three are worth naming:

**The downstream error message described the wrong layer.** Rekordbox says "unsupported file
format" — a *format* verdict on what is an *I/O* condition. That single string is why the user
blamed the AIFF pipeline, and why the first hours went into chunk parsing rather than into
`ls -lO`.

**A second export created duplicates that masked which file was actually loaded.** 13 of the 35
broken files were `-1` duplicates sitting beside a good original:

```
OK      25,274,764  131.0s   Little Things x Gypsy Woman - L BEATS MASHU.aiff
BROKEN           0           Little Things x Gypsy Woman - L BEATS MAS-1.aiff
```

The first export largely predated eviction and the second did not — though not cleanly:
Everyday People failed in both, so eviction had already begun by the first. Two of the three
tracks reported as "unsupported" were in fact perfectly playable — the user had loaded the
broken duplicate.

**A second, unrelated failure was wearing the same costume.** Some files were genuinely
truncated by the DRmare downloader, and those files decode *perfectly cleanly*. No container
check, no chunk walk, no ffmpeg decode finds them, because nothing about them is malformed —
they are complete, valid, short files. They were detectable only by comparing against an
authoritative external duration source (the Spotify API):

```
Feelin' Love          86.3s local vs 425.5s actual   (missing 5:39)
At Night             172.8s local vs 401.6s actual   (missing 3:48)   <- filed as "unsupported"
If I Can't Get Down   89.6s local vs 227.3s actual   (missing 2:17)
Blackwater           489.8s local vs 518.9s actual   (borderline)
```

At Night had been mis-assigned by the user to the "unsupported" bucket; it was truncated, not
evicted. So the two symptom groups the user reported did not correspond to the two real failure
modes at all — the mapping was scrambled across both.

One more thing belongs in the record because it is the kind of mistake this doc exists to
prevent. Mid-diagnosis I advised: *"don't re-export, the USB may be your only good copy of the
four unrecoverable tracks."* That advice was about an artifact I had not inspected. Scanning the
stick disproved it immediately — those four were broken there too, and Everyday People had
failed in *both* exports. The advice was confident, load-bearing, and derived from an assumption
about a physical object sitting three feet away that nobody had looked at.

## Guidance

**Treat a zero-byte read as a failure, never as data.** Any read that returns fewer bytes than
`st_size` promised is an I/O failure that chose not to raise. The check is cheap and it is the
only thing standing between a silent short read and a corrupt derived artifact:

```python
def read_verified(path: Path) -> bytes:
    with path.open("rb") as fh:
        data = fh.read()
        # fstat on the same descriptor: a separate path.stat() can race a
        # re-eviction between the two calls and report a spurious short read.
        expected = os.fstat(fh.fileno()).st_size
    if len(data) != expected:
        raise OSError(
            f"short read: got {len(data)} of {expected} bytes from {path} "
            f"— file may be cloud-evicted or on a stalled mount"
        )
    return data
```

Note what this does *not* rely on: it does not need the platform to raise, does not need an
errno, and does not need to know that iCloud exists. It compares what the filesystem promised
against what it delivered, which is the invariant that actually matters.

**Check for the stub before reading, and check the bytes after.** On macOS the pre-check is the
`SF_DATALESS` flag (`0x40000000`) in `st_flags` — already implemented at
`src/soundcloud_retag/splitter.py:63-75` and warned about at
`src/soundcloud_retag/cli.py:590-597`. But a pre-check is a point-in-time sample of a moving
quantity: a file can be evicted between the check and its turn in the loop, which is exactly why
the existing doc's warning is explicitly not trusted as a gate. The post-read length assertion is
the one that cannot be raced.

**Verify derived artifacts at the destination, by reading them back.** The export to USB
succeeded from the writer's point of view — Rekordbox raised nothing, and the file names all
exist. Success at the source says nothing about the artifact. After any bulk copy, export, or
upload, enumerate the destination and confirm each item is readable and the expected size. A
name in a directory listing is not a file.

**Do not conflate container validity with content completeness.** Structural checks (chunk
walks, `FORM` size arithmetic, a full decode) answer "is this file well-formed?" They cannot
answer "is this the whole recording?" — a truncated download is well-formed by construction.
Answering the second question requires ground truth from outside the file. Here the Spotify
playlist that is already this tool's source of truth also carries `duration_ms`, so the check
costs one field comparison per track.

**Distinguish the sub-modes of truncation, because they need different detection.** Ending
amplitude separated them: Feelin' Love ends at 0.0 dB full scale in the middle of the music — a
hard cut, detectable from the audio alone. If I Can't Get Down ends with a clean fade at 88.9s —
the downloader wrote a file that *looks* finished. The second is undetectable by any local
heuristic and requires the external reference. Build the external check; do not settle for the
amplitude heuristic, because it silently misses the polite failures.

**Never give advice about an artifact you have not inspected.** "The USB may be your only good
copy" was an assumption presented as a finding. When the artifact is reachable, read it before
speaking about it; when it is not, say the sentence with the uncertainty attached.

## Why This Matters

The reason silent zero-byte reads are more dangerous than `ETIMEDOUT` is not that they are
harder to fix — they have the same environmental remedy — but that they defeat the entire error
handling layer by construction. An exception is a *contract*: it says the operation did not
happen, it names a place to catch, and it propagates until someone deals with it. A read that
returns `b''` and exits 0 makes an assertion instead: *this file contains nothing*. Every layer
above it believes that assertion, because believing the filesystem is what layers above the
filesystem do. The `dd` exit code was 0. The copy "succeeded". Rekordbox "exported".

That is why this failure travels. An exception dies at the first `except`; a false success
propagates as far as the data does, and it converts along the way. Here it converted from
"absent bytes on APFS under iCloud" into "malformed FAT32 directory entry on a USB stick" — a
completely different filesystem, a completely different symptom (`EINVAL` rather than
`compressed,dataless`), and a different physical device that will still be broken after the Mac
is fixed. The 1:1 correlation between the 35 evicted files and the 35 broken files on the stick
is the whole argument in one number: nothing on the USB stick is a separate problem, and no
amount of investigation *on the USB stick* would ever have found the cause.
Blast radius, concretely. 35 of 177 files were affected. 30 were recoverable only because the
split design happens to place copies of the same track in multiple vibe folders — accidental
redundancy, not a designed backup — and one the tool can now remove, since
`retag split --playlists` keeps a single copy per song by design; see
`docs/solutions/design-patterns/reference-over-copy-for-path-keyed-libraries.md`. The remaining 5 files, 4 distinct tracks, are unrecoverable
from either the Mac or the USB stick (Everyday People — evicted in two folders and broken in
both exports — plus Find a Way, Hush Harbors - MPH Remix, and Remember). Three further tracks
need re-downloading because of the unrelated truncation, with a fourth borderline. And the
failure surfaces in a context where it costs the most: a DJ software collection indexes by
absolute path and loads audio on demand, so the moment of discovery is a track failing to load
in front of an audience.

The cost of the missing check is asymmetric to an almost comic degree. The check is one integer
comparison per file. Its absence cost most of a day of chunk-level forensics on a converter that
had never been wrong, a physically corrupt USB export, four permanently lost tracks, and a piece
of confident advice that was false.

Finally, the two-failure-modes-one-symptom pattern is not incidental. Users report *symptoms*,
and symptoms are lossy: "unsupported file format" covered both an evicted file and a truncated
one, and the user's own bucketing put At Night in the wrong pile. Diagnose from artifacts, not
from the reported grouping, and expect the grouping to be wrong.

## When to Apply

The iCloud instance is one member of a class: **any filesystem where a path's existence and its
metadata are cheap, and its bytes are fetched lazily from somewhere else.** Every such system can
fail to deliver bytes while keeping the metadata intact, and the ones that fail *quietly* are the
dangerous ones.

Apply the verified-read rule when reading from:

- **iCloud Drive** — `~/Documents` and `~/Desktop` are synced by default on macOS with "Desktop &
  Documents Folders" enabled. The stub carries `compressed,dataless` in `ls -lO`.
- **OneDrive Files On-Demand** — same model, `FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS` reparse points.
- **Dropbox Smart Sync** and **Google Drive File Stream** — online-only placeholders that
  materialise on open, and can fail to.
- **Network mounts** — NFS, SMB, sshfs. A stalled mount produces short reads and `EIO`/`ESTALE`
  variously, and soft-mounted NFS can return a short read rather than an error.
- **Object-storage FUSE layers** — s3fs, gcsfuse, rclone mount. Metadata comes from a listing
  API; bytes come from a separate request that can fail independently.
- **Anything behind a HSM / tiered-storage tier** or a lazily-hydrated container volume.

Apply the verify-the-derived-artifact rule whenever an operation produces something durable that
outlives the process: a USB export, a backup, an upload, a build artifact, a database dump, a
generated dataset. The rule scales with how far the artifact travels and how long it survives —
a temp file that dies with the process barely warrants it; a USB stick a DJ takes to a venue
warrants it absolutely.

Apply the external-ground-truth rule whenever "well-formed" and "complete" are different
questions and only the first is locally checkable. Truncated media is the case here; the same
shape appears in a paginated API fetch that stops early and returns valid JSON, a partial
database export that restores without error, and a scrape that returns a valid but empty page.

**Note also that the related doc's central claim is now incomplete.**
`docs/solutions/integration-issues/icloud-eviction-etimedout.md` states that eviction surfaces as
`TimeoutError: [Errno 60]`; that is one of at least two modes, and its `except OSError` /
errno-translation approach does not cover the silent one. Read the two together: that doc covers
detection via `SF_DATALESS` and per-item degradation, which remain correct; this one covers the
case where no exception ever arrives.

## Examples

**Detect the evicted stubs on macOS.** Both of these were used this session; the first is already
in `CLAUDE.md`:

```bash
# count dataless stubs in a folder
python3 -c "
import os, glob, sys
SF_DATALESS = 0x40000000
files = glob.glob(sys.argv[1] + '/*')
print(sum(1 for f in files if os.stat(f).st_flags & SF_DATALESS), 'of', len(files), 'evicted')
" "<folder>"

# or straight from the shell
ls -lO "<folder>" | grep dataless
```

**Confirm a stub reads as zero bytes rather than raising** — the observation that makes this doc
necessary. On a healthy file the second number equals the first:

```bash
python3 -c "
import os, sys
p = sys.argv[1]
print('st_size :', os.stat(p).st_size)
print('read    :', len(open(p, 'rb').read()))
" "<file>"
```

**Before: a copy that cannot detect this failure.** Wrapping the copy in `except OSError` is what
the existing doc recommends, and against the silent mode it catches nothing — a 0-byte destination
is written and reported as a success:

```python
for src, dst in pairs:
    try:
        shutil.copy2(src, dst)
    except OSError as exc:
        dst.unlink(missing_ok=True)
        failures.append(CopyFailure(src, _explain(exc)))
```

**After: verify the destination against the source.** Cheap, no platform knowledge required, and
it catches the silent mode, the `ETIMEDOUT` mode, a truncated write, and a full destination
volume with the same three lines:

```python
for src, dst in pairs:
    try:
        # inside the try: a stat that raises must fail this item, not the batch
        expected = src.stat().st_size
        shutil.copy2(src, dst)
        actual = dst.stat().st_size
        if actual != expected:
            dst.unlink(missing_ok=True)
            raise OSError(f"copied {actual} of {expected} bytes — source may be cloud-evicted")
    except OSError as exc:
        failures.append(CopyFailure(src, _explain(exc)))
```

**Audit a finished export on a FAT32 stick.** On the broken entries `stat` and `cat` return
`Invalid argument`, and `find` lists a name that `ls -la` will not show:

```bash
# every AIFF the directory tree claims exists, tested for actual readability
find /Volumes/<STICK> -name '*.aiff' -not -name '._*' -print0 \
  | while IFS= read -r -d '' f; do
      if ! stat -f '%z' "$f" >/dev/null 2>&1; then
        echo "UNREADABLE (EINVAL): $f"
      fi
    done

# the AppleDouble fingerprint of a copy that began and never wrote a data fork:
# a 4096-byte ._<name>.aiff whose sibling <name>.aiff is unreadable
find /Volumes/<STICK> -name '._*.aiff' -size -8k
```

**Detect truncation against external ground truth.** The Spotify track object this tool already
fetches carries `duration_ms`; ffprobe gives the local duration. A delta of more than a couple of
seconds is a truncated or wrong file, and this is the only check that would have caught
If I Can't Get Down — the one that ends in a clean fade at 88.9s and looks finished by every
local measure:

```bash
local=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$file")
# from the playlist track object: duration_ms / 1000
spotify_seconds="<expected duration in seconds>"
python3 -c "
import sys
local, spotify = float(sys.argv[1]), float(sys.argv[2])
delta = spotify - local
if delta > 2.0:
    # int(), not :.0f — formatting rounds, so a 339.2s delta prints as 6:39, not 5:39
    print(f'TRUNCATED: {local:.1f}s local vs {spotify:.1f}s actual '
          f'(missing {int(delta // 60)}:{int(delta % 60):02d})')
" "$local" "$spotify_seconds"
```

Run against the library, that check produced the four findings above and correctly reclassified
At Night out of the "unsupported format" bucket that the container-level analysis had already
cleared it from without explaining it.
