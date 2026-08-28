# Concepts

Shared domain vocabulary for this project — entities, named processes, and status concepts
with project-specific meaning. Seeded with core domain vocabulary, then accretes as
ce-compound and ce-compound-refresh process learnings; direct edits are fine. Glossary only,
not a spec or catch-all.

## Playlists and folders

**Master playlist** — the Spotify playlist that is the source of truth for one library
folder. Every local file is matched against it, and its tracks supply the canonical artist,
title, album, artwork and release year. A track's presence in the master is what makes it
eligible to appear anywhere else.

**Vibe** — a Spotify playlist holding a themed subset of a master, and the sibling folder
produced from it. A vibe must be a strict subset: a track in a vibe but not in its master
was never downloaded, so it cannot be copied and is reported instead. Vibes may overlap
each other freely; a track in several vibes is copied into each.

**Split** — the process of copying a master folder's already-tagged files into one folder
per vibe. Splitting never moves or deletes: the master folder remains the complete set, and
tracks belonging to no vibe stay there alone.

**Losslessness verification** — the check that decides whether a converted file may replace
its source. It is deliberately two mechanisms rather than one: a digest of the decoded audio
alone, and a separate comparison of the stream's sample rate, channel count and bit depth.
The second exists because the digest is taken at a fixed sample format and is therefore
blind to a reduction in bit depth — a truncated file produces a matching digest. A source is
never deleted on a digest alone.

## Match outcomes

**Confidence band** — how strongly a local file matched a playlist track. Three bands:
*confident* is applied automatically; *review* is a plausible match withheld unless
explicitly opted into, because fuzzy scoring pairs remixes and same-title tracks
convincingly; *unmatched* means the file is left completely untouched. Each band's
threshold is a tuning constant, not part of the concept.

**Unripped track** — a playlist track with no local audio file anywhere in the library. The
distinction that matters is *anywhere*: a track absent from the master folder but present
elsewhere is already owned and must not be reported as needing a re-download.

**Orphan** — a file sitting in a vibe folder whose playlist no longer lists it. Orphans are
reported and never deleted; removing a track from a playlist is not consent to delete audio.

**Dataless file** — a file whose contents the operating system has evicted to cloud storage,
leaving the path, size and metadata intact but the bytes absent. It is indistinguishable from
a local file until something reads it, at which point the read blocks while the contents are
fetched and fails with a timeout if that stalls. The state is transient in both directions:
reading a file materialises it, and the system may evict it again minutes later, so a check
for it is only true for the instant it ran.

## Ownership

**Split marker** — a hidden file written into a vibe folder to record that this tool created
it. It is a claim of ownership rather than a completion receipt, so it is written when the
folder is created rather than after copying succeeds — a run interrupted mid-copy must still
recognise the folder as its own on the next attempt. A folder that is non-empty and carries
no marker is treated as hand-curated and refused, which is what keeps a split out of the
library's pre-existing genre folders.

**Path map** — the record of which source file became which output during a conversion.
Because DJ libraries index tracks by absolute path, renaming or converting a file orphans
its entry in that library; the path map is what identifies the entries needing re-import.
