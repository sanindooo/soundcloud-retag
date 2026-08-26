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

Add your Spotify keys to `.env`, then just run `retag`. The `retag` wrapper
bootstraps its own virtualenv on first run and is symlinked onto your PATH,
so it works from any directory.

## Commands

```bash
retag                                    # dry run against the .env default playlist
retag --dry <playlist-link>              # dry run
retag apply <playlist-link>              # apply for real
retag apply <playlist-link> --dry        # downgraded to a dry run, safely

retag apply <link> --include-review      # also apply the yellow band
retag apply <link> --tags-only           # tag + artwork, leave filenames alone
retag --dry <link> -d "/other/folder"    # point at a different folder
```

`--dry` (aliases: `--dry-run`, `-n`) always wins, even over an explicit `apply`,
and apply-only flags are dropped when it downgrades the command. Running `retag`
with no subcommand is a dry run too — you cannot mutate files by accident.

The playlist can be a share link, a `spotify:` URI, or a bare ID. Precedence:
**argument > `SPOTIFY_PLAYLIST_URL` in .env > interactive prompt.** So you can keep
a default in `.env` and still override it by pasting a different link on the call.

`plan` colour-codes by match confidence: green = confident, yellow = review, red = no match.

## Notes

- **Playlist must be public.** Client Credentials cannot read private playlists.
  "Anyone with the link" is enough. No redirect URI is used at runtime.
- **No BPM or key.** Spotify removed `audio-features` for apps created after
  27 Nov 2024. rekordbox already analyses those locally.
- Renames never clobber: a taken name gets ` (2)` appended.
- Non-track items in a playlist (radio show episodes, mixes) will not match. Expected.
