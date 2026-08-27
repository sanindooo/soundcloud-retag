---
title: AIFF Pipeline and Playlist Splitting - Plan
date: 2026-08-27
planned: 2026-08-27
type: feat
status: implementation-ready
artifact_contract: ce-unified-plan/v1
artifact_readiness: implementation-ready
product_contract_source: ce-brainstorm
execution: code
---

# AIFF Pipeline and Playlist Splitting - Plan

## Goal Capsule

- **Objective:** Make every tag `retag` writes visible in Rekordbox, and split a master Spotify playlist into vibe folders driven by a config file.
- **Product authority:** Stephen (sole user, DJ performing on XDJ-700 and XDJ-AZ).
- **Open blockers:** Q4 blocks any destructive run: no backup of `OP001/` exists. Q1 is resolved — see Problem Frame.

---

## Product Contract

### Summary

Convert `retag` output to AIFF so Rekordbox can read the artist, album, genre and cover art it already writes correctly, and add a `playlists.toml`-driven split that copies the tagged master playlist into sibling vibe folders.

### Problem Frame

`retag` writes correct ID3v2.3 tags to WAV files, and Rekordbox displays none of them. **Confirmed by controlled test on 2026-08-27**, not inferred.

Rekordbox reads a WAV's RIFF `LIST/INFO` chunk and ignores the `id3 ` chunk entirely. `retag` writes only the `id3 ` chunk:

```
1999.wav
  fmt   16
  LIST  26          <- RIFF INFO. Rekordbox reads THIS. Held only "Lavf60.16.100"
  data  28090368
  id3   99424       <- everything retag writes, 28MB in. Ignored.
```

Five single-variable test files were imported fresh into Rekordbox, each carrying identical metadata:

| Test file | Difference | Rekordbox result |
|---|---|---|
| `TEST-D-wav-untouched.wav` | byte-identical to a live file | nothing |
| `TEST-E-wav-uppercase-ID3.wav` | 2 bytes: `id3 ` to `ID3 ` | nothing |
| `TEST-B-wav-riffinfo.wav` | RIFF INFO populated | artist, album, genre — **no artwork** |
| `TEST-A-aiff.aiff` | AIFF container | everything, including artwork |
| `TEST-C-flac.flac` | FLAC container | everything, but Rekordbox warns it will not play on some CDJ/XDJ models |

Three conclusions follow, each eliminating a cheaper alternative:

1. **Stale collection entries are not the cause.** `1999.wav` was imported fresh after its prior entry was deleted, and still displayed nothing despite carrying a correct ID3v2.3 artist, album and embedded cover.
2. **Chunk-id casing is not the cause.** D and E differ by exactly two bytes and behaved identically, so no in-place two-byte fix exists.
3. **Cover art cannot be carried in WAV.** B proves RIFF INFO supplies artist, album and genre, and that it has no image field. Text tags are fixable in WAV; artwork is not.

Converting to AIFF is therefore the only remedy that delivers artwork, and Rekordbox's own device warning on the FLAC import independently confirms the XDJ-700 constraint that ruled FLAC out.

Separately, the master playlist is worked as several overlapping vibe subsets. Building those folders by hand does not scale, and around 40-50 playlist tracks are not yet ripped.

### Key Decisions

- **AIFF is the output container.** (session-settled: user-directed — chosen over FLAC and over repaired WAV.) The XDJ-700 rejects FLAC and ALAC, and Mac Music cannot play FLAC. AIFF is the only candidate satisfying every playback target. Confirmed by the Q1 test: AIFF displays artist, album, genre and artwork in Rekordbox where WAV displays nothing.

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

