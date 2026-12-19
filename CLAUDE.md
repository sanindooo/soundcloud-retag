# retag — operating guide for agents

A CLI that uses a **Spotify playlist as the source of truth** to rename and retag
local audio rips, convert them to AIFF, and split a master playlist into
"vibe" subfolders.

When someone describes what they want in plain language, map it to the commands
below and run it. Ask only when a choice is genuinely destructive or ambiguous.

---

## Who uses this

Stephen DJs house, UK garage, disco and some hard house, and uses this repo to prep his own library. He runs Rekordbox 5.8.7 on this Mac, plays on Pioneer gear (XDJ-700 class) and rehearses at Pirate Studios. He rides a track for about 2:30 to 3:00 before mixing out, so time sets at about 2:45 a track (an hour is roughly 22 tracks), not full length. AIFF is the library format. He is relaxed about source quality for a rehearsal but wants to know which tracks are 128k-class before a club gig. Never suggest rip tools that strip DRM. Set planning notes: `docs/set-planning-op001.md`.

---

## Safety rules — these are not negotiable

1. **Always dry-run first.** `--dry` on any command previews and writes nothing.
   Show the user the preview before doing the real thing, unless they explicitly
   said to skip it.
2. **`--delete-source` removes the user's audio files.** Only pass it when the
   user asked for it in this conversation. It is off by default; leaving it off
   costs disk, not music.
3. **Never run `apply` while the user is DJing from that folder.** Renaming
   orphans their Rekordbox entries and takes their cue points with it.
4. **Check free space before a conversion or split.** The tool aborts on its own,
   but say the number first — these libraries are gigabytes and the volume is
   often near capacity.
5. **Never `git push` or open a PR** unless asked.

---

## What the user says → what to run

| They say | Run |
|---|---|
| "what would this do", "preview", "check" | `retag apply --dry` |
| "fix the names/tags", "retag these" | `retag apply` |
| "convert to AIFF", "Rekordbox can't see my tags" | `retag apply --to-aiff` |
| "…and delete the originals" | add `--delete-source` |
| "I already have a backup" | add `--skip-backup` |
| "split into my vibe folders" | `retag split` |
| "preview the split" | `retag split --dry` |
| "use this playlist instead" | pass the Spotify URL as an argument |
| "do it to this other folder" | pass the folder path, or `-d "<path>"` |
| "it's saying not authorised" | `retag login` |
| "sort my new DNB/UKG/house/breaks" | `retag grow <dnb\|ukg\|house\|break> --dry`, then without `--dry` |
| "since <date>" | add `--since YYYY-MM-DD` (default: that genre's last run) |
| "re-sort it" | add `--resort` |

Playlist and folder can be given in either order; each falls back to `.env`.

```bash
retag apply "https://open.spotify.com/playlist/XXXX" "~/Music/Other Folder" --dry
```

**Growth library.** `retag grow` writes to Spotify, so dry-run first and show the
sort. Spotify's API cannot create folders or move playlists into them; new
playlists are private and the user drags them into folders. Writing needs
`playlist-modify-*` scope: on "Insufficient client scope", run `retag login --force`
(plain `login` reuses the cached token). Dropped tracks (`"vibes": []`) are
remembered in `.cache/grow-dropped.json` and skipped on later runs.

---

## Pointing it at a different folder or library

Three levels, in order of how permanent the change is:

**One-off run.** Pass the folder positionally or with `-d`:
```bash
retag apply --dry -d "~/Music/Tech House Sets"
```

**A different split config.** `playlists.toml` is read from the repo root by
default; `--config` overrides it. One file per library:
```bash
retag split --config ~/configs/techno.toml --dry
```

**A new default.** Edit `MUSIC_DIR` and `SPOTIFY_PLAYLIST_URL` in `.env`.

The split's vibe folders are always created as **siblings of the master folder**,
named by the `folder` value in `playlists.toml`.

---

## Known gotchas — check these before diagnosing anything else

**iCloud eviction is the most common cause of a failed run.** If the library
lives under `~/Documents` or `~/Desktop` with iCloud sync on, macOS evicts files
and reading one raises `ETIMEDOUT` (errno 60). Check first:

```bash
python3 -c "
import os,glob,sys
D=0x40000000
f=glob.glob(sys.argv[1]+'/*')
print(sum(1 for x in f if os.stat(x).st_flags & D), 'of', len(f), 'evicted')
" "<folder>"
```

Fix: Finder → right-click the folder → **Download Now**, then **Keep Downloaded**.
Better: move the library to `~/Music/`, which is not synced.

**Rekordbox cannot read ID3 tags inside a WAV.** It reads the RIFF `LIST/INFO`
chunk and ignores the `id3 ` chunk entirely, regardless of chunk-id case. WAV has
no field for cover art at all. This is confirmed by controlled test, not
inference — see `docs/solutions/integration-issues/rekordbox-wav-id3-tag-visibility.md`.
**AIFF is the fix.** FLAC also works in Rekordbox but will not load on an XDJ-700.

**Renaming orphans Rekordbox entries.** Rekordbox indexes by absolute path. After
any rename or conversion the user must remove those tracks from their collection
and re-add the folder — a refresh is not enough. `.retag-paths.tsv` in the folder
maps old paths to new.

**A failed conversion is often transient.** Failures are appended to
`retag-failures.log` with ffmpeg's own error. Re-running is safe: sources are
untouched and no `.aiff` is left behind for a failed file. Try once more before
concluding a file is broken.

**Re-running a conversion is not resumable yet.** A file already converted is
skipped, but an interrupted one may produce `track (2).aiff`. Let a run finish.

---

## Layout

| Path | What it is |
|---|---|
| `src/soundcloud_retag/cli.py` | Typer commands: `login`, `plan`, `apply`, `split`, `grow` |
| `src/soundcloud_retag/growth.py` | Growth library: sort new tracks into "DJ <genre> <vibe>" Spotify playlists |
| `growth.toml` | Growth genres, source playlists and vibe descriptions (gitignored) |
| `plans/grow-<genre>.json` | The editable sort `grow --dry` writes; the real run applies it |
| `src/soundcloud_retag/convert.py` | AIFF transcode + losslessness verification |
| `src/soundcloud_retag/splitter.py` | Vibe-folder splitting and unripped reporting |
| `src/soundcloud_retag/playlists.py` | `playlists.toml` parsing and validation |
| `src/soundcloud_retag/safety.py` | Free-space and backup preflight |
| `src/soundcloud_retag/matching.py` | Fuzzy match of local files to Spotify tracks |
| `retag` | Bash wrapper; bootstraps the venv, routes subcommands |
| `playlists.toml` | Master + vibe playlists (gitignored) |
| `.env` | Credentials and defaults (gitignored) |
| `docs/solutions/` | documented solutions to past problems, by category with YAML frontmatter (`module`, `tags`, `problem_type`) — relevant when debugging in a documented area |
| `CONCEPTS.md` | shared domain vocabulary: master playlist, vibe, split, confidence band, orphan |

## Verifying a change

```bash
.venv/bin/python -m pytest -q     # 102 tests
bash tests/test_wrapper.sh        # wrapper routing
.venv/bin/python -m ruff check src tests
```

`ruff` reports 30 pre-existing findings across `src` and `tests` — 23 in `cli.py`,
3 in `llm_genre.py`, and one each in `auth.py`, `convert.py`, `matching.py` and
`tests/test_splitter.py`. Do not fix them incidentally; do not add new ones.
