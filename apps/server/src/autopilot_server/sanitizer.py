"""Reduces a person's problem description to words that are safe to send to the AI provider.

Removing known-bad text is not enough, because no pattern recognizes every name.
So only words from a reviewed list remain. The web app shows the result for
confirmation, and the egress gate checks it again before sending.
"""

import re
import unicodedata
from collections.abc import Iterable
from functools import cache
from importlib.resources import files

MAX_LENGTH = 300
REMOVED = "[removed]"
_EDGES = "\"'`()[]{}<>.,;:!?*_-"
_JOINERS = re.compile(r"[-/]")
# Short numbers only: "3 minutes", "100%", "8 gb". Longer ones may be roll or phone numbers.
_NUMBER = re.compile(r"\d{1,3}%?")


@cache
def vocabulary() -> frozenset[str]:
    lines = (files("autopilot_server") / "vocabulary.txt").read_text(encoding="utf-8").splitlines()
    return frozenset(w for line in lines if not line.startswith("#") for w in line.split())


def _known(word: str) -> bool:
    # A number joined to a word, as in "pc-07", may be a computer's name.
    return _NUMBER.fullmatch(word) is not None or all(
        part in vocabulary() for part in _JOINERS.split(word)
    )


def _clean_chunk(chunk: str) -> str:
    if chunk == REMOVED:
        return chunk
    core = chunk.strip(_EDGES)
    if not core:
        return ""
    if not _known(core):
        return REMOVED
    # Keep only the punctuation that ends a sentence or clause.
    ending = chunk[len(chunk.rstrip(_EDGES)) :][:1]
    return core + (ending if ending in {".", ",", "?", "!"} else "")


def sanitize(text: str, names: Iterable[str] = ()) -> str:
    """Return what may be sent. Cleaning the result again never changes it."""
    text = unicodedata.normalize("NFKC", text).replace("\u2019", "'").casefold()
    known = {unicodedata.normalize("NFKC", name).casefold().strip() for name in names}
    # Longest first, so "lab 2 east" is not cut down to "east".
    if patterns := [re.escape(n) for n in sorted(known, key=len, reverse=True) if len(n) >= 2]:
        text = re.sub(rf"(?<!\w)(?:{'|'.join(patterns)})(?!\w)", f" {REMOVED} ", text)
    words: list[str] = []
    for chunk in text.split():
        word = _clean_chunk(chunk)
        if word and not (word == REMOVED and words and words[-1] == REMOVED):
            words.append(word)
    while len(" ".join(words)) > MAX_LENGTH:
        words.pop()
    return " ".join(words) if any(w != REMOVED for w in words) else ""
