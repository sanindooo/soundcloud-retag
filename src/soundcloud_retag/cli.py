"""CLI: preview the rename/retag plan, then apply it."""

import csv
import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from .auth import get_user_token
from .config import settings
from .matching import SpotifyTrack, build_track, collect_audio_files, match_files
from .spotify import SpotifyClient, extract_playlist_id
from .tagger import fetch_artwork, resolve_collision, target_path, write_tags

app = typer.Typer(add_completion=False, help=__doc__)
console = Console()

CONFIDENCE_STYLE = {"confident": "green", "review": "yellow", "unmatched": "red"}

PLAYLIST_ARGUMENT = typer.Argument(
    None,
    metavar="[PLAYLIST]",
    help="Spotify playlist share link, spotify: URI, or bare ID. "
    "Falls back to SPOTIFY_PLAYLIST_URL in .env, then prompts.",
)
MUSIC_DIR_OPTION = typer.Option(
    None,
    "--music-dir",
    "-d",
    help="Folder of audio files to process. Defaults to MUSIC_DIR in .env.",
)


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
        genres_by_artist = client.artist_genres([t.primary_artist_id for t in tracks])
    for track in tracks:
        track.genres = genres_by_artist.get(track.primary_artist_id, [])
    return tracks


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
    table.add_column("current", overflow="fold", max_width=44)
    table.add_column("proposed", overflow="fold", max_width=50)
    table.add_column("genre", overflow="fold", max_width=22)
    table.add_column("art", justify="center", width=3)
    table.add_column("score", justify="right", width=5)
    for row in rows:
        style = CONFIDENCE_STYLE[row["confidence"]]
        proposed = (
            "[red]— no match —[/red]"
            if row["confidence"] == "unmatched"
            else f"[{style}]{row['proposed']}[/{style}]"
        )
        table.add_row(
            row["current"], proposed, row["genre"] or "-", "Y" if row["artwork"] else "-", str(row["score"])
        )
    console.print(table)
    counts = {level: sum(1 for r in rows if r["confidence"] == level) for level in CONFIDENCE_STYLE}
    console.print(
        f"\n[green]{counts['confident']} confident[/green]  "
        f"[yellow]{counts['review']} needs review[/yellow]  "
        f"[red]{counts['unmatched']} unmatched[/red]"
    )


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
    playlist: Optional[str] = PLAYLIST_ARGUMENT,
    music_dir: Optional[Path] = MUSIC_DIR_OPTION,
    save: bool = typer.Option(True, help="Write the plan to plans/"),
) -> None:
    """Dry run. Shows every rename it would make. Changes nothing."""
    rows = _build_plan(playlist, music_dir)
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
    playlist: Optional[str] = PLAYLIST_ARGUMENT,
    music_dir: Optional[Path] = MUSIC_DIR_OPTION,
    include_review: bool = typer.Option(False, help="Also apply the yellow 'review' band"),
    tags_only: bool = typer.Option(False, help="Write tags and artwork but do not rename"),
) -> None:
    """Apply the plan: embed artwork + metadata, then rename."""
    rows = _build_plan(playlist, music_dir)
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
            album="",
            release_date="",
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
