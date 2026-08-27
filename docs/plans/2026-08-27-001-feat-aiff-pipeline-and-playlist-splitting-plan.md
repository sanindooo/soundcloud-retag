---
title: AIFF Pipeline and Playlist Splitting - Plan
date: 2026-08-27
type: feat
status: requirements-only
artifact_contract: ce-unified-plan/v1
artifact_readiness: requirements-only
product_contract_source: ce-brainstorm
execution: code
---

# AIFF Pipeline and Playlist Splitting - Plan

## Goal Capsule

- **Objective:** Make every tag `retag` writes visible in Rekordbox, and split a master Spotify playlist into vibe folders driven by a config file.
- **Product authority:** Stephen (sole user, DJ performing on XDJ-700 and XDJ-AZ).
- **Open blockers:** Q1 blocks implementation. The root-cause diagnosis is unconfirmed, and a competing explanation fits the same evidence. Q4 blocks any destructive run: the rollback this plan assumed exists does not.

---

## Product Contract

### Summary

Convert `retag` output to AIFF so Rekordbox can read the artist, album, genre and cover art it already writes correctly, and add a `playlists.toml`-driven split that copies the tagged master playlist into sibling vibe folders.

### Problem Frame

`retag` writes correct ID3v2.3 tags to WAV files, and Rekordbox displays roughly half of them as blank or stale. The tags themselves are correct — verified present on 63 of 66 files.

**Two explanations fit the evidence equally well, and the plan cannot proceed until one is eliminated.**

*Hypothesis A — Rekordbox reads the wrong metadata store.* A WAV is a RIFF container with two independent stores. Rekordbox is understood to read the RIFF `LIST/INFO` chunk; `retag` writes only the `id3 ` chunk:

```
1999.wav
  fmt   16
  LIST  26          <- RIFF INFO. Contains only "Lavf60.16.100"
  data  28090368
  id3   99424       <- everything retag writes, 28MB in
```

*Hypothesis B — stale Rekordbox collection entries.* Rekordbox indexes by absolute path. Every `OP001/` file was renamed twice (most recently in commit `ea9c8eb`), which orphans the original collection entries. An orphaned entry displays whatever was cached at first import: the DRmare-era SoundCloud uploader for files that had one, and blank for files that did not.

Measured across the 66 files:

| RIFF `LIST/INFO` state | Files | Hypothesis A predicts | Hypothesis B predicts |
|---|---|---|---|
| Has `IART` | 36 | Stale uploader shown | Stale uploader shown |
| No `IART` | 30 (45%) | Blank | Blank |

Both hypotheses predict the observed split exactly, with no residual. The 45% figure matching the reported "about 50%" therefore confirms neither. Excluding the 3 files that carry no `id3 ` chunk at all, the bare-INFO share is 27/63 (43%).

Cover art is the one axis where the hypotheses diverge in consequence. The RIFF `INFO` chunk has no image field, and embedded `APIC` inside a WAV `id3 ` chunk is unreliably supported across DJ software — so AIFF is the safer container regardless of which hypothesis holds. Two secondary factors are in play and are isolated by the Q1 tests: mutagen writes the chunk id lowercase as `id3 ` where much of the ecosystem expects `ID3 `, and the chunk sits after the 28MB `data` chunk.

Separately, the master playlist is worked as several overlapping vibe subsets. Building those folders by hand does not scale, and around 40-50 playlist tracks are not yet ripped.

### Key Decisions

- **AIFF is the output container.** (session-settled: user-directed — chosen over FLAC and over repaired WAV.) The XDJ-700 rejects FLAC and ALAC, and Mac Music cannot play FLAC. AIFF is the only candidate satisfying every playback target. This decision survives Q1 resolving either way, because cover art argues for it independently — but if Hypothesis B is correct, AIFF is no longer the fix for the blank *text* tags, and a Rekordbox re-import is.

- **DRmare stays set to WAV; `retag` owns the conversion.** (session-settled: user-approved.) WAV, FLAC and AIFF decode to an identical PCM hash `4b6fc5a9e3ca5dcf710072513f8f9148`, verified including a WAV to FLAC to AIFF round trip. Container choice carries no quality consequence.

- **Source audio quality is capped upstream and is not addressed here.** The `ICMT` fields carry `soundcloud.com` URLs, so the audio is a decoded lossy stream at 16-bit/48kHz. Lossless containers prevent a second generation of loss; they do not recover the first.

- **Vibe folders hold copies, as siblings of the master.** (session-settled: user-directed — chosen over moving files, hard links, and m3u8 playlists.) Tracks legitimately belong to several vibes; 519 filenames already appear in more than one folder. Hard links would split Rekordbox cue points across folders.

