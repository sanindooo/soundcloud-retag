---
module: soundcloud_retag
date: 2026-08-31
problem_type: design_pattern
component: tooling
severity: high
applies_when:
  - "Organising the same audio files into more than one grouping (vibes, genres, sets)"
  - "The consuming application keys its library on absolute path (Rekordbox, Serato, iTunes)"
  - "Choosing between `retag split` folder copies and `retag split --playlists`"
  - "Physical separation is not required, so a pointer file can stand in for a copy"
symptoms:
  - "The same song appears twice in the Rekordbox collection with independent waveforms and cue points"
  - "Dragging vibe folders in one by one produces two entries for one track"
  - "A design note justifies duplication on disk cost alone and ignores the downstream index"
resolution_type: code_fix
related_components:
  - documentation
tags:
  - "rekordbox"
  - "m3u8"
  - "playlists"
  - "path-identity"
  - "duplicate-entries"
  - "single-source-of-truth"
  - "dj-software"
  - "cli-design"
---

# Reference the single copy: organising by copy duplicates identity in a path-keyed app

## Context

`retag split` was built to turn one master folder into vibe subsets. It reads the master
Spotify playlist, matches each track to a local file, and **copies** matched files into
sibling folders — `OP001 HOUSE`, `OP001 DANCY`, and so on. The selection machinery is
`selections_from_report` (`src/soundcloud_retag/splitter.py:139-144`), which flattens the
Spotify validation report into `VibeSelection` records of folder name plus track ids
(`src/soundcloud_retag/splitter.py:44-49`).

The design note in `playlists.toml:10-12` records exactly why the copy looked free (the
per-playlist track counts elsewhere in that file were verified on 2026-08-27 and have since
drifted — only the design rationale below is current):

```toml
# Vibes are subsets of the master. Tagged files are COPIED from the master
# folder into a sibling folder. Verified: no track appears in more than one
# vibe, so the split costs no duplicate storage.
```

That verification is true, and it answers the wrong question. "No duplicate storage" is a
statement about **disk**. The cost that actually landed was in **Rekordbox**, and Rekordbox
does not care about bytes — it keys its collection on **absolute path**. So:

```
~/Music/DJ/OP001/At Night.mp3          -> collection entry A
~/Music/DJ/OP001 HOUSE/At Night.mp3    -> collection entry B
```

One song, two entries, two waveform analyses, two independent sets of cue points. Rekordbox
is not malfunctioning here. Those genuinely *are* two files, and a library that indexes by
location is obliged to treat them as two things.

The user hit it in practice and described the symptom precisely:

> "if I drag the folders in bit by bit then they're treated as two unique songs even though
> they're the same"

### The misdiagnosis, and why it matters

The working theory was that the duplicate came from the **gesture**: that adding a track to
a playlist when it is already in the collection duplicates it, and that the safe route is to
drag from the collection rather than from Finder.

That is wrong, and the correction is the whole point of this learning:

- A playlist entry is a **pointer** to a collection entry, not a copy of one.
- Collection -> playlist: no duplicate, ever.
- Finder -> playlist, where that same path is already in the collection: Rekordbox matches on
  path, reuses the existing entry, and still does not duplicate.
- The **only** duplicating case is the same song existing at **two different paths**.

So the protective invariant is not "drag from the right place". It is **identical paths**.
Chasing the gesture would have produced an elaborate import ritual that fixed nothing,
because the folder copy would still be manufacturing a second path for every track.

## Guidance

**When the consuming application indexes by path (or by any location-shaped key), organise by
reference, not by copy.** A playlist file carries no audio — only paths — so a track can
appear in five playlists and remain one entry in the collection.

That is what shipped this session in the working tree: a new `src/soundcloud_retag/m3u.py`
and a `--playlists` flag on `retag split` (`src/soundcloud_retag/cli.py:545-549`):

```
--playlists    Write one .m3u8 per vibe instead of copying files. No duplicate audio.
```

The emitted file is deliberately plain — an `#EXTM3U` header and one absolute path per line
(`src/soundcloud_retag/m3u.py:35-44`):

```
#EXTM3U
/Users/you/Music/DJ/OP001/Artist - At Night.mp3
/Users/you/Music/DJ/OP001/Artist - Another One.mp3
```

