---
module: soundcloud_retag
date: 2026-08-26
problem_type: integration_issue
component: tooling
severity: high
symptoms:
  - "GET /v1/playlists/{id}/tracks returns 403 Forbidden"
  - "The playlist object returns 200 but tracks.total is null and items is empty"
  - "Playlist track parsing silently yields zero tracks with no error raised"
  - "GET /v1/artists?ids= returns 403 while GET /v1/artists/{id} returns 200"
  - "The genres field is absent from every artist object"
root_cause: wrong_api
resolution_type: code_fix
related_components:
  - documentation
tags:
  - spotify
  - web-api
  - breaking-change
  - oauth
  - client-credentials
  - metadata
---

# Spotify Web API — February 2026 breaking changes

## Problem

Spotify's February 2026 API revision removed and renamed endpoints and fields that most
client libraries and the published reference docs still describe. Code written against the
old contract fails in three different ways — a hard 403, a *silent* empty result, and a
field that simply vanishes — which makes the root cause hard to identify from any one symptom.

## Symptoms

Four distinct failures, all from the same revision:

| Request | Result |
|---|---|
| `GET /v1/playlists/{id}/tracks` | `403 Forbidden` |
| `GET /v1/playlists/{id}` | `200`, but the `tracks` field is stripped |
| `GET /v1/artists?ids=` (batch) | `403 Forbidden` |
| `GET /v1/artists/{id}` (single) | `200`, but no `genres` field |

The most dangerous is the second: parsing code that reads `tracks` from the playlist object
gets no error at all, just zero results.

## What Didn't Work

- **Assuming a permissions problem.** The 403 on `/tracks` looked like a private-playlist or
  scope issue. It was not — the playlist returned `public: true` and its metadata read fine.
- **Blaming Client Credentials for the 403.** A plausible theory, since `/browse/new-releases`
  also 403s on a new app. But `/items` returns `401 Valid user authentication required`, a
  *different* status with a different meaning. Conflating the two sends you tuning auth when
  the path itself is wrong.
- **Trusting the published reference docs.** The documented artist schema still advertises
  `genres`, `popularity` and `followers`. The live API returns none of them. The docs lag the
  revision, so schema examples cannot be used to verify current behaviour.
- **Adding `market=` to the request.** A common fix for track-object oddities. No effect here.

## Solution

**1. `/tracks` is now `/items`.**

```python
url = f"{API}/playlists/{playlist_id}/items"   # was /tracks
```

**2. The payload moved inside each entry, and the old key was reused as a boolean.**

This is the silent-failure trap. `entry["track"]` still exists — it is now a *type
discriminator* (`"track": true`), not the track object. Reading it yields `True`, and
`True.get("id")` either raises or is skipped depending on the guard.

```python
candidate = entry.get("item")            # the track object now lives here
if not isinstance(candidate, dict):
    candidate = entry.get("track")       # tolerate the old shape
if not isinstance(candidate, dict):
    continue                             # boolean discriminator — skip
```

See `src/soundcloud_retag/spotify.py:119-127`.

**3. `/items` requires user authentication.** Client Credentials is not sufficient — it
returns `401 Valid user authentication required` even for a public playlist you own. Use the
Authorization Code flow. The loopback redirect URI must use the IPv4 literal; Spotify no
longer accepts `localhost`:

```
http://127.0.0.1:8888/callback
```

**4. Artist genres are gone — do not build on them.** Verified absent across six real artists
including large mainstream ones. Batch `/artists?ids=` returns 403 on a development-mode app;
the singular endpoint works but returns no `genres` key. Any genre feature needs a different
source entirely.

## Why This Works

The revision made three independent changes that happen to interact:

1. **A path rename** (`/tracks` → `/items`) — produces the 403.
2. **A payload reshape** (`entry["track"]` → `entry["item"]`, with `track` reused as a
   boolean) — produces the silent empty result, because the old key still resolves truthily.
3. **A field removal** (`genres`, `popularity`, `followers` off the artist object) and a
   tightening of batch endpoints for development-mode apps.

Reusing `track` as a boolean is what makes this expensive to diagnose. A removed key would
raise; a repurposed key returns a truthy value that fails silently downstream.

## Prevention

- **Treat a 200 with missing data as a failure signal.** Assert on counts, not status codes.
  A `total` of `None` where an integer is expected is the earliest detectable symptom:

  ```python
  tracks = client.playlist_tracks(playlist_id)
  assert tracks, f"playlist {playlist_id} returned zero tracks — check the API contract"
  ```

- **Distinguish 401 from 403 before theorising.** `401` means "authenticate differently";
  `403` means "this is not yours to call". They point at different fixes.
- **Probe a known-good endpoint when diagnosing.** `/browse/new-releases` failing alongside
  your target endpoint indicates an app-tier restriction rather than a bug in your request.
- **Verify schema fields against the live API, not the docs**, when a provider has announced
  a breaking revision. Print `sorted(response.json().keys())` rather than trusting examples.
- **Guard shape-dependent parsing with `isinstance`.** `if track and track.get(...)` passes a
  boolean through to an attribute access; `isinstance(candidate, dict)` does not.

## References

- Spotify changelog: https://developer.spotify.com/documentation/web-api/references/changes/february-2026
- Current playlist items endpoint: https://developer.spotify.com/documentation/web-api/reference/get-playlists-items
- Implementation: `src/soundcloud_retag/spotify.py:109-131`
