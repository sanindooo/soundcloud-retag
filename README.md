# soundcloud-retag

Renames and retags local audio rips using a **Spotify playlist as the source of truth**.

Built for `~/Documents/DRmare Music Converter/`, where DRmare writes files as
`<uploader>_<title>.wav` with **no embedded tags at all** — no artist, no genre, no artwork.

## What it does

For each local file it finds the matching Spotify track and then:

- renames to `Artist - Title.wav`
- embeds artist, title, album, year
- embeds **genre** (Spotify stores genre on the *artist*, not the track, so this is
  the primary artist's genres — that's the ceiling of what Spotify can give)
- embeds **front-cover artwork** (640px, from the album object)

It handles the mess DRmare leaves behind: duplicated artist prefixes
(`Oppidan_Oppidan - DARWIN`), label/channel prefixes (`bitbird_Chopsoe - NOTHING`),
decorative Unicode uploader names (`𝗰 𝗹 𝗶 𝗽 𝗽 . 𝗮 𝗿 𝘁` → `clipp.art`), and
characters DRmare replaced to make the name legal (`w_` was `w/`).

## Setup

1. Fill in `.env` (see below).
2. `./.venv/bin/retag plan` — dry run, changes nothing.
3. `./.venv/bin/retag apply` — applies only the high-confidence matches.

## Commands

```bash
./.venv/bin/retag plan                    # preview every rename; writes plans/plan.csv
./.venv/bin/retag apply                   # green (confident) matches only
./.venv/bin/retag apply --include-review   # also apply the yellow band
./.venv/bin/retag apply --tags-only        # tag + artwork, leave filenames alone
```

`plan` colour-codes by match confidence: green = confident, yellow = review, red = no match.

## Notes

- **Playlist must be public.** Client Credentials cannot read private playlists.
  "Anyone with the link" is enough. No redirect URI is used at runtime.
- **No BPM or key.** Spotify removed `audio-features` for apps created after
  27 Nov 2024. rekordbox already analyses those locally.
- Renames never clobber: a taken name gets ` (2)` appended.
- Non-track items in a playlist (radio show episodes, mixes) will not match. Expected.