Four implementation choices are load-bearing:

- **Absolute paths, not relative.** `render_m3u8` calls `path.resolve()` on every entry
  (`src/soundcloud_retag/m3u.py:42-43`). Rekordbox resolves each line against the collection
  *by path*; a relative entry would resolve against wherever the playlist file happens to
  sit, which is a different question with a different answer. Note `resolve()` also
  canonicalises symlinks, so if the library is reached through one, the emitted path will
  not string-match what the consumer stored from a Finder drag of the symlinked path.
- **`.m3u8`, UTF-8, no BOM.** `.m3u8` is by definition the UTF-8 variant of the format, and
  the write is `encoding="utf-8"` with the reasoning kept next to it
  (`src/soundcloud_retag/m3u.py:70-74`).
- **One matcher, not two.** `write_vibe_playlists` takes the same `match_map` the folder
  split uses, built by `build_match_map` (`src/soundcloud_retag/splitter.py:147-154`) and
  passed in at `src/soundcloud_retag/cli.py:580-586`. A track id with no local file is
  appended to `missing` (`src/soundcloud_retag/m3u.py:63-68`) rather than silently dropped,
  so the same matcher verdict drives both paths. There is no second definition of "matched".
  The *reporting* is thinner, though, and knowing that matters when you run it: the folder
  split resolves each miss to artist, title and URL and writes `unripped.tsv`
  (`src/soundcloud_retag/splitter.py:293`, `src/soundcloud_retag/splitter.py:378-381`),
  while the playlist branch keeps bare Spotify track ids
  (`src/soundcloud_retag/m3u.py:26`) and renders only a count
  (`src/soundcloud_retag/cli.py:614`). You are told how many slots are empty; you are not
  told which tracks they were.
- **The branch returns early.** `if playlists_only:` runs and returns at
  `src/soundcloud_retag/cli.py:579-588`, **before** the iCloud dataless scan at
  `src/soundcloud_retag/cli.py:590-597` and before `run_split` at
  `src/soundcloud_retag/cli.py:599-604`. Nothing is read and nothing is copied, so the
  eviction warning — which exists because reading an evicted file blocks and can time out —
  would be pure noise. Path emission does not touch file contents.

### Which one to reach for

| Situation | Use |
|---|---|
| Rekordbox, Music.app, any library that indexes by absolute path | `retag split --playlists` |
| USB stick for a CDJ, where physical separation *is* the deliverable | `retag split` (folder copy) |
| Unsure | `--playlists`. It is reversible: deleting a playlist never touches a file. |

The folder split is not deprecated and was not removed. It remains the correct tool for its
real use case — a CDJ reads a filesystem, not a collection database, and there the copies are
the product.

**What you give up.** The folder copies are also accidental redundancy, and that is not
hypothetical here. When silent iCloud eviction destroyed 35 files in this same library, 30
were recoverable *only* because the track existed in a vibe folder as well as the master —
see `docs/solutions/best-practices/silent-zero-byte-reads-and-derived-artifact-verification.md`.
Playlists remove that safety net: one copy per song is one copy to lose. Reference-over-copy
is still the right call for identity, but it converts a real backup from optional to
mandatory, because the accidental one is gone.

## Why This Matters

The cost of the wrong choice is not disk. Disk is cheap and the design note correctly proved
the copy was cheap. The cost is **duplicated identity in the consuming application**, and it
compounds in ways that are invisible at the moment you make it:

- **Two analyses.** Rekordbox analyses each entry independently — waveform, BPM, key. Twice
  the work for one song, and no guarantee the two agree.
- **Two sets of cue points.** This is the expensive one. Hot cues and memory cues live on the
  collection entry. Set your cues in the HOUSE copy and the master copy still has none. There
  is no merge. The work does not transfer, and you will not find out until you are mid-set
  loading the wrong one.
- **A collection that silently drifts.** Rate, colour-code, or re-tag one entry and the other
  keeps the old values. Nothing errors. Nothing warns. The two entries just diverge, and the
  longer the library lives the more expensive the reconciliation gets.