- Q1. **RESOLVED 2026-08-27.** Rekordbox reads RIFF `LIST/INFO` on WAV and ignores the `id3 ` chunk regardless of casing. AIFF and FLAC both display fully; FLAC is excluded by the XDJ-700. Evidence is in the Problem Frame table; the five test files remain in `Documents/DRmare Music Converter/_rekordbox-test/`.
- Q2. **Resolved as assumption (planning).** Re-run pruning leaves orphaned files in place and reports them. Deletion is not implemented. Chosen because the user was unavailable and leaving files is the reversible option.
- Q3. Whether the 3,081 MP3s carry correct metadata or merely readable metadata. If the latter, retagging them is a follow-up rather than settled out of scope.
- Q4. **Blocking any destructive run.** No `OP001.backup` exists on disk — the earlier claim that a 2.9GB rollback was retained is false. A backup must be taken before the first convert-and-delete run, and 2.3G must be found for it against 14Gi free.
- Q5. **Resolved as assumption (planning).** `playlists.toml` holds one master. A second set would need a schema change; deferred as YAGNI until OP002 exists.
- Q6. **Resolved (planning).** `retag split` is decoupled from conversion and copies whatever tagged audio is in the master folder, WAV or AIFF. This lets splitting run before the library is converted.

---

## Planning Contract

**Product Contract preservation:** unchanged. Planning added no requirements and altered no R-IDs. Q2, Q5 and Q6 moved from open to resolved-as-assumption; Q1 was resolved by test before planning began.

### Key Technical Decisions

- **KTD1. Conversion lives in a new `convert.py`, not in `tagger.py`.** Tagging and transcoding are separate concerns with separate failure modes, and conversion needs `ffmpeg` subprocess handling that tagging does not. `tagger.py` stays the module that writes frames.

- **KTD2. AIFF tagging routes through `mutagen.aiff.AIFF`, mirroring the existing `WAVE` branch.** (session-settled: user-directed — chosen over repaired WAV: cover art cannot exist in a RIFF container.) `tagger._open_id3` currently sends any non-`.wav` suffix to bare `ID3(path)`; on an AIFF that raises `ID3NoHeaderError` and the fallback `tags.save(path)` writes an ID3v2 header at byte 0, overwriting `FORM` and producing an unplayable file. Reproduced during review.

- **KTD3. Verification compares an audio-only PCM hash plus the stream format triple.** `ffmpeg -f md5 -` alone is unsound twice over: with embedded cover art it hashes a multi-stream mux whose interleave is unstable (four runs, four hashes), and the md5 muxer normalises to `pcm_s16le`, so a 24-bit source silently truncated to 16-bit returns a matching hash. Pinning to `-map 0:a -c:a pcm_s16le` fixes the first; comparing `sample_fmt`, `sample_rate` and `channels` via `ffprobe` fixes the second.

- **KTD4. `retag split` is decoupled from conversion.** It copies whatever tagged audio sits in the master folder, WAV or AIFF. Coupling them would block vibe folders on a conversion the user may not have run yet, and the user is currently DJing on WAV.

- **KTD5. TOML parsing uses stdlib `tomllib`.** Python is already pinned to `>=3.11` in `pyproject.toml`, where `tomllib` is stdlib. No new dependency.

- **KTD6. Destructive steps are opt-in per run, and the source is never deleted by default.** Conversion writes the AIFF, verifies it, tags it, and leaves the source in place unless `--delete-source` is passed. The plan's own Q4 records that no backup exists; a non-deleting default means a mistake costs disk, not music.

- **KTD7. The wrapper's `--dry` becomes a pass-through flag, not a subcommand rewrite.** It currently rewrites any `--dry` invocation to `plan`, which makes `retag split --dry` unreachable — verified by running it. Each subcommand gains its own `--dry` option instead.

### Assumptions

- Vibe playlists are subsets of the master. A vibe track absent from the master is a config error, reported and skipped, not an implicit addition. Three HOUSE tracks currently hit this.
- Re-running `split` leaves orphaned files in place and reports them (Q2).
- `playlists.toml` holds exactly one master (Q5).
- `ffmpeg` and `ffprobe` are on `PATH`. Both verified present at `/usr/local/bin/`.

---

## Implementation Units

### U1. AIFF branch in the tagger

