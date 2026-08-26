"""CLI: preview the rename/retag plan, then apply it."""

import csv
import json
from pathlib import Path
import re
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from .auth import get_user_token
from .config import settings
from .genre import GenreResolver
from .llm_genre import LLMGenreResolver
from .matching import SpotifyTrack, build_track, collect_audio_files, match_files
from .spotify import SpotifyClient, extract_playlist_id
from .tagger import fetch_artwork, resolve_collision, target_path, write_tags

app = typer.Typer(add_completion=False, help=__doc__)
console = Console()

CONFIDENCE_STYLE = {"confident": "green", "review": "yellow", "unmatched": "red"}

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


@app.command()
def apply(
    targets: Optional[list[str]] = TARGETS_ARGUMENT,
    music_dir: Optional[Path] = MUSIC_DIR_OPTION,
    include_review: bool = typer.Option(False, help="Also apply the yellow 'review' band"),
    tags_only: bool = typer.Option(False, help="Write tags and artwork but do not rename"),
) -> None:
    """Apply the plan: embed artwork + metadata, then rename."""
    playlist, folder = _split_targets(targets, music_dir)
    rows = _build_plan(playlist, folder)
    _render(rows)
    allowed = {"confident"} | ({"review"} if include_review else set())
    actionable = [row for row in rows if row["confidence"] in allowed]
    if not actionable:
        raise SystemExit("Nothing to apply.")
    console.print(f"\nApplying {len(actionable)} of {len(rows)} files…")
    applied = 0
    for row in actionable:
        source = Path(row["_path"])
        artwork_path = fetch_artwork(row["artwork"], settings.artwork_dir)
        track = SpotifyTrack(
            track_id="",
            title=row["title"],
            artists=[a.strip() for a in row["artist"].split(",") if a.strip()],
            primary_artist_id="",
            album=row["album"],
            release_date=row["year"],
            artwork_url=row["artwork"],
            genres=[g.strip() for g in row["genre"].split(";") if g.strip()],
        )
        try:
            write_tags(source, track, artwork_path)
            if not tags_only:
                destination = resolve_collision(Path(row["_destination"]), source)
                if destination != source:
                    source.rename(destination)
            applied += 1
        except Exception as error:  # noqa: BLE001 - report and keep going
            console.print(f"[red]FAILED[/red] {source.name}: {error}")
    console.print(f"[green]Done: {applied} files updated.[/green]")


if __name__ == "__main__":
    app()