The general shape: **copying a file is a cheap operation on the filesystem and an expensive
one in any index built on top of it.** Disk cost is the visible cost and almost never the
real one. Before duplicating a file, ask what the downstream consumer thinks a file *is*.

There is a second, quieter reason this matters. The user's misdiagnosis was reasonable and
would have led to a ritual — "always drag from the collection" — that felt protective while
the actual duplication continued. A rule that governs the *gesture* cannot fix a problem
caused by the *layout*. When a workaround is about human procedure, check whether the
invariant it claims to protect is even the one that is broken.

## When to Apply

This generalises well past Rekordbox. Reach for reference-over-copy whenever the consumer
dedupes by **location** rather than by **content**:

- **Media libraries and DJ software** — Rekordbox, Serato, Traktor, Music.app, Plex. All key
  on path; all will happily hold the same song twice.
- **Photo managers** — importing the same image from two folders yields two assets with two
  independent edit stacks and two sets of keywords.
- **Asset pipelines and CDNs** — a duplicated asset gets a second id, a second cache entry,
  and a second invalidation you will forget to issue.
- **Any id-keyed store where the id is derived from location** — S3-key-based dedupe,
  document stores keyed on source path, embedding indexes keyed on file URI.

The diagnostic question is one line: **does the consumer identify things by where they are,
or by what they contain?** If by location, then every copy is a new entity, and every
organising scheme that works by copying is quietly a scheme that works by cloning. Organise
with pointers — playlists, symlinks, manifests, tags, saved queries — and keep exactly one
copy of the thing itself.

The inverse also holds and is worth stating: when the consumer is **content-addressed**
(git objects, a hash-keyed cache, a content-addressed blob store), copying is genuinely free
and this whole concern evaporates. The rule is not "never copy". It is "know what your
consumer thinks identity is".

## Examples

### Before — the folder split

```
~/Music/DJ/OP001/            <- master, every track
~/Music/DJ/OP001 HOUSE/      <- copies of the house tracks
~/Music/DJ/OP001 DANCY/      <- copies of the dancy tracks
```

Import all of it and Rekordbox holds the house tracks twice: once under `OP001`, once under
`OP001 HOUSE`. Two analyses, two cue sets, per duplicated track.

### After — the playlist split

```bash
./retag split --playlists --dry   # preview, writes nothing
./retag split --playlists         # write the .m3u8 files
```

Real numbers from this library, identical on the dry run and the real run:

- **5 playlists, 132 entries**, all written to the library root next to `OP001`
  (`output_dir=master_dir.parent`, `src/soundcloud_retag/cli.py:584`).
- Every one of the **132 emitted paths was verified to exist on disk**.
- Every entry points into the single master folder, which is what
  `_render_playlists` says out loud on success
  (`src/soundcloud_retag/cli.py:626-629`): *"Every entry points at ... — one copy per song, so
  importing these adds playlists without duplicating anything in your collection."*
- Imported into Rekordbox 5.8.7 and confirmed by the user: **"worked the charm!"**

The per-playlist summary table — playlist, tracks, not matched — is rendered at
`src/soundcloud_retag/cli.py:608-615`, so the gaps are on screen rather than inferred.

### The 21 empty slots are curation, not a matcher failure

153 vibe slots produced 132 entries. The 21-entry shortfall was chased down and is **not** a
matching bug:

- **10 tracks** are in the master Spotify playlist but were never downloaded, so no local
  file exists to point at.
- **11 tracks** are in a vibe playlist but not in the master playlist at all — flagged before
  the split runs by the "Not in master, cannot copy" violation loop
  (`src/soundcloud_retag/cli.py:574-575`).

Counted: master playlist **167 tracks**, matcher-attributed local files **157**, difference
**10**. Read that difference carefully. 157 is the size of `build_match_map`'s output — the
tracks the *fuzzy matcher was willing to attribute* (`src/soundcloud_retag/splitter.py:154`),
not the number of files on disk. So 167 − 157 = 10 is *consistent with* "never downloaded"
and does not prove it: a matcher miss looks identical from this angle. Confirm by name before
concluding, as was done here.