- **Goal:** `write_tags` can tag an AIFF without corrupting it.
- **Requirements:** R5
- **Dependencies:** none
- **Files:** modify `src/soundcloud_retag/tagger.py`; test `tests/test_tagger.py`
- **Approach:** Add an `.aiff`/`.aif` branch to `_open_id3` returning `(container.tags, container)` from `mutagen.aiff.AIFF`, calling `add_tags()` when tags are absent — the same shape as the existing `WAVE` branch. The existing `update_to_v23()` and `container.save(v2_version=3)` tail then applies unchanged.
- **Execution note:** Start from a failing test that tags a real AIFF and reopens it. The current bare-`ID3` path fails by producing a file `ffprobe` rejects, so the red is observable at the container level, not just the frame level.
- **Patterns to follow:** the `.wav` branch in `tagger._open_id3` (lines 33-37).
- **Test scenarios:**
  - Tagging an AIFF then reloading it returns ID3 version `(2, 3, 0)` with `TPE1`, `TALB`, `TCON` and one `APIC` frame intact.
  - `ffprobe` reports a valid `aiff` container and an attached picture stream after tagging.
  - Tagging a WAV still round-trips as before — the existing branch is unaffected.
  - Tagging an AIFF that already carries tags overwrites rather than duplicating frames.
- **Verification:** an AIFF tagged by `write_tags` opens cleanly in mutagen and `ffprobe`, and carries all five frame types.

### U2. Lossless conversion with verification

- **Goal:** convert an audio file to AIFF and prove the audio is unchanged.
- **Requirements:** R6, R8, R9
- **Dependencies:** none
- **Files:** create `src/soundcloud_retag/convert.py`; test `tests/test_convert.py`
- **Approach:** `convert_to_aiff(source) -> Path` shells out to `ffmpeg -map_metadata -1 -c:a pcm_s16be`. `verify_lossless(source, output) -> VerifyResult` compares (a) the audio-only PCM hash from `ffmpeg -map 0:a -c:a pcm_s16le -f md5 -` on both sides and (b) the `sample_fmt`/`sample_rate`/`channels` triple from `ffprobe`. Both must pass. `probe_stream(path)` wraps the `ffprobe` call. Return structured results rather than raising, so the caller decides what to do with a failure.
- **Execution note:** Write the bit-depth-truncation test first — it is the case the naive `-f md5 -` recipe passes incorrectly, so it must fail before the format comparison is added.
- **Patterns to follow:** `tagger.fetch_artwork` for the return-`None`-on-failure convention.
- **Test scenarios:**
  - A 16-bit/48kHz WAV converts to AIFF and verification passes with matching hashes.
  - A synthesised 24-bit source converted to 16-bit output **fails** verification on the format triple, even though the PCM hashes match.
  - A source carrying embedded cover art verifies deterministically across repeated runs.
  - A FLAC source converts and verifies.
  - An MP3 source converts and verifies, confirming the decode is bit-exact.
  - A truncated or corrupt output fails verification rather than raising.
  - Missing `ffmpeg` produces a clear error naming the binary.
- **Verification:** all seven scenarios pass; the 24-bit case is the load-bearing one.

### U3. Preflight safety checks

- **Goal:** refuse to start work that would exhaust the disk or run without a rollback.
- **Requirements:** R1, R2, R3
- **Dependencies:** none
- **Files:** create `src/soundcloud_retag/safety.py`; test `tests/test_safety.py`
- **Approach:** `estimate_bytes(paths, factor)` sums sizes against a growth factor (1.0 for WAV to AIFF, ~4.8 for MP3 to AIFF). `check_free_space(target, needed)` uses `shutil.disk_usage` and abort below `needed` plus a 10% margin. `ensure_backup(folder)` copies to `<folder>.backup` when absent and returns its path, skipping when one exists. The data volume currently holds 14-19Gi free at 96-97% capacity, so this is a live constraint.
- **Patterns to follow:** `cli._resolve_music_dir` for the `SystemExit` message style.
- **Test scenarios:**
  - Estimating WAV-to-AIFF returns approximately the input size; MP3-to-AIFF returns roughly 4.8x.
  - A needed size above available space aborts with a message naming both figures.
  - A needed size just under available space, but inside the margin, also aborts.
  - `ensure_backup` on a folder with no existing backup creates one containing every file.
  - `ensure_backup` on a folder with an existing backup returns the path without recopying.