- **The master folder stays complete.** (session-settled: user-directed.) `OP001/` remains the full tagged set and the home for tracks assigned to no vibe.

### Requirements

**Pre-flight safety**

- R1. `retag apply` refuses to remove any source file unless a verified copy of the target folder exists at a named backup path.
- R2. The backup is retained until a full converted run has been confirmed in Rekordbox, not until Q1 resolves.
- R3. `retag apply` and `retag split` estimate total bytes to be written and abort before any file operation if free space is below that estimate plus a margin. The data volume currently holds 14Gi free at 97% capacity, and `OP001/` is 2.3G.

**Format conversion**

- R4. `retag apply` converts each matched source file to AIFF before tagging, and writes ID3v2.3 to the AIFF.
- R5. AIFF tagging goes through mutagen's `AIFF` container class, mirroring the existing `WAVE` branch in `tagger._open_id3`. Bare `ID3(path)` corrupts AIFF by prepending a header over the `FORM` chunk.
- R6. Conversion is verified lossless before the source is removed. Verification compares an audio-only PCM hash pinned to a canonical sample format, and separately compares sample format, sample rate and channel count.
- R7. A container readability check runs on the tagged AIFF before the source file is removed.
- R8. A failed conversion, a failed verification, or a failed tag write leaves the source untouched and is reported.
- R9. The tool accepts WAV, FLAC and MP3 as input. MP3 input is converted only when the user opts in, because AIFF output is roughly 4.8x the source size. The decode itself is bit-exact and adds no further generation loss.
- R10. Filenames stay song-title-only, with the extension changed to `.aiff`.
- R11. `retag apply` is safely re-runnable. A matched source with an existing verified AIFF of the same name is re-tagged rather than re-converted; an AIFF with absent or incomplete tags is re-tagged in place.
- R12. `retag apply` writes a source-path-to-output-path mapping for every converted file, so the superseded Rekordbox collection entries can be identified.

**Playlist splitting**

- R13. A `playlists.toml` at the repo root maps one master Spotify playlist and N vibe playlists to destination folder names.
- R14. The repo ships a commented `playlists.toml` template, and the tool validates that every URL resolves against Spotify before any file operation runs.
- R15. Vibe playlists must be subsets of the master playlist. A vibe track absent from the master is reported as a configuration error and nothing is copied for it.
- R16. Vibe folders are created as siblings of the master folder and receive copies of the already-tagged AIFF files.
- R17. `retag split` refuses to write into a pre-existing non-empty destination folder and reports the collision, unless that folder carries a marker from a previous split run. The library already contains 58 sibling folders with vibe-shaped names such as `140 DNB` and `Amapiano Sweet`.
- R18. A track appearing in several vibe playlists is copied into each corresponding folder.
- R19. Tracks in the master playlist that match no vibe playlist remain in the master folder only.
- R20. A playlist track is reported as unripped only after no match is found anywhere under `Documents/DRmare Music Converter/`. Tracks matched outside the master folder are listed separately as already-owned-elsewhere.
- R21. The unripped-track report is written to a file alongside the master folder, carrying each track's Spotify URL as well as artist and title.

**Invocation**

- R22. The `retag` wrapper's subcommand allowlist gains `split`.
- R23. `--dry` becomes a per-subcommand preview flag passed through to the chosen command, rather than a rewrite to `plan`. It currently rewrites any `--dry` invocation to `plan`, which makes `retag split --dry` unreachable.
- R24. `--dry` lists every folder and copy the run would make without touching disk.

### Key Flows

- F1. Retag and convert a folder
  - **Trigger:** `retag apply <playlist-url> <folder>`
  - **Steps:** Check free space and backup; resolve playlist from Spotify; match local files; convert each match to AIFF; verify PCM hash and stream format; write ID3v2.3 via the AIFF container class; verify readability; rename to song title; remove the verified source; record the path mapping.
  - **Outcome:** Folder holds tagged AIFF files plus a path-mapping file. Unmatched local files are untouched and reported.
  - **Covered by:** R1-R12

- F2. Split a master playlist into vibes
  - **Trigger:** `retag split` reading `playlists.toml`
  - **Steps:** Validate every playlist URL and the subset constraint; check free space and destination collisions; for each vibe playlist, copy the matching tagged files from the master folder into its sibling folder; report unripped tracks.
  - **Outcome:** Master folder complete, one sibling folder per vibe, a written list of tracks still to rip.
  - **Covered by:** R3, R13-R24

