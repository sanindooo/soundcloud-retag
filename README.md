# retag

Renames, retags and converts local audio rips using a **Spotify playlist as the
source of truth** — then splits that playlist into "vibe" folders.

Built for `DRmare Music Converter` output, where files land as
`<uploader>_<title>.wav` with no embedded tags at all.

## What it does

For each local file it finds the matching Spotify track, then:

- **renames** it to the song title (`1999.aiff`) — the artist lives in the tag,
  not the filename
- **embeds** artist, album, year, genre, and 640px front-cover artwork as ID3v2.3
- **converts to AIFF**, verified bit-for-bit lossless, because Rekordbox cannot
  read ID3 tags inside a WAV
- **splits** the master playlist into sibling vibe folders from a config file

It handles the mess DRmare leaves behind: duplicated artist prefixes
(`Oppidan_Oppidan - DARWIN`), label prefixes (`bitbird_Chopsoe - NOTHING`),
decorative Unicode uploader names (`𝗰 𝗹 𝗶 𝗽 𝗽 . 𝗮 𝗿 𝘁` → `clipp.art`), and
characters DRmare replaced to make the name legal (`w_` was `w/`).

## Why AIFF

Rekordbox reads a WAV's RIFF `LIST/INFO` chunk and **ignores the ID3 chunk
entirely** — so tags written correctly are simply invisible, and WAV has no field
for cover art at all. Confirmed by controlled test, not inference.

AIFF holds the same PCM (conversion is verified byte-identical, not just
"lossless in theory") and displays everything. FLAC also works in Rekordbox but
**will not load on an XDJ-700**, so AIFF is the safe default.

## Setup

You need **Python 3.11+**, **ffmpeg** (`brew install ffmpeg`), and a free
[Spotify app](https://developer.spotify.com/dashboard).

1. `cp .env.example .env` and fill in `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET`
2. Add `http://127.0.0.1:8888/callback` to your Spotify app's Redirect URIs
   (Spotify rejects `localhost` — it must be the literal IP)
3. Set `MUSIC_DIR` to your library folder
4. Optionally add `ANTHROPIC_API_KEY` for genre classification
5. `./retag login` — opens a browser once, then caches a refresh token

Symlink it onto your PATH so it works from anywhere:

```bash
ln -s "$PWD/retag" ~/.local/bin/retag
```

The wrapper bootstraps its own virtualenv on first run.

## Commands

```bash
retag apply --dry                      # preview; writes nothing
retag apply                            # rename + tag in place
retag apply --to-aiff                  # convert to AIFF as well
retag apply --to-aiff --delete-source  # …and remove the originals (takes a backup first)
retag split --dry                      # preview the vibe split
retag split                            # copy into vibe folders
```

Pass a playlist URL and/or a folder in either order; each falls back to `.env`.

```bash
retag apply "https://open.spotify.com/playlist/XXXX" "~/Music/Other" --dry
```

Useful flags: `--include-review` (apply the yellow band too), `--tags-only`
(don't rename), `--allow-mp3` (convert MP3s, ~4.8x the size), `--skip-backup`.

## Splitting into vibe folders

Copy `playlists.toml.example` to `playlists.toml` and add your playlists:

```toml
[master]
url    = "https://open.spotify.com/playlist/XXXX"
folder = "OP001"

[[vibe]]
url    = "https://open.spotify.com/playlist/YYYY"
folder = "OP001 HOUSE"
```

Vibes must be **subsets of the master** — a track only in a vibe was never
downloaded, so it's reported and skipped. Folders are created as siblings of the
master, and the tool **refuses to write into a folder it didn't create**, so it
can't mix a split into one you curated by hand.

## Two things that will bite you

**Don't keep your library in iCloud Drive.** If it's under `~/Documents` or
`~/Desktop` with sync on, macOS evicts files and reads fail with
`Operation timed out`. Worse, Rekordbox can fail to load a track *mid-set*.
Move it to `~/Music/`, or right-click → **Keep Downloaded**.

**Renaming orphans your Rekordbox collection.** Rekordbox indexes by path, so
after converting you must remove those tracks and re-add the folder — a refresh
isn't enough, and cue points don't survive. Convert *before* you cue a set, not
after. `.retag-paths.tsv` maps old paths to new.

## Using it with Claude Code

`CLAUDE.md` in this repo tells an agent how to drive the tool, so you can say
what you want in plain language — "convert these to AIFF but keep the originals",
"preview the split" — and it maps that to the right command, including the
safety rules about when *not* to run something.

## Development

```bash
.venv/bin/python -m pytest -q     # 66 tests
bash tests/test_wrapper.sh        # wrapper routing
```