- **Verification:** an under-provisioned target aborts before any file is written.

### U4. Wire conversion into `apply`

- **Goal:** `retag apply --to-aiff` converts, verifies, tags, renames and records the path mapping.
- **Requirements:** R4, R7, R8, R10, R11, R12
- **Dependencies:** U1, U2, U3
- **Files:** modify `src/soundcloud_retag/cli.py`; test `tests/test_cli_apply.py`
- **Approach:** Add `--to-aiff`, `--delete-source` (default off per KTD6) and `--allow-mp3` to `apply`. Per file: preflight, convert, verify, tag via the existing `write_tags`, reopen to confirm readability, rename via the existing `target_path`/`resolve_collision`, then delete the source only when both verification and readability passed and `--delete-source` was given. Append each `source -> output` pair to `<folder>/.retag-paths.tsv` so superseded Rekordbox entries can be identified. MP3 input is skipped unless `--allow-mp3`.
- **Execution note:** The failure paths matter more than the happy path here — write the "verification fails, source survives" test before the conversion is wired in.
- **Patterns to follow:** the existing per-row loop in `cli.apply` (lines 276-299), including its per-file `except` that reports and continues.
- **Test scenarios:**
  - A confident match converts, tags and renames to `<title>.aiff`.
  - Verification failure leaves the source present, writes no output, and reports the file.
  - A tag-write failure after successful verification leaves the source present.
  - `--delete-source` omitted leaves both files; passed, removes only verified sources.
  - MP3 input is skipped without `--allow-mp3` and converted with it.
  - The path-mapping file contains one line per converted file.
  - Review-band and unmatched rows are untouched, preserving current behaviour.
- **Verification:** a run over a scratch copy produces tagged AIFFs, an intact source set, and a complete mapping file.

### U5. `playlists.toml` loading and validation

- **Goal:** parse the split config and prove every playlist resolves before any file moves.
- **Requirements:** R13, R14, R15
- **Dependencies:** none
- **Files:** create `src/soundcloud_retag/playlists.py`; test `tests/test_playlists.py`
- **Approach:** `load_config(path) -> SplitConfig` parses with `tomllib` into Pydantic models (`MasterEntry`, `VibeEntry`). `validate_against_spotify(config, client)` fetches every playlist, confirms each resolves, and computes the per-vibe subset difference. Return the non-subset track list rather than raising, so the caller can report and continue.
- **Patterns to follow:** `config.Settings` for the Pydantic style; `cli._load_playlist` for client usage.
- **Test scenarios:**
  - A well-formed file parses into one master and five vibes.
  - A missing `url` or `folder` key fails with a message naming the offending entry.
  - A vibe folder name duplicating another vibe's is rejected.
  - An unresolvable playlist URL is reported, naming which entry failed.
  - Vibe tracks absent from the master are returned as a subset violation, not an exception.
- **Verification:** the real `playlists.toml` parses and reports exactly the three known non-subset HOUSE tracks.

### U6. The `split` command

- **Goal:** copy tagged master files into sibling vibe folders.
- **Requirements:** R16, R17, R18, R19
- **Dependencies:** U5
- **Files:** create `src/soundcloud_retag/splitter.py`; modify `src/soundcloud_retag/cli.py`; test `tests/test_splitter.py`
- **Approach:** New `split` Typer command reading `playlists.toml`. Validate config, check destination collisions and free space, match each vibe's tracks to files in the master folder using the existing `matching.match_files`, and copy. Reuse the master run's match map rather than re-matching by title — `build_filename` discards the artist, so titles alone are ambiguous where they repeat. Refuse any destination that exists, is non-empty, and lacks a `.retag-split` marker; write that marker on success.
- **Execution note:** The collision refusal is the destructive-risk surface. Test it against a populated fixture folder before the copy path exists.
- **Patterns to follow:** `matching.match_files` for the matching contract; `cli.apply` for command structure.
- **Test scenarios:**
  - Five vibes produce five sibling folders holding the expected counts.
  - A track in two vibes is copied into both.
  - A master track in no vibe stays only in the master folder.
  - An existing non-empty destination without a marker aborts and names the folder.
  - An existing destination with a marker is refreshed rather than refused.
  - A vibe track with no local file is reported, not fabricated.
  - Orphaned files from a previous run are reported and left in place.
