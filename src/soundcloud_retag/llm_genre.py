"""Genre classification with a small Claude model.

Spotify no longer exposes genres, and Deezer's taxonomy is useless for this
library — it labelled 23 UK garage / bass tracks "Alternative; Indie Rock".

So we classify instead of look up, constrained to the vocabulary the user
already organises by (their own folder names), so the genre tag lines up with
their existing crates rather than inventing a parallel taxonomy.
"""

import json
from pathlib import Path

MODEL = "claude-haiku-4-5-20251001"
BATCH_SIZE = 25

# Derived from the folder structure in the DRmare library, with the
# mood qualifiers (Heavy / Sweet / Medium / Light) stripped off.
VOCABULARY = [
    "Liquid DnB",
    "Jump Up DnB",
    "Jungle",
    "Dancefloor DnB",
    "Filth DnB",
    "140 DnB",
    "Drum & Bass",
    "UK Garage",
    "Speed Garage",
    "Bassline",
    "Grime",
    "3 Step",
    "Breaks",
    "Breakcore",
    "Amapiano",
    "Afrobeats",
    "Afro House",
    "Reggaeton",
    "Deep House",
    "Tech House",
    "Bass House",
    "Disco",
    "Funk",
    "R&B",
    "Hip Hop",
    "Dubstep",
    "Trance",
    "Techno",
]

SYSTEM_PROMPT = f"""You classify dance and electronic music tracks by genre for a DJ's Rekordbox library.

Choose the single best genre for each track from this list:
{", ".join(VOCABULARY)}

Rules:
- Return exactly one genre per track, taken verbatim from the list.
- Judge every track on its own musical style. Do NOT assume anything about the
  overall mix of the playlist, and do not let neighbouring tracks influence you.
- Drum & bass subgenres (Liquid DnB, Jump Up DnB, Jungle, Dancefloor DnB, Filth
  DnB, 140 DnB, Drum & Bass) apply ONLY to tracks that genuinely are drum & bass:
  roughly 170-175 BPM, built on a fast breakbeat. Never use a DnB label as a
  default or a catch-all. Most UK dance music is not drum & bass.
- Likewise do not over-apply Tech House. Reserve it for genuine tech house, not
  as a general bucket for four-to-the-floor tracks.
- A great deal of contemporary UK dance music is UK garage, bassline, speed
  garage or bass house — around 130-140 BPM with a shuffled or two-step groove.
  Prefer those labels when the track fits, rather than reaching for DnB.
- Never answer "Alternative", "Indie Rock", "Rock", "Pop" or "Dance" — none are
  in the list and none are useful to a DJ.
- If genuinely unsure, pick the closest list entry rather than inventing one.
- A hint from another database may be supplied. It is frequently wrong. Treat it
  as weak evidence only and override it freely.

Respond with JSON only: {{"genres": ["<genre for track 1>", "<genre for track 2>", ...]}}
with exactly one entry per track, in the order given."""


class LLMGenreResolver:
    """Classifies genres in batches, caching by artist+title."""

    def __init__(self, cache_path: Path, api_key: str) -> None:
        self._cache_path = cache_path
        self._api_key = api_key
        self._cache: dict[str, str] = {}
        if cache_path.exists():
            try:
                self._cache = json.loads(cache_path.read_text())
            except json.JSONDecodeError:
                self._cache = {}

    @staticmethod
    def _key(artist: str, title: str) -> str:
        return f"{artist}|{title}".lower()

    def save(self) -> None:
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._cache_path.write_text(json.dumps(self._cache, indent=1, ensure_ascii=False))

    def classify(self, tracks: list[tuple[str, str, str]]) -> dict[str, str]:
        """tracks: (artist, title, hint). Returns {cache_key: genre}."""
        from anthropic import Anthropic

        pending = [t for t in tracks if self._key(t[0], t[1]) not in self._cache]
        if not pending:
            return dict(self._cache)

        client = Anthropic(api_key=self._api_key)
        for start in range(0, len(pending), BATCH_SIZE):
            batch = pending[start : start + BATCH_SIZE]
            listing = "\n".join(
                f"{index + 1}. {artist} - {title}" + (f"   [hint: {hint}]" if hint else "")
                for index, (artist, title, hint) in enumerate(batch)
            )
            message = client.messages.create(
                model=MODEL,
                max_tokens=2000,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": f"Classify these {len(batch)} tracks:\n\n{listing}"}],
            )
            text = "".join(block.text for block in message.content if block.type == "text").strip()
            if text.startswith("```"):
                text = text.split("```")[1].removeprefix("json").strip()
            try:
                genres = json.loads(text).get("genres", [])
            except json.JSONDecodeError:
                genres = []
            for (artist, title, _hint), genre in zip(batch, genres):
                if isinstance(genre, str) and genre.strip():
                    self._cache[self._key(artist, title)] = genre.strip()
        self.save()
        return dict(self._cache)

    def get(self, artist: str, title: str) -> str:
        return self._cache.get(self._key(artist, title), "")
