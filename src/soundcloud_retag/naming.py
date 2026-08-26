"""Filename parsing and sanitisation for DRmare-style rips."""

import re
import unicodedata

AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".aiff", ".aif", ".m4a"}

# DRmare replaces characters that are illegal in a filename with "_".
SANITISED_TO_ORIGINAL = {"w_": "w/", " _ ": " : "}

ILLEGAL_IN_FILENAME = re.compile(r'[/\\:*?"<>|\x00-\x1f]')
REPEATED_WHITESPACE = re.compile(r"\s+")
DUPLICATE_SUFFIX = re.compile(r"\((\d+)\)$")


def fold_decorative_unicode(text: str) -> str:
    """Turn styled Unicode (𝗰𝗹𝗶𝗽𝗽, 𝑩𝑬𝗖𝗞𝗜𝗡𝗚) back into plain ASCII letters.

    NFKC maps the Mathematical Alphanumeric Symbols block onto normal letters.
    Those uploads also tend to space every character out, so collapse that too.
    """
    folded = unicodedata.normalize("NFKC", text)
    if re.fullmatch(r"(?:\S\s){2,}\S", folded.strip()):
        folded = folded.replace(" ", "")
    return folded


def sanitise_for_filename(text: str) -> str:
    cleaned = ILLEGAL_IN_FILENAME.sub("", unicodedata.normalize("NFC", text))
    cleaned = REPEATED_WHITESPACE.sub(" ", cleaned).strip().strip(".")
    return cleaned


def split_uploader_and_title(stem: str) -> tuple[str, str]:
    """DRmare writes `<uploader>_<title>`. Split on the first underscore only."""
    uploader, separator, title = stem.partition("_")
    if not separator:
        return "", stem
    return fold_decorative_unicode(uploader).strip(), title.strip()


def strip_duplicate_suffix(stem: str) -> str:
    return DUPLICATE_SUFFIX.sub("", stem).strip()


def normalise_for_matching(text: str) -> str:
    """Aggressively flatten a string so two spellings of one track collide."""
    flattened = fold_decorative_unicode(text).lower()
    flattened = unicodedata.normalize("NFKD", flattened)
    flattened = "".join(c for c in flattened if not unicodedata.combining(c))
    for sanitised, original in SANITISED_TO_ORIGINAL.items():
        flattened = flattened.replace(sanitised, original)
    flattened = re.sub(r"\b(feat|ft|featuring|with|w)\b\.?", " ", flattened)
    flattened = re.sub(r"[^a-z0-9]+", " ", flattened)
    return REPEATED_WHITESPACE.sub(" ", flattened).strip()


def build_filename(artist: str, title: str, extension: str) -> str:
    artist_part = sanitise_for_filename(artist)
    title_part = sanitise_for_filename(title)
    stem = f"{artist_part} - {title_part}" if artist_part else title_part
    return f"{stem}{extension}"
