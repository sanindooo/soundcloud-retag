"""CLI: preview the rename/retag plan, then apply it."""

import csv
from datetime import datetime
import json
from pathlib import Path
import re
from typing import Optional

import typer
from mutagen.aiff import AIFF
from rich.console import Console
from rich.table import Table

from .auth import get_user_token
from .config import settings
from .convert import convert_to_aiff, probe_stream, require_binaries, verify_lossless
from . import growth
from .genre import GenreResolver
from .llm_genre import LLMGenreResolver
from .matching import MatchResult, SpotifyTrack, build_track, collect_audio_files, match_files
from .playlists import load_config, validate_against_spotify
from .safety import check_free_space, ensure_backup, estimate_bytes
from .m3u import write_vibe_playlists
from .splitter import (
    build_match_map,
    is_dataless,
    run_split,
    selections_from_report,
)
from .spotify import SpotifyClient, extract_playlist_id
from .tagger import fetch_artwork, resolve_collision, target_path, write_tags

app = typer.Typer(add_completion=False, help=__doc__)
console = Console()

CONFIDENCE_STYLE = {"confident": "green", "review": "yellow", "unmatched": "red"}

#: Decompressing an MP3 to PCM inflates it roughly five-fold; WAV/FLAC land near 1:1.
MP3_GROWTH_FACTOR = 4.8
LOSSLESS_GROWTH_FACTOR = 1.0

#: Rekordbox keeps its own absolute paths, so a converted library leaves orphaned entries
#: behind. Recording every source -> output pair is the only way to find them afterwards.
PATH_MAP_NAME = ".retag-paths.tsv"

AIFF_SUFFIXES = {".aiff", ".aif"}

TARGETS_ARGUMENT = typer.Argument(
    None,
    metavar="[TARGETS]...",
    help="A Spotify playlist (share link, spotify: URI, or bare ID) and/or a folder "
    "of audio files, in either order. Each falls back to .env when omitted.",
)
MUSIC_DIR_OPTION = typer.Option(
    None,
    "--music-dir",
    "-d",
    help="Explicit folder of audio files. Overrides a folder given positionally.",
)

SPOTIFY_ID = re.compile(r"^[A-Za-z0-9]{22}$")


def _looks_like_playlist(value: str) -> bool:
    """A playlist reference, as opposed to a path on disk.

    An existing directory always wins, so a folder that happens to be named like
    a Spotify ID is still treated as a folder.
    """
    candidate = value.strip()
    if Path(candidate).expanduser().is_dir():
        return False
    lowered = candidate.lower()
    if "spotify.com" in lowered or lowered.startswith("spotify:"):
        return True
    if SPOTIFY_ID.match(candidate):
        return True
    return False


def _split_targets(
    targets: Optional[list[str]], music_dir: Optional[Path]
) -> tuple[Optional[str], Optional[Path]]:
    """Sort positional arguments into (playlist, folder), in either order."""
    playlist: Optional[str] = None
    folder: Optional[Path] = None
    for value in targets or []:
        if _looks_like_playlist(value):
            if playlist:
                raise SystemExit(f"Two playlists given: {playlist!r} and {value!r}")
            playlist = value
        else:
            if folder:
                raise SystemExit(f"Two folders given: {folder} and {value}")
            folder = Path(value).expanduser()
    if music_dir:
        folder = music_dir
    return playlist, folder


def _resolve_playlist(playlist: Optional[str]) -> str:
    """Argument wins, then the .env default, then ask."""
    chosen = (playlist or settings.spotify_playlist_url or "").strip()
    if not chosen:
        chosen = typer.prompt("Paste the Spotify playlist link").strip()
    if not chosen:
        raise SystemExit("No playlist given.")
    return chosen


def _resolve_music_dir(music_dir: Optional[Path]) -> Path:
    chosen = music_dir or settings.music_dir
    if not chosen.is_dir():
        raise SystemExit(f"Not a directory: {chosen}")
    return chosen


def _load_playlist(playlist_url: str) -> list[SpotifyTrack]:
    settings.require_credentials()
    playlist_id = extract_playlist_id(playlist_url)
    with SpotifyClient(
        settings.spotify_client_id,
        settings.spotify_client_secret,
        settings.spotify_redirect_uri,
        settings.token_cache_path,
    ) as client:
        name = client.playlist_name(playlist_id)
        raw_tracks = client.playlist_tracks(playlist_id)
        console.print(f"Playlist [bold]{name}[/bold]: {len(raw_tracks)} tracks")
        tracks = [build_track(raw) for raw in raw_tracks]

    _apply_genres(tracks)
    return tracks


