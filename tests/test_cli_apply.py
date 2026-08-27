"""`retag apply --to-aiff` end to end, with the failure paths carrying the weight.

KTD6: the library has no backup and the volume is near full, so every assertion about a
failed conversion is really an assertion that the *source* survived. A mistake must cost
disk, not music.
"""

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from soundcloud_retag import cli
from soundcloud_retag.convert import VerifyResult

runner = CliRunner()


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, capture_output=True)


def _sine(path: Path, *encode_args: str) -> Path:
    """One second of 440Hz — real audio, cheap enough to regenerate per test."""
    _ffmpeg("-f", "lavfi", "-i", "sine=f=440:d=1", "-ar", "48000", *encode_args, str(path))
    return path


def _wav(directory: Path, name: str) -> Path:
    return _sine(directory / name, "-c:a", "pcm_s16le")


def _mp3(directory: Path, name: str) -> Path:
    return _sine(directory / name, "-c:a", "libmp3lame", "-b:a", "192k")


def _row(source: Path, title: str, confidence: str = "confident") -> dict:
    """One `_build_plan` row, shaped exactly as the real planner emits it."""
    return {
        "current": source.name,
        "proposed": f"{title}{source.suffix}",
        "artist": "Aphex Twin" if confidence != "unmatched" else "",
        "title": title if confidence != "unmatched" else "",
        "album": "Selected Ambient Works" if confidence != "unmatched" else "",
        "year": "1992" if confidence != "unmatched" else "",
        "genre": "Ambient" if confidence != "unmatched" else "",
        "artwork": "",
        "score": 95.0 if confidence == "confident" else 72.0,
        "confidence": confidence,
        "_path": str(source),
        "_destination": str(source.with_name(f"{title}{source.suffix}")),
    }


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Artwork is the only outbound call left in `apply` once the plan is faked."""
    monkeypatch.setattr(cli, "fetch_artwork", lambda url, directory: None)


def _plan(monkeypatch: pytest.MonkeyPatch, rows: list[dict]) -> None:
    monkeypatch.setattr(cli, "_build_plan", lambda playlist, music_dir: rows)


def _run(folder: Path, *flags: str):
    return runner.invoke(cli.app, ["apply", str(folder), *flags])


def test_confident_match_converts_tags_and_renames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _wav(tmp_path, "uploader_some track.wav")
    _plan(monkeypatch, [_row(source, "Xtal")])

    result = _run(tmp_path, "--to-aiff")

    assert result.exit_code == 0, result.output
    output = tmp_path / "Xtal.aiff"
    assert output.exists()

    from mutagen.aiff import AIFF

    tags = AIFF(output).tags
    assert tags["TIT2"].text == ["Xtal"]
    assert tags["TPE1"].text == ["Aphex Twin"]


def test_verification_failure_keeps_source_and_removes_partial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _wav(tmp_path, "bad.wav")
    _plan(monkeypatch, [_row(source, "Bad")])
    monkeypatch.setattr(
        cli, "verify_lossless", lambda src, out: VerifyResult(False, "PCM hash mismatch")
    )

    result = _run(tmp_path, "--to-aiff")

    assert source.exists()
    assert list(tmp_path.glob("*.aiff")) == []
    assert "bad.wav" in result.output
    assert "FAILED" in result.output


def test_tag_write_failure_keeps_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _wav(tmp_path, "tagfail.wav")
    _plan(monkeypatch, [_row(source, "Tagfail")])

    def _boom(path: Path, track, artwork_path) -> None:
        raise OSError("tag write exploded")

    monkeypatch.setattr(cli, "write_tags", _boom)

    result = _run(tmp_path, "--to-aiff")

    assert source.exists()
    assert "tagfail.wav" in result.output
    assert "FAILED" in result.output


def test_source_is_kept_unless_delete_source_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _wav(tmp_path, "keep.wav")
    _plan(monkeypatch, [_row(source, "Keep")])

    result = _run(tmp_path, "--to-aiff")

    assert result.exit_code == 0, result.output
    assert source.exists()
    assert (tmp_path / "Keep.aiff").exists()


def test_delete_source_removes_only_verified_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = _wav(tmp_path, "good.wav")
    bad = _wav(tmp_path, "bad.wav")
    _plan(monkeypatch, [_row(good, "Good"), _row(bad, "Bad")])

    real_verify = cli.verify_lossless

    def _verify(source: Path, output: Path) -> VerifyResult:
        if source.name == "bad.wav":
            return VerifyResult(False, "PCM hash mismatch")
        return real_verify(source, output)

    monkeypatch.setattr(cli, "verify_lossless", _verify)

    result = _run(tmp_path, "--to-aiff", "--delete-source")

    assert result.exit_code == 0, result.output
    assert not good.exists()
    assert (tmp_path / "Good.aiff").exists()
    assert bad.exists()
    assert not (tmp_path / "Bad.aiff").exists()


def test_delete_source_takes_a_backup_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "library"
    folder.mkdir()
    source = _wav(folder, "backed.wav")
    _plan(monkeypatch, [_row(source, "Backed")])

    result = _run(folder, "--to-aiff", "--delete-source")

    assert result.exit_code == 0, result.output
    backup = tmp_path / "library.backup"
    assert (backup / "backed.wav").exists()


def test_mp3_is_skipped_without_allow_mp3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _mp3(tmp_path, "lossy.mp3")
    _plan(monkeypatch, [_row(source, "Lossy")])

    result = _run(tmp_path, "--to-aiff")

    assert source.exists()
    assert list(tmp_path.glob("*.aiff")) == []
    assert "lossy.mp3" in result.output
    assert "--allow-mp3" in result.output


def test_mp3_is_converted_with_allow_mp3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _mp3(tmp_path, "lossy.mp3")
    _plan(monkeypatch, [_row(source, "Lossy")])

    result = _run(tmp_path, "--to-aiff", "--allow-mp3")

    assert result.exit_code == 0, result.output
    assert (tmp_path / "Lossy.aiff").exists()
    assert source.exists()


def test_path_mapping_has_one_line_per_converted_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _wav(tmp_path, "one.wav")
    second = _wav(tmp_path, "two.wav")
    skipped = _mp3(tmp_path, "three.mp3")
    _plan(monkeypatch, [_row(first, "One"), _row(second, "Two"), _row(skipped, "Three")])

    result = _run(tmp_path, "--to-aiff")

    assert result.exit_code == 0, result.output
    lines = (tmp_path / ".retag-paths.tsv").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    mapping = dict(line.split("\t") for line in lines)
    assert mapping[str(first)] == str(tmp_path / "One.aiff")
    assert mapping[str(second)] == str(tmp_path / "Two.aiff")


def test_review_and_unmatched_rows_are_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    confident = _wav(tmp_path, "sure.wav")
    review = _wav(tmp_path, "maybe.wav")
    unmatched = _wav(tmp_path, "nope.wav")
    _plan(
        monkeypatch,
        [
            _row(confident, "Sure"),
            _row(review, "Maybe", confidence="review"),
            _row(unmatched, "", confidence="unmatched"),
        ],
    )

    result = _run(tmp_path, "--to-aiff")

    assert result.exit_code == 0, result.output
    assert (tmp_path / "Sure.aiff").exists()
    assert review.exists()
    assert unmatched.exists()
    assert not (tmp_path / "Maybe.aiff").exists()
    assert sorted(p.name for p in tmp_path.glob("*.aiff")) == ["Sure.aiff"]


def test_default_apply_still_tags_in_place_without_converting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression guard: the pre-AIFF behaviour is untouched when --to-aiff is absent."""
    source = _wav(tmp_path, "uploader_raw name.wav")
    _plan(monkeypatch, [_row(source, "Windowlicker")])

    result = _run(tmp_path)

    assert result.exit_code == 0, result.output
    assert list(tmp_path.glob("*.aiff")) == []
    assert not (tmp_path / ".retag-paths.tsv").exists()

    from mutagen.wave import WAVE

    renamed = tmp_path / "Windowlicker.wav"
    assert renamed.exists()
    assert not source.exists()
    assert WAVE(renamed).tags["TIT2"].text == ["Windowlicker"]


