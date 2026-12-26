"""Blocked-topics policy.

Checks user/system text (after PII redaction) against each blocked topic and its related terms
(topic_lexicon.py). Hardened against cheap bypasses:
  * Unicode NFKC + case folding
  * leetspeak / symbol substitution (g@mbl1ng -> gambling)
  * spaced or punctuated letters (g.a.m.b.l.i.n.g / g a m b l i n g) for terms of 5+ letters
  * plural / -ing forms via word-boundary regex
Matching is whole-word, so "alphabet" does not trigger "bet". This is a fast deterministic layer;
an embedding or LLM classifier can be added behind it for paraphrases.
"""
import re
import unicodedata
from functools import lru_cache

from .topic_lexicon import LEXICON

LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})


def _normalise(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _text(messages: list[dict]) -> str:
    parts = []
    for m in messages:
        if m.get("role") in ("user", "system", "developer"):
            c = m.get("content")
            if isinstance(c, str):
                parts.append(c)
            elif isinstance(c, list):
                parts += [p.get("text", "") for p in c if isinstance(p, dict) and isinstance(p.get("text"), str)]
    return _normalise(" ".join(parts))


@lru_cache(maxsize=1024)
def _terms(topic: str) -> tuple[str, ...]:
    key = _normalise(topic).strip().replace(" ", "_")
    terms = {_normalise(topic).replace("_", " ").strip(), *LEXICON.get(key, [])}
    return tuple(sorted(t for t in terms if t))


@lru_cache(maxsize=4096)
def _rx(term: str) -> re.Pattern:
    words = [re.escape(w) for w in term.split()]
    body = r"\s+".join(words)
    if term.isascii():
        return re.compile(rf"(?<![a-z0-9]){body}(?:s|es|ing)?(?![a-z0-9])")
    return re.compile(body)          # non-Latin scripts: no reliable \b; substring match


def _squash(text: str) -> str:
    """'g a m b l i n g' / 'g.a.m.b.l.i.n.g' -> 'gambling' (only runs of single letters)."""
    return re.sub(r"\b(?:[a-z][\s.\-_*]+){3,}[a-z]\b", lambda m: re.sub(r"[\s.\-_*]+", "", m.group()), text)


def find_blocked_topic(messages: list[dict], blocked: list[str]) -> str | None:
    if not blocked:
        return None
    raw = _text(messages)
    variants = {raw, raw.translate(LEET)}
    variants |= {_squash(v) for v in list(variants)}
    for topic in blocked:
        for term in _terms(topic):
            rx = _rx(term)
            if any(rx.search(v) for v in variants):
                return topic
    return None