def _apply_genres(tracks: list[SpotifyTrack]) -> None:
    """Deezer supplies a weak hint; Claude does the actual classification."""
    console.print("Looking up genre hints (Deezer)…")
    hints: dict[str, str] = {}
    resolver = GenreResolver(settings.cache_dir / "genres.json")
    try:
        for track in tracks:
            primary = track.artists[0] if track.artists else ""
            found = resolver.lookup(primary, track.title)
            hints[f"{primary}|{track.title}".lower()] = "; ".join(found)
            track.genres = found
    finally:
        resolver.close()

    if not settings.anthropic_api_key:
        console.print(
            "[yellow]No ANTHROPIC_API_KEY in .env — falling back to Deezer genres, "
            "which are unreliable for this library.[/yellow]"
        )
        return

    console.print(f"Classifying {len(tracks)} genres with Claude…")
    classifier = LLMGenreResolver(settings.cache_dir / "genres-llm.json", settings.anthropic_api_key)
    payload = [
        (
            track.artists[0] if track.artists else "",
            track.title,
            hints.get(f"{(track.artists[0] if track.artists else '')}|{track.title}".lower(), ""),
        )
        for track in tracks
    ]
    try:
        classifier.classify(payload)
    except Exception as error:  # noqa: BLE001 - never let genre kill the run
        console.print(f"[yellow]Genre classification failed ({error}); keeping Deezer values.[/yellow]")
        return
    for track in tracks:
        primary = track.artists[0] if track.artists else ""
        classified = classifier.get(primary, track.title)
        if classified:
            track.genres = [classified]


def _build_plan(playlist: Optional[str], music_dir: Optional[Path]) -> list[dict]:
    resolved_dir = _resolve_music_dir(music_dir)
    tracks = _load_playlist(_resolve_playlist(playlist))
    files = collect_audio_files(resolved_dir)
    console.print(f"Local files in [bold]{resolved_dir}[/bold]: {len(files)}\n")
    if not files:
        raise SystemExit("No audio files found there.")
    rows = []
    for result in match_files(files, tracks):
        destination = target_path(result) if result.track else result.path
        rows.append(
            {
                "current": result.path.name,
                "proposed": destination.name,
                "artist": result.track.artist_display if result.track else "",
                "title": result.track.title if result.track else "",
                "album": result.track.album if result.track else "",
                "year": (result.track.release_date or "")[:4] if result.track else "",
                "genre": "; ".join(result.track.genres) if result.track else "",
                "artwork": result.track.artwork_url if result.track else "",
                "score": round(result.score, 1),
                "confidence": result.confidence,
                "_path": str(result.path),
                "_destination": str(destination),
            }
        )
    return rows


def _render(rows: list[dict]) -> None:
    table = Table(show_lines=False, header_style="bold")
    table.add_column("file", overflow="fold", max_width=34)
    table.add_column("title", overflow="fold", max_width=26)
    table.add_column("artist", overflow="fold", max_width=24)
    table.add_column("album", overflow="fold", max_width=20)
    table.add_column("genre", overflow="fold", max_width=14)
    table.add_column("art", justify="center", width=3)
    table.add_column("score", justify="right", width=5)
    for row in rows:
        style = CONFIDENCE_STYLE[row["confidence"]]
        if row["confidence"] == "unmatched":
            table.add_row(row["current"], "[red]— no match —[/red]", "", "", "", "", str(row["score"]))
            continue
        table.add_row(
            row["current"],
            f"[{style}]{row['title']}[/{style}]",
            row["artist"],
            row["album"] or "-",
            row["genre"] or "[dim]-[/dim]",
            "Y" if row["artwork"] else "-",
            str(row["score"]),
        )
    console.print(table)
    counts = {level: sum(1 for r in rows if r["confidence"] == level) for level in CONFIDENCE_STYLE}
    missing_genre = sum(1 for r in rows if r["confidence"] != "unmatched" and not r["genre"])
    console.print(
        f"\n[green]{counts['confident']} confident[/green]  "
        f"[yellow]{counts['review']} needs review[/yellow]  "
        f"[red]{counts['unmatched']} unmatched[/red]"
    )
    if missing_genre:
        console.print(f"[dim]{missing_genre} matched tracks have no genre — edit plans/plan.csv to set them.[/dim]")


