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

**Vibe** — a Spotify playlist holding a themed subset of a master, independent of how that
subset is materialised. A vibe must be a subset without exception: a track in a vibe but not in its
master was never downloaded, so it cannot be produced and is reported instead. Vibes may
overlap each other freely, and a track may belong to as many as apply.

**Split** — the process of deriving one output per vibe from a master folder's already-tagged
files. It has two realisations: a folder of copies, or a playlist of references. Splitting
never moves or deletes in either form: the master remains the complete set, and tracks
belonging to no vibe stay there alone. Choose the folder form when physical separation is
the point, such as a stick carried to a venue; choose the playlist form when the consuming
application identifies tracks by location, where copies become duplicate identities.

**Playlist split** — the realisation of a split that writes one playlist file per vibe
instead of copying audio. Each line is an absolute path into the single master folder, so a
track in five vibes remains one file and one [[Collection entry]]. Absolute rather than
relative because the consumer resolves each line against its own location-keyed index, not
against wherever the playlist file sits. It claims no ownership of anything and so needs no
[[Split marker]]: a playlist is not a container that could hold someone else's files, and
regenerating it replaces it outright.

**Collection entry** — the consuming DJ application's record of one track, keyed on its
absolute path. Two paths holding identical bytes are two entries, each with its own
waveform analysis and its own cue points; the application is not failing to notice they
match, it is correctly reporting two files. A playlist line is a pointer to an entry, never
a copy of one, so grouping tracks into playlists cannot duplicate them — only storing the
same audio at a second path can. See [[Path map]] for what happens to an entry when the
file underneath it is renamed.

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
a local file until something reads it, at which point the read either blocks while the contents
are fetched and fails with a timeout if that stalls, or — in a second mode — returns zero bytes
and reports success. The silent form is the more dangerous: it raises nothing for error handling
to catch, so only comparing the bytes delivered against the size promised reveals it. The state
is transient in both directions: reading a file materialises it, and the system may evict it
again minutes later, so a check for it is only true for the instant it ran.

## Ownership

**Split marker** — in the folder split, a hidden file written into a vibe folder to record
that this tool created it. It is a claim of ownership rather than a completion receipt, so it
is written when the
folder is created rather than after copying succeeds — a run interrupted mid-copy must still
recognise the folder as its own on the next attempt. A folder that is non-empty and carries
no marker is treated as hand-curated and refused, which is what keeps a split out of the
library's pre-existing genre folders.

**Path map** — the record of which source file became which output during a conversion.
Because DJ libraries index tracks by absolute path, renaming or converting a file orphans
its entry in that library; the path map is what identifies the entries needing re-import.