- **Verification:** running against a scratch master reproduces the 106/41/16/12/10/8 shape with no writes outside the vibe folders.

### U7. Wrapper support for `split` and per-subcommand `--dry`

- **Goal:** `retag split` and `retag split --dry` reach the split command.
- **Requirements:** R22, R23, R24
- **Dependencies:** U6
- **Files:** modify `retag`; test `tests/test_wrapper.sh`
- **Approach:** Add `split` to the subcommand allowlist at line 60. Replace the `--dry`-rewrites-to-`plan` block (lines 67-81) with pass-through: keep `--dry` in the argument list and let each subcommand accept it. `apply --dry` becomes a preview inside `apply` rather than a redirect to `plan`, preserving the current safe-by-default behaviour without the rewrite.
- **Execution note:** Characterise the current wrapper behaviour first — `retag split` today exits with `Not a directory: split` because `split` falls through as a positional folder argument.
- **Patterns to follow:** the existing `case` block at lines 59-65.
- **Test scenarios:**
  - `retag split --dry` reaches `split` with dry mode set.
  - `retag apply --dry` previews without writing.
  - `retag` with no subcommand still defaults to `plan`.
  - `retag --help` still passes through untouched.
  - Apply-only flags no longer need stripping.
- **Verification:** all five invocations reach the intended command.

### U8. Unripped-track reporting

- **Goal:** report what still needs ripping, without false positives.
- **Requirements:** R20, R21
- **Dependencies:** U6
- **Files:** modify `src/soundcloud_retag/splitter.py`; test `tests/test_reporting.py`
- **Approach:** Invert the match map to find playlist tracks that claimed no file. Before reporting one as unripped, search the whole `Documents/DRmare Music Converter/` tree — 3,081 MP3s live outside the master folder, so a master-folder-only check would report tracks the user already owns. Write `<master>/unripped.tsv` with artist, title and Spotify URL; list tracks found elsewhere separately as already-owned.
- **Patterns to follow:** `matching.collect_audio_files` for the recursive walk.
- **Test scenarios:**
  - A playlist track with no file anywhere is reported as unripped with its Spotify URL.
  - A playlist track present only as an MP3 elsewhere is reported as already-owned, not unripped.
  - A fully-ripped playlist writes an empty report and exits zero.
  - The report is valid TSV with one header row.
- **Verification:** against the live library the report separates genuinely-missing tracks from ones held elsewhere.

---

## Verification Contract

| Gate | Command | Passes when |
|---|---|---|
| Lint | `ruff check src tests` | no findings |
| Unit tests | `pytest` | all pass |
| Conversion soundness | `pytest tests/test_convert.py` | the 24-bit truncation case fails verification |
| Wrapper routing | `bash tests/test_wrapper.sh` | all five invocations reach the intended command |
| Scratch-copy end-to-end | `retag apply --to-aiff -d <scratch>` | AIFFs tagged and readable; sources intact |
| No live mutation | `git status` in the library folder is irrelevant; `OP001/` file count unchanged | the live library is untouched by this branch |

`pytest` is a new dev dependency; add it to `pyproject.toml` under an optional `dev` extra.

---

## Definition of Done

- All eight units land with their test scenarios implemented and passing.
- `tests/` exists and `pytest` runs green from a clean checkout.
- `retag split --dry` and `retag apply --dry` both reach their commands.
- Conversion refuses to delete a source unless verification and readability both passed **and** `--delete-source` was given.
- Free-space and backup preflights abort before any write when unsatisfied.
- `OP001/` is unmodified by this branch — the live run is a separate, user-initiated step.
- `playlists.toml` validates and reports the three known non-subset HOUSE tracks.