@app.command()
def login(
    force: bool = typer.Option(False, "--force", help="Discard the cached token and re-authorise"),
) -> None:
    """Authorise with Spotify. Opens a browser once, then caches a refresh token."""
    settings.require_credentials()
    console.print(f"Redirect URI in use: [bold]{settings.spotify_redirect_uri}[/bold]")
    console.print("This exact URI must be saved under 'Redirect URIs' in your Spotify app settings.\n")
    get_user_token(
        settings.spotify_client_id,
        settings.spotify_client_secret,
        settings.spotify_redirect_uri,
        settings.token_cache_path,
        force=force,
    )
    console.print(f"[green]Authorised.[/green] Token cached at {settings.token_cache_path}")


@app.command()
def plan(
    targets: Optional[list[str]] = TARGETS_ARGUMENT,
    music_dir: Optional[Path] = MUSIC_DIR_OPTION,
    save: bool = typer.Option(True, help="Write the plan to plans/"),
) -> None:
    """Dry run. Shows every rename it would make. Changes nothing."""
    playlist, folder = _split_targets(targets, music_dir)
    rows = _build_plan(playlist, folder)
    _render(rows)
    if save:
        plans_dir = Path(__file__).resolve().parents[2] / "plans"
        plans_dir.mkdir(exist_ok=True)
        (plans_dir / "plan.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False))
        visible = [k for k in rows[0] if not k.startswith("_")]
        with (plans_dir / "plan.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=visible)
            writer.writeheader()
            writer.writerows({k: row[k] for k in visible} for row in rows)
        console.print(f"Plan written to {plans_dir}/plan.csv")


def _track_from_row(row: dict) -> SpotifyTrack:
    """Rebuild the track from the rendered plan row, so an edited plans/plan.csv still applies."""
    return SpotifyTrack(
        track_id="",
        title=row["title"],
        artists=[a.strip() for a in row["artist"].split(",") if a.strip()],
        primary_artist_id="",
        album=row["album"],
        release_date=row["year"],
        artwork_url=row["artwork"],
        genres=[g.strip() for g in row["genre"].split(";") if g.strip()],
    )


def _aiff_is_readable(path: Path) -> str:
    """Empty string when the tagged AIFF still parses; otherwise the reason it does not.

    write_tags has to splice an "ID3 " chunk into the FORM container. Getting that wrong
    produces a file that looks fine on disk and opens in nothing, so the source is not a
    candidate for deletion until the output has been reopened and re-probed.
    """
    try:
        AIFF(path)
    except Exception as error:  # noqa: BLE001 - any parse failure is a failure
        return f"tagged AIFF will not reopen ({error})"
    if probe_stream(path) is None:
        return "tagged AIFF no longer probes as audio"
    return ""


def _preflight_space(
    actionable_sources: list[Path], folder: Path, delete_source: bool, skip_backup: bool = False
) -> None:
    """Refuse to start a conversion that cannot fit, rather than half-fill the volume."""
    mp3s = [p for p in actionable_sources if p.suffix.lower() == ".mp3"]
    lossless = [p for p in actionable_sources if p.suffix.lower() != ".mp3"]
    needed = estimate_bytes(lossless, LOSSLESS_GROWTH_FACTOR)
    needed += estimate_bytes(mp3s, MP3_GROWTH_FACTOR)
    if delete_source and not skip_backup:
        # ensure_backup copies the entire folder before anything is removed, not just
        # the files this run touches, so sizing it off the actionable subset under-counts.
        needed += estimate_bytes([p for p in folder.rglob("*") if p.is_file()], 1.0)
    check_free_space(folder, needed)


FAILURE_LOG_NAME = "retag-failures.log"

#: Set for the duration of a run so every failure path can reach the same log.
_failure_log: Path | None = None
_failure_count = 0


def _fail(source: Path, reason: str) -> None:
    """Report a failure to the console and append it to the run's log.

    Failures used to exist only in terminal scrollback, so a run that skipped
    five files left no record of which, or why.
    """
    global _failure_count
    _failure_count += 1
    console.print(f"[red]FAILED[/red] {source.name}: {reason}")
    if _failure_log is None:
        return
    stamp = datetime.now().isoformat(timespec="seconds")
    with _failure_log.open("a", encoding="utf-8") as handle:
        handle.write(f"{stamp}\t{source}\t{reason}\n")


def _convert_one(
    source: Path,
    track: SpotifyTrack,
    artwork_path: Path | None,
    *,
    allow_mp3: bool,
    delete_source: bool,
    rename: bool,
) -> Path | None:
    """Convert, verify, tag, re-open and rename one file. Returns the AIFF, or None if skipped.

    KTD6: every early return here leaves the source exactly where it was. The library has no
    backup, so a mistake must cost disk, not music — the source is unlinked only once the
    conversion has been verified lossless AND the tagged output has been proved readable.
    """
    suffix = source.suffix.lower()
    if suffix == ".mp3" and not allow_mp3:
        console.print(
            f"[yellow]SKIPPED[/yellow] {source.name}: MP3 source, pass --allow-mp3 to convert"
        )
        return None
    # Skip on the suffix alone. Comparing `source.with_suffix(".aiff") == source`
    # is a string compare, so a case variant like "Vibe.AIFF" slipped through and
    # then resolved its own inode as the conversion output.
    if suffix in AIFF_SUFFIXES:
        console.print(f"[yellow]SKIPPED[/yellow] {source.name}: already AIFF")
        return None

    # Do NOT pass `source` as resolve_collision's same-file exemption. That
    # exemption means "a case-only rename onto itself is fine", which is true for
    # a rename and catastrophic for a conversion: it hands back the source's own
    # path as the output, so the file is overwritten and then unlinked.
    output = resolve_collision(source.with_suffix(".aiff"), None)
    if output.exists() and output.samefile(source):
        _fail(source, "output would overwrite the source")
        return None
    converted = convert_to_aiff(source, output)
    if not converted:
        output.unlink(missing_ok=True)
        _fail(source, f"ffmpeg could not convert it — {converted.error}")
        return None

    verdict = verify_lossless(source, output)
    if not verdict.ok:
        output.unlink(missing_ok=True)
        _fail(source, f"not lossless — {verdict.reason}")
        return None

    write_tags(output, track, artwork_path)

    problem = _aiff_is_readable(output)
    if problem:
        # The output stays for inspection; deleting it would hide a reproducible bug.
        _fail(source, problem)
        return None

    if rename:
        destination = target_path(MatchResult(output, track, 100.0, "confident"))
        destination = resolve_collision(destination, output)
        if destination != output:
            output.rename(destination)
            output = destination

    if delete_source:
        source.unlink()
    return output


def _record_paths(folder: Path, mappings: list[tuple[Path, Path]]) -> Path:
    """Append each source -> output pair so superseded Rekordbox entries can be identified."""
    path_map = folder / PATH_MAP_NAME
    with path_map.open("a", encoding="utf-8") as handle:
        for source, output in mappings:
            handle.write(f"{source}\t{output}\n")
    return path_map


@app.command()
def apply(
    targets: Optional[list[str]] = TARGETS_ARGUMENT,
    music_dir: Optional[Path] = MUSIC_DIR_OPTION,
    include_review: bool = typer.Option(False, help="Also apply the yellow 'review' band"),
    tags_only: bool = typer.Option(False, help="Write tags and artwork but do not rename"),
    dry: bool = typer.Option(False, "--dry", help="Preview the plan; write nothing."),
    skip_backup: bool = typer.Option(
        False, "--skip-backup", help="Don't copy the folder first. Only if you already have one."
    ),
    to_aiff: bool = typer.Option(False, "--to-aiff", help="Convert each file to AIFF first"),
    delete_source: bool = typer.Option(
        False,
        "--delete-source",
        help="With --to-aiff, remove the source once its AIFF is verified and readable",
    ),
    allow_mp3: bool = typer.Option(
        False, "--allow-mp3", help="With --to-aiff, also convert MP3 sources (they inflate ~4.8x)"
    ),
) -> None:
    """Apply the plan: embed artwork + metadata, then rename."""
    if delete_source and not to_aiff:
        raise SystemExit("--delete-source only means anything alongside --to-aiff.")
    playlist, folder = _split_targets(targets, music_dir)
    rows = _build_plan(playlist, folder)
    _render(rows)
    allowed = {"confident"} | ({"review"} if include_review else set())
    actionable = [row for row in rows if row["confidence"] in allowed]
    if dry:
        console.print(
            f"\n[dim]Dry run — {len(actionable)} of {len(rows)} files would be updated. "
            f"Nothing was written.[/dim]"
        )
        return
    if not actionable:
        raise SystemExit("Nothing to apply.")

    root = _resolve_music_dir(folder) if to_aiff else None
    if to_aiff and root is not None:
        convertible = [
            Path(row["_path"])
            for row in actionable
            if allow_mp3 or Path(row["_path"]).suffix.lower() != ".mp3"
        ]
        # Fail on a missing binary before copying gigabytes we would only discard.
        require_binaries()
        _preflight_space(convertible, root, delete_source, skip_backup)
        if delete_source and not skip_backup:
            existing = root.with_name(root.name + ".backup")
            if not existing.exists():
                size = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
                # copytree gives no progress, so without this the run looks hung
                # for minutes before the first "Applying" line appears.
                console.print(
                    f"Backing up {size / 1e9:.1f}GB to {existing} — this takes a few "
                    f"minutes and prints nothing while it runs…"
                )
            backup = ensure_backup(root)
            console.print(f"Backup of the sources: [bold]{backup}[/bold]")
        elif delete_source:
            console.print("[yellow]Skipping backup[/yellow] — you asked for --skip-backup.")

    global _failure_log, _failure_count
    _failure_log = (root or _resolve_music_dir(folder)) / FAILURE_LOG_NAME
    _failure_count = 0

    console.print(f"\nApplying {len(actionable)} of {len(rows)} files…")
    applied = 0
    mappings: list[tuple[Path, Path]] = []
    for row in actionable:
        source = Path(row["_path"])
        artwork_path = fetch_artwork(row["artwork"], settings.artwork_dir)
        track = _track_from_row(row)
        try:
            if to_aiff:
                output = _convert_one(
                    source,
                    track,
                    artwork_path,
                    allow_mp3=allow_mp3,
                    delete_source=delete_source,
                    rename=not tags_only,
                )
                if output is None:
                    continue
                # Append per file: the map is what identifies superseded Rekordbox
                # entries, and writing it only at the end loses it on interruption.
                if root is not None:
                    _record_paths(root, [(source, output)])
                mappings.append((source, output))
            else:
                write_tags(source, track, artwork_path)
                if not tags_only:
                    destination = resolve_collision(Path(row["_destination"]), source)
                    if destination != source:
                        source.rename(destination)
            applied += 1
        except Exception as error:  # noqa: BLE001 - report and keep going
            _fail(source, str(error))
    if mappings and root is not None:
        console.print(f"Path mapping appended to {root / PATH_MAP_NAME}")
    console.print(f"[green]Done: {applied} files updated.[/green]")
    if _failure_count:
        console.print(
            f"[red]{_failure_count} failed[/red] — reasons appended to {_failure_log}\n"
            f"[dim]Re-running is safe: the sources are untouched and no .aiff was left "
            f"behind for them.[/dim]"
        )


@app.command()
def split(
    config_path: Optional[Path] = typer.Option(
        None, "--config", "-c", help="Path to playlists.toml. Defaults to the repo root."
    ),
    music_dir: Optional[Path] = MUSIC_DIR_OPTION,
    dry: bool = typer.Option(False, "--dry", help="Preview every folder and copy; write nothing."),
    playlists_only: bool = typer.Option(
        False,
        "--playlists",
        help="Write one .m3u8 per vibe instead of copying files. No duplicate audio.",
    ),
) -> None:
    """Split the master playlist into sibling vibe folders, or into .m3u8 playlists."""
    settings.require_credentials()
    config = load_config(config_path) if config_path else load_config()
    # config.master.folder is a bare folder name, not a path: resolve it against
    # the library root (MUSIC_DIR's parent) so vibes land as its siblings.
    default_master = settings.music_dir.parent / config.master.folder
    master_dir = _resolve_music_dir(music_dir or default_master)

    with SpotifyClient(
        settings.spotify_client_id,
        settings.spotify_client_secret,
        settings.spotify_redirect_uri,
        settings.token_cache_path,
    ) as client:
        report = validate_against_spotify(config, client)
        master_tracks = [
            build_track(raw)
            for raw in client.playlist_tracks(config.master.playlist_id)
            if raw.get("id")
        ]

    for failure in report.failures:
        console.print(f"[red]Playlist did not resolve[/red]: {failure}")
    for violation in report.violations:
        console.print(f"[yellow]Not in master, cannot copy[/yellow]: {violation}")
    if report.failures:
        raise SystemExit("Fix the unresolvable playlists before splitting.")

    if playlists_only:
        match_map = build_match_map(master_dir, master_tracks)
        writes = write_vibe_playlists(
            selections_from_report(report),
            match_map,
            output_dir=master_dir.parent,
            dry_run=dry,
        )
        _render_playlists(writes, dry, master_dir)
        return

    evicted = [p for p in master_dir.iterdir() if p.is_file() and is_dataless(p)]
    if evicted and not dry:
        console.print(
            f"[yellow]{len(evicted)} of the files in {master_dir.name} are evicted to "
            f"iCloud[/yellow] and must download before they can be copied. Expect this to "
            f"be slow, and some to time out. Right-click the folder in Finder and choose "
            f'"Download Now", or move the library out of iCloud Drive.'
        )

    result = run_split(
        master_dir,
        master_tracks,
        selections_from_report(report),
        dry_run=dry,
    )
    _render_split(result, dry)


def _render_playlists(writes, dry: bool, master_dir: Path) -> None:
    table = Table(title="Rekordbox playlists" + (" (dry run)" if dry else ""))
    table.add_column("playlist")
    table.add_column("tracks", justify="right")
    table.add_column("not matched", justify="right")
    for write in writes:
        table.add_row(write.path.name, str(write.written), str(len(write.missing)))
    console.print(table)

    total = sum(w.written for w in writes)
    if dry:
        console.print(f"Dry run — {len(writes)} playlists, {total} entries. Nothing was written.")
        return
    console.print(
        f"Wrote {len(writes)} playlists ({total} entries) to {writes[0].path.parent}"
        if writes
        else "No vibes configured."
    )
    console.print(
        f"Every entry points at [bold]{master_dir}[/bold] — one copy per song, so importing "
        "these adds playlists without duplicating anything in your collection."
    )


def _render_split(result, dry: bool) -> None:
    """Render a SplitReport. The splitter returns data; rendering lives here."""
    table = Table(title="Vibe split" + (" (dry run)" if dry else ""))
    for column in ("folder", "copied", "unchanged", "missing", "orphans", "failed", "status"):
        table.add_column(column)
    for vibe in result.vibes:
        status = "[red]refused[/red]" if vibe.refused else (
            "[yellow]refreshed[/yellow]" if vibe.refreshed else "[green]ok[/green]"
        )
        table.add_row(
            vibe.folder, str(len(vibe.copied)), str(len(vibe.unchanged)), str(len(vibe.missing)),
            str(len(vibe.orphans)), str(len(vibe.failures)), status,
        )
    console.print(table)

    for vibe in result.vibes:
        if vibe.refusal:
            console.print(f"[red]Refused[/red] {vibe.refusal}")
        for failure in vibe.failures:
            console.print(f"[red]Could not copy[/red] {failure.source.name}: {failure.reason}")
        for orphan in vibe.orphans:
            console.print(f"[yellow]Orphan (left in place)[/yellow] {vibe.folder}/{orphan.name}")

    console.print(
        f"\n{result.copied_total} copied  "
        f"{len(result.master_only)} master-only  "
        f"{len(result.unripped)} unripped  "
        f"{len(result.owned_elsewhere)} owned elsewhere"
    )
    if result.report_path:
        verb = 'would be written to' if dry else 'written to'
        console.print(f'Unripped tracks {verb} {result.report_path}')
    if dry:
        console.print("[dim]Dry run — nothing was written.[/dim]")


GROW_STATE = settings.cache_dir / "grow-state.json"
GROW_DROPPED = settings.cache_dir / "grow-dropped.json"
GROW_CONFIG_OPTION = typer.Option(
    None, "--config", "-c", help="Path to growth.toml. Defaults to the repo root."
)


@app.command()
def grow(
    genre_key: str = typer.Argument(
        ..., metavar="GENRE", help="A genre key from growth.toml, e.g. dnb."
    ),
    since: str | None = typer.Option(
        None, "--since", help="Cutoff date, YYYY-MM-DD. Defaults to this genre's last run."
    ),
    dry: bool = typer.Option(False, "--dry", help="Sort and preview; change nothing on Spotify."),
    resort: bool = typer.Option(
        False, "--resort", help="Ignore the saved sort and ask Claude again."
    ),
    config_path: Path | None = GROW_CONFIG_OPTION,
) -> None:
    """Sort tracks added to a genre's source playlist into its vibe playlists on Spotify."""
    settings.require_credentials()
    config = growth.load_growth(config_path or settings.cache_dir.parent / "growth.toml")
    genre = config.genres.get(genre_key.lower())
    if genre is None:
        raise typer.BadParameter(f"Unknown genre. Choose from: {', '.join(config.genres)}")
    since = since or growth.last_runs(GROW_STATE).get(genre.key)
    if not since or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
        raise typer.BadParameter("Give a cutoff with --since YYYY-MM-DD.")

    with SpotifyClient(
        settings.spotify_client_id,
        settings.spotify_client_secret,
        settings.spotify_redirect_uri,
        settings.token_cache_path,
    ) as client:
        source_id = extract_playlist_id(genre.source)
        skip = growth.dropped(GROW_DROPPED, genre.key)
        tracks = [
            t for t in growth.new_tracks(client.playlist_entries(source_id), since)
            if t["id"] not in skip
        ]
        source_name = client.playlist_name(source_id)
        console.print(f"{source_name}: {len(tracks)} tracks added since {since}")
        if not tracks:
            return

        sort_path = settings.cache_dir.parent / "plans" / f"grow-{genre.key}.json"
        track_ids = [t["id"] for t in tracks]
        sorted_tracks = None if resort else growth.load_sort(sort_path, since, track_ids)
        if sorted_tracks is None:
            if not settings.anthropic_api_key:
                raise SystemExit("ANTHROPIC_API_KEY is not set in .env; it is needed to sort.")
            console.print(f"Sorting with {growth.MODEL}…")
            vibes = growth.classify(tracks, genre, settings.anthropic_api_key)
            sorted_tracks = [{**track, "vibes": v} for track, v in zip(tracks, vibes, strict=True)]
            growth.save_sort(sort_path, genre, since, sorted_tracks)

        existing = client.my_playlists()
        targets = [growth.playlist_name(config.prefix, genre, v) for v in genre.vibes]
        if genre.all_playlist:
            targets.append(growth.playlist_name(config.prefix, genre, "All"))
        already_in = {
            name: {track["id"] for track in client.playlist_tracks(existing[name])}
            for name in targets
            if name in existing
        }
        plan = growth.plan_additions(sorted_tracks, genre, config.prefix, already_in)
        unsorted = [t for t in sorted_tracks if t.get("vibes") is None]
        _render_grow(plan, existing, sorted_tracks, unsorted)

        if dry:
            console.print(
                f"[dim]Dry run, nothing changed on Spotify. Edit {sort_path} to move or drop "
                "tracks (\"vibes\": [] drops one), then run without --dry.[/dim]"
            )
            return
        if unsorted:
            raise SystemExit(f"{len(unsorted)} tracks have no vibe. Fill them in {sort_path}.")

        for name, uris in plan.items():
            if not uris:
                continue
            playlist_id = existing.get(name) or client.create_playlist(name)
            client.add_to_playlist(playlist_id, uris)
        growth.record_dropped(
            GROW_DROPPED, genre.key, {t["id"] for t in sorted_tracks if t.get("vibes") == []}
        )
        growth.record_run(GROW_STATE, genre.key, datetime.now().strftime("%Y-%m-%d"))
        added = sum(len(uris) for uris in plan.values())
        console.print(f"[green]Added {added} entries.[/green] New playlists are private; "
                      "drag them into your Spotify folders.")


def _render_grow(plan: dict, existing: dict, sorted_tracks: list, unsorted: list) -> None:
    table = Table(title="Growth playlists")
    table.add_column("playlist")
    table.add_column("adding", justify="right")
    table.add_column("status")
    for name, uris in plan.items():
        table.add_row(name, str(len(uris)), "exists" if name in existing else "[green]new[/green]")
    console.print(table)
    for track in sorted_tracks:
        vibes = track.get("vibes")
        if vibes is None:
            label = "[red]unsorted[/red]"
        else:
            label = ", ".join(vibes) or "[dim]dropped[/dim]"
        console.print(f"  {track['artists']} - {track['title']}  [cyan]{label}[/cyan]")
    if unsorted:
        console.print(f"[red]{len(unsorted)} tracks could not be sorted.[/red]")


if __name__ == "__main__":
    app()