- F3. Restore the Rekordbox collection after conversion
  - **Trigger:** A completed F1 run.
  - **Steps:** Using the R12 path mapping, remove the superseded `.wav` entries from the Rekordbox collection and re-add the folder.
  - **Outcome:** Cue points, hot cues, analysis and playlist membership are re-established against the new paths.
  - **Covered by:** R12

### Scope Boundaries

**In scope:** The 66 files in `OP001/`, the vibe playlists supplied through `playlists.toml`, and the roughly 40-50 tracks not yet ripped.

**Out of scope:** The 3,081 MP3s elsewhere in `Documents/DRmare Music Converter/`, which are not converted or retagged. Genre reclassification. The 3 untagged `OP001/` files, which remain manual. BPM and key detection.

### Acceptance Examples

- AE1. Cover art appears
  - **Given** `1999.wav`, which currently displays a blank artist in Rekordbox
  - **When** `retag apply` runs and the folder is re-imported
  - **Then** `1999.aiff` shows artist "ALRT, Sam Silver, Leap96", album "Leap 96", genre "Bass House", and the cover image.
  - **Covers:** R4, R5, R10

- AE2. Conversion is verified lossless
  - **Given** any source file
  - **When** verification runs
  - **Then** `ffmpeg -v error -i <file> -map 0:a -c:a pcm_s16le -f md5 -` returns the identical hash for source and output, sample format, rate and channel count match, and only then is the source removed.
  - **Covers:** R6, R8

- AE3. A bit-depth change fails verification
  - **Given** a 24-bit FLAC input converted to a 16-bit AIFF
  - **Then** verification fails on the stream-format comparison and the source is retained, even though the default md5 muxer would have reported matching hashes.
  - **Covers:** R6, R8

- AE4. Cue points survive
  - **Given** 66 tracks already in the Rekordbox collection as `.wav`
  - **When** conversion completes and F3 runs
  - **Then** every track resolves to its `.aiff` path with hot cues and analysis intact.
  - **Covers:** R12

- AE5. A track in two vibes lands in both
  - **Given** a track in the master playlist and two vibe playlists
  - **Then** the tagged AIFF exists in the master folder and in both vibe folders.
  - **Covers:** R16, R18

- AE6. An existing folder is not clobbered
  - **Given** a vibe named `140 DNB`, matching an existing folder of 19 MP3s
  - **Then** the run aborts and reports the collision without writing.
  - **Covers:** R17

- AE7. Missing rips are surfaced accurately
  - **Given** a master playlist with tracks that have no local file, and others present only as MP3s elsewhere in the library
  - **Then** the report lists the former as unripped with their Spotify URLs, and the latter separately as already-owned-elsewhere.
  - **Covers:** R20, R21

- AE8. `retag split --dry` runs
  - **Given** a populated `playlists.toml`
  - **Then** the command reaches the split code path and prints every folder and copy it would make, touching no files.
  - **Covers:** R22, R23, R24

### Outstanding Questions

- Q1. **Blocking.** Which hypothesis explains the blank tags. Five files sit in `Documents/DRmare Music Converter/_rekordbox-test/`. Import each **fresh** and read the result:
  - `TEST-D-wav-untouched.wav` — byte-identical to a live blank-displaying file. **If artist displays, Hypothesis B is confirmed and A is falsified:** the ID3 chunk is read, and the blanks were stale collection entries all along.
  - `TEST-E-wav-uppercase-ID3.wav` — differs from D by exactly 2 bytes, the chunk-id case. If D fails and E succeeds, chunk casing is the cause and WAV text tags are fixable in place.
  - `TEST-A-aiff.aiff` — the proposed output format.
  - `TEST-B-wav-riffinfo.wav` — its RIFF INFO and ID3 chunks carry identical values, so its **text result is uninformative**. Only its artwork result discriminates.
  - `TEST-C-flac.flac` — expected to work in Rekordbox but not load on the XDJ-700.
- Q2. Re-run pruning. When a track is dropped from a vibe playlist and `retag split` runs again, the proposed default is to leave the file and report it as orphaned rather than delete it. Confirm before implementing deletion.
- Q3. Whether the 3,081 MP3s carry correct metadata or merely readable metadata. If the latter, retagging them is a follow-up rather than settled out of scope.
- Q4. **Blocking any destructive run.** No `OP001.backup` exists on disk — the earlier claim that a 2.9GB rollback was retained is false. A backup must be taken before the first convert-and-delete run, and 2.3G must be found for it against 14Gi free.
- Q5. Whether `playlists.toml` should hold a list of master entries rather than a single master, so OP002 does not force a schema change.
- Q6. Whether `retag split` should run independently of conversion, so vibe folders are not blocked on Q1 resolving.