The 10 + 11 = 21 decomposition also rests on a premise worth stating: each of the 10 appears
in exactly one vibe, so each costs exactly one slot. A track in the master but in no vibe
would cost none, and the identity would not close.

And one path falls in neither bucket. `playlists.py:224` excuses a vibe track from being a
violation when a normalised artist-plus-title key matches the master — a deliberate fallback,
because Spotify issues different ids for the same recording across markets. But
`build_match_map` keys strictly on `track_id`. A market-variant id is therefore not a
violation, not undownloaded, and still an empty slot. That one *is* a real gap in this tool,
not curation.

### Importing into Rekordbox 5

Rekordbox 5 imports a `.m3u8` as a **new** playlist. Either drag the file onto the
**Playlists** heading in the sidebar, or use **File > Import > Import Playlist**.

Dropping a `.m3u8` onto an **existing** playlist to append is not reliably supported. The
dependable route to merge into an existing playlist:

1. Import the `.m3u8` as a new playlist.
2. Open the new playlist, select all.
3. Drag the selection into the target playlist.
4. Delete the temporary playlist.

That inner drag is collection-to-playlist, so by the invariant above it **cannot** duplicate
anything. Step 4 is safe for the same reason: deleting a playlist never touches the files or
the collection entries — it only removes pointers.

### Caveat: stale paths after a rename

If Rekordbox analysed these files **before** `retag` renamed them, the collection holds the
old absolute paths and the freshly imported playlist entries will show as missing. That is
the same path-indexing behaviour, seen from the other side. The fix is to re-import the
master folder so the collection carries the current paths — a refresh is not sufficient — and
`.retag-paths.tsv` maps old paths to new. See
`docs/solutions/integration-issues/rekordbox-wav-id3-tag-visibility.md` for the same
re-import rule in its original context.

### Verification performed

- `ruff check src/soundcloud_retag/cli.py` (ruff 0.16.5) reports **23** findings both before
  and after the change — none added. `m3u.py` is clean.
- `RETAG_DRY_ECHO=1 ./retag split --playlists --dry` resolves to `split --playlists --dry`,
  which is what actually proves the flag survives the wrapper: it passes through the `--dry`
  extraction loop (`retag:48-56`) and `split` routes as a subcommand (`retag:58-67`).
  **`./retag split --help` cannot prove this** — `--help` execs straight through at
  `retag:41-46`, before any extraction or routing runs, so it only shows that Typer declares
  the option. The check is not ceremonial: this repo has a prior wrapper regression where
  `--dry` rewrote the subcommand to `plan`, leaving `retag split --dry` unreachable
  (`retag:74-76`).
- Dry run and real run produce the same 5 / 132 numbers.
- All 132 emitted paths verified to exist on disk.
- **27 unit tests** cover the module and the branch: `tests/test_m3u.py` (22) pins the
  render contract, the write/dry-run split, missing-id accounting and filename sanitising;
  `tests/test_cli_split_playlists.py` (5) pins the *ordering* claimed above by patching
  `run_split` and `is_dataless` to raise, so reaching either fails the test. That ordering
  assertion was mutation-checked — moving the dataless scan above the branch makes it fail —
  because a test that has never been seen to fail proves nothing. `tests/test_wrapper.sh`
  gained routing and acceptance assertions for `--playlists`. Suite: 94 passing.

## References

- Playlist writer, with the reasoning in the module docstring:
  `src/soundcloud_retag/m3u.py:1-11`
- Absolute-path rendering: `src/soundcloud_retag/m3u.py:35-44`
- Missing-track reporting and the UTF-8/no-BOM write: `src/soundcloud_retag/m3u.py:59-82`
- `--playlists` flag: `src/soundcloud_retag/cli.py:545-549`
- Early-return branch, ahead of the iCloud check and `run_split`:
  `src/soundcloud_retag/cli.py:579-588`
- Playlist rendering and the "one copy per song" message:
  `src/soundcloud_retag/cli.py:608-629`
- Shared matcher and selection adapters: `src/soundcloud_retag/splitter.py:139-154`
- The disk-cost design note that framed the copy as free: `playlists.toml:10-12`
- Re-import after rename, path indexing:
  `docs/solutions/integration-issues/rekordbox-wav-id3-tag-visibility.md`
