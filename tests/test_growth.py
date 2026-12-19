"""growth.py: the pure parts of `retag grow`.

Spotify and Claude are not called here. What matters is that a top-up never
re-adds a track a playlist already holds, that a dropped track goes nowhere,
and that a bad model reply surfaces as unsorted rather than being guessed.
"""

from pathlib import Path

import pytest

from soundcloud_retag import growth

UKG = growth.Genre(
    key="ukg",
    name="UKG",
    source="https://open.spotify.com/playlist/0Dxd1bH3q7zVGM3xYPsiIi",
    vibes={"Dancer": "bouncy", "Sweet": "soulful"},
    all_playlist=True,
)


def _entry(added_at: str, track_id: str, title: str = "Song") -> tuple[str, dict]:
    return added_at, {"id": track_id, "uri": f"spotify:track:{track_id}", "name": title,
                      "artists": [{"name": "Artist"}]}


def _sorted(track_id: str, vibes: list[str] | None) -> dict:
    return {"id": track_id, "uri": f"spotify:track:{track_id}", "vibes": vibes}


def test_new_tracks_keeps_cutoff_day_and_drops_repeats():
    entries = [
        _entry("2026-09-03T23:59:00Z", "old"),
        _entry("2026-09-04T00:00:01Z", "a"),
        _entry("2026-10-01T10:00:00Z", "b"),
        _entry("2026-10-02T10:00:00Z", "a"),
    ]
    picked = growth.new_tracks(entries, "2026-09-04")
    assert [t["id"] for t in picked] == ["a", "b"]
    assert picked[0]["artists"] == "Artist"


def test_plan_skips_tracks_already_in_a_playlist():
    plan = growth.plan_additions(
        [_sorted("a", ["Dancer"]), _sorted("b", ["Dancer", "Sweet"])],
        UKG,
        "DJ",
        already_in={"DJ UKG Dancer": {"a"}, "DJ UKG All": {"a"}},
    )
    assert plan == {
        "DJ UKG All": ["spotify:track:b"],
        "DJ UKG Dancer": ["spotify:track:b"],
        "DJ UKG Sweet": ["spotify:track:b"],
    }


def test_dropped_track_goes_nowhere_not_even_all():
    plan = growth.plan_additions([_sorted("a", [])], UKG, "DJ", already_in={})
    assert all(uris == [] for uris in plan.values())


def test_parse_vibes_marks_unusable_rows_unsorted():
    reply = '```json\n{"vibes": [["Sweet"], ["Made Up"], ["Dancer", "Sweet", "Dancer"]]}\n```'
    assert growth.parse_vibes(reply, 4, set(UKG.vibes)) == [
        ["Sweet"],
        None,
        ["Dancer", "Sweet"],
        None,
    ]


def test_saved_sort_is_reused_only_for_the_same_tracks(tmp_path: Path):
    path = tmp_path / "grow-ukg.json"
    growth.save_sort(path, UKG, "2026-09-04", [_sorted("a", ["Sweet"])])
    assert growth.load_sort(path, "2026-09-04", ["a"]) == [_sorted("a", ["Sweet"])]
    assert growth.load_sort(path, "2026-09-04", ["a", "b"]) is None
    assert growth.load_sort(path, "2026-09-05", ["a"]) is None


def test_load_growth_rejects_a_genre_without_vibes(tmp_path: Path):
    path = tmp_path / "growth.toml"
    path.write_text('[[genre]]\nkey = "ukg"\nsource = "x"\n')
    with pytest.raises(SystemExit):
        growth.load_growth(path)


def test_example_config_loads():
    example = Path(__file__).resolve().parents[1] / "growth.toml.example"
    config = growth.load_growth(example)
    assert config.prefix == "DJ"
    assert "Liquid Deep" in config.genres["dnb"].vibes


def test_dropped_tracks_are_remembered_per_genre(tmp_path: Path):
    path = tmp_path / "grow-dropped.json"
    growth.record_dropped(path, "ukg", {"a"})
    growth.record_dropped(path, "ukg", {"b"})
    assert growth.dropped(path, "ukg") == {"a", "b"}
    assert growth.dropped(path, "house") == set()


def test_classify_forces_a_structured_reply(monkeypatch):
    """The model wrapped its JSON in stray markup (seen 2026-12-19); a structured reply cannot."""
    import anthropic
    from types import SimpleNamespace

    calls = []

    class FakeMessages:
        def create(self, **kwargs):
            calls.append(kwargs)
            block = SimpleNamespace(type="text", text='{"vibes": [["Sweet"], ["Dancer"]]}')
            return SimpleNamespace(content=[block])

    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key: SimpleNamespace(messages=FakeMessages()))
    tracks = [{"artists": "A", "title": "One"}, {"artists": "B", "title": "Two"}]
    assert growth.classify(tracks, UKG, "key") == [["Sweet"], ["Dancer"]]
    assert calls[0]["output_config"]["format"]["type"] == "json_schema"
