"""CLI: preview the rename/retag plan, then apply it."""

import csv
import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from .config import settings
from .matching import build_track, collect_audio_files, match_files
from .spotify import SpotifyClient, extract_playlist_id
from .tagger import fetch_artwork, resolve_collision, target_path, write_tags

app = typer.Typer(add_completion=False, help=__doc__)
console = Console()

CONFIDENCE_STYLE = {"confident": "green", "review": "yellow", "unmatched": "red"}


def _load_playlist() -> list:
    settings.require_credentials()
    if not settings.spotify_playlist_url:
        raise SystemExit("Set SPOTIFY_PLAYLIST_URL in .env")
    playlist_id = extract_playlist_id(settings.spotify_playlist_url)
    with SpotifyClient(settings.spotify_client_id, settings.spotify_client_secret) as client:
        name = client.playlist_name(playlist_id)
        raw_tracks = client.playlist_tracks(playlist_id)
        console.print(f"Playlist [bold]{name}[/bold]: {len(raw_tracks)} tracks")
        tracks = [build_track(raw) for raw in raw_tracks]
        genres_by_artist = client.artist_genres([t.primary_artist_id for t in tracks])
    for track in tracks:
        track.genres = genres_by_artist.get(track.primary_artist_id, [])
    return tracks


def _build_plan() -> list[dict]:
    music_dir = settings.music_dir
    if not music_dir.is_dir():
        raise SystemExit(f"MUSIC_DIR does not exist: {music_dir}")
    tracks = _load_playlist()
    files = collect_audio_files(music_dir)
    console.print(f"Local files in [bold]{music_dir}[/bold]: {len(files)}\n")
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


@app.command()
def plan(save: bool = typer.Option(True, help="Write the plan to plans/plan.json and plan.csv")) -> None:
    """Dry run. Shows every rename it would make. Changes nothing."""
    rows = _build_plan()
    table = Table(show_lines=False, header_style="bold")
    table.add_column("current", overflow="fold", max_width=46)
    table.add_column("proposed", overflow="fold", max_width=52)
    table.add_column("genre", overflow="fold", max_width=22)
    table.add_column("art", justify="center", width=3)
    table.add_column("score", justify="right", width=5)
    for row in rows:
        style = CONFIDENCE_STYLE[row["confidence"]]
        table.add_row(
            row["current"],
            f"[{style}]{row['proposed']}[/{style}]" if row["confidence"] != "unmatched" else "[red]— no match —[/red]",
            row["genre"] or "-",
            "Y" if row["artwork"] else "-",
            str(row["score"]),
        )
    console.print(table)
    counts = {level: sum(1 for r in rows if r["confidence"] == level) for level in CONFIDENCE_STYLE}
    console.print(
        f"\n[green]{counts['confident']} confident[/green]  "
        f"[yellow]{counts['review']} needs review[/yellow]  "
        f"[red]{counts['unmatched']} unmatched[/red]"
    )
    if save:
        plans_dir = Path(__file__).resolve().parents[2] / "plans"
        plans_dir.mkdir(exist_ok=True)
        (plans_dir / "plan.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False))
        with (plans_dir / "plan.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=[k for k in rows[0] if not k.startswith("_")])
            writer.writeheader()
            writer.writerows({k: v for k, v in row.items() if not k.startswith("_")} for row in rows)
        console.print(f"Plan written to {plans_dir}/plan.csv — edit 'proposed' there if you want.")


@app.command()
def apply(
    include_review: bool = typer.Option(False, help="Also apply matches in the yellow 'review' band"),
    tags_only: bool = typer.Option(False, help="Write tags and artwork but do not rename files"),
) -> None:
    """Apply the plan: embed artwork + metadata, then rename."""
    rows = _build_plan()
    allowed = {"confident"} | ({"review"} if include_review else set())
    actionable = [row for row in rows if row["confidence"] in allowed]
    if not actionable:
        raise SystemExit("Nothing to apply.")
    console.print(f"Applying {len(actionable)} of {len(rows)} files…")
    applied = 0
    for row in actionable:
        source = Path(row["_path"])
        artwork_path = fetch_artwork(row["artwork"], settings.artwork_dir)
        try:
            from .matching import SpotifyTrack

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