def test_delete_source_without_to_aiff_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--delete-source is meaningless on its own, and silently ignoring it is how music dies."""
    source = _wav(tmp_path, "guard.wav")
    _plan(monkeypatch, [_row(source, "Guard")])

    result = _run(tmp_path, "--delete-source")

    assert result.exit_code != 0
    assert source.exists()


def test_unreadable_tagged_aiff_keeps_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The readability gate is half of what authorises deleting the user's only copy.

    verify_lossless proves the PCM survived the transcode; this proves the file
    still opens after tags were written. Without a test, hardcoding the check to
    pass left the whole suite green, so the gate could regress silently and take
    the source with it.
    """
    folder = tmp_path / "music"
    folder.mkdir()
    source = _wav(folder, "track.wav")
    _plan(monkeypatch, [_row(source, "Track")])
    monkeypatch.setattr(cli, "_aiff_is_readable", lambda path: "no longer probes as audio")

    result = _run(folder, "--to-aiff", "--delete-source")

    assert result.exit_code == 0
    assert source.exists(), "source must survive when the tagged AIFF is unreadable"
    # macOS is case-insensitive, so Path.exists() cannot tell "Track.aiff" from
    # the un-renamed "track.aiff". Compare the real directory listing instead.
    names = {entry.name for entry in folder.iterdir()}
    assert "Track.aiff" not in names, "unreadable output must not be renamed into place"
    assert "track.aiff" in names, "the failed output is kept for inspection, not deleted"


def test_case_variant_aiff_source_is_never_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source already in AIFF must be skipped whatever the extension's case.

    `source.with_suffix(".aiff") == source` is a string compare, so "Vibe.AIFF"
    slipped past the guard; resolve_collision then handed back the source's own
    inode as the conversion output, and --delete-source removed the only copy.
    Reproduced as a total loss before this guard existed.
    """
    folder = tmp_path / "music"
    folder.mkdir()
    source = _sine(folder / "Vibe.AIFF", "-c:a", "pcm_s16be")
    _plan(monkeypatch, [_row(source, "Vibe")])

    result = _run(folder, "--to-aiff", "--delete-source")

    assert result.exit_code == 0
    assert source.exists(), "an already-AIFF source must never be consumed"
    assert {p.name for p in folder.iterdir()} == {"Vibe.AIFF"}
