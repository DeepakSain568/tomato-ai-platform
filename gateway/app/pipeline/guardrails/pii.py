"""PII redaction: Indian phone numbers, email, Aadhaar, PAN.

Applied to every message (user, system, assistant, tool results, tool-call arguments) BEFORE the
request reaches a provider, the cache or a trace. Values become typed, numbered placeholders
([PHONE_1], [EMAIL_1], ...) so the model can still refer to "the customer's phone" consistently;
the same value always maps to the same placeholder within a request.

Hindi / other Indic text: digits in any script (e.g. Devanagari ९८७६५४३२१०) are normalised to ASCII
on a same-length shadow copy before matching, so offsets line up and the original text is replaced.
"""
import copy
import re
import unicodedata
from dataclasses import dataclass, field

# Order = priority when two matches cover the same span
PATTERNS: list[tuple[str, re.Pattern]] = [
    ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")),
    # PAN: 5 letters, 4 digits, 1 letter (case-insensitive; holder-type letter not enforced)
    ("PAN", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{5}[0-9]{4}[A-Za-z](?![A-Za-z0-9])")),
    # Indian mobile: optional +91 / 0091 / 91 / 0 prefix, 10 digits starting 6-9, common separators
    ("PHONE", re.compile(
        r"(?<![\d])(?:(?:\+|00)?91[\s-]?|0)?(?:[6-9]\d{4}[\s-]?\d{5}|[6-9]\d{2}[\s-]\d{3}[\s-]\d{4})(?!\d)")),
    # Aadhaar: 12 digits as 4-4-4 groups (any first digit), or contiguous starting 2-9
    ("AADHAAR", re.compile(r"(?<!\d)(?:\d{4}([\s-])\d{4}\1\d{4}|[2-9]\d{11})(?!\d)")),
]
PRIORITY = {name: i for i, (name, _) in enumerate(PATTERNS)}


def _shadow(text: str) -> str:
    """Same-length copy with every Unicode decimal digit mapped to ASCII 0-9."""
    if text.isascii():
        return text
    return "".join(str(unicodedata.decimal(ch)) if ch.isdecimal() and not ch.isascii() else ch for ch in text)


def _canonical(kind: str, value: str) -> str:
    if kind in ("PHONE", "AADHAAR"):
        digits = re.sub(r"\D", "", value)
        return digits[-10:] if kind == "PHONE" else digits
    return value.lower()


def find_pii(text: str) -> list[tuple[int, int, str]]:
    shadow = _shadow(text)
    found = [(m.start(), m.end(), kind) for kind, rx in PATTERNS for m in rx.finditer(shadow)]
    found.sort(key=lambda f: (f[0], -(f[1] - f[0]), PRIORITY[f[2]]))
    out, last_end = [], -1
    for start, end, kind in found:
        if start >= last_end:
            out.append((start, end, kind))
            last_end = end
    return out


@dataclass
class Redactor:
    """Per-request state: consistent placeholders + counts for traces/headers."""
    placeholders: dict[tuple[str, str], str] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    def text(self, text: str) -> str:
        if not text or not isinstance(text, str):
            return text
        spans = find_pii(text)
        if not spans:
            return text
        shadow = _shadow(text)
        parts, pos = [], 0
        for start, end, kind in spans:
            key = (kind, _canonical(kind, shadow[start:end]))
            if key not in self.placeholders:
                n = sum(1 for k in self.placeholders if k[0] == kind) + 1
                self.placeholders[key] = f"[{kind}_{n}]"
            self.counts[kind.lower()] = self.counts.get(kind.lower(), 0) + 1
            parts += [text[pos:start], self.placeholders[key]]
            pos = end
        parts.append(text[pos:])
        return "".join(parts)

    def content(self, content):
        if isinstance(content, str):
            return self.text(content)
        if isinstance(content, list):
            return [{**p, "text": self.text(p["text"])} if isinstance(p, dict) and isinstance(p.get("text"), str) else p
                    for p in content]
        return content

    def request(self, body: dict) -> dict:
        """Returns a redacted copy of the request; the original is left untouched."""
        out = dict(body)
        messages = []
        for m in body.get("messages", []):
            m = copy.deepcopy(m)
            if "content" in m:
                m["content"] = self.content(m["content"])
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                if isinstance(fn.get("arguments"), str):
                    fn["arguments"] = self.text(fn["arguments"])   # placeholders keep JSON valid
            messages.append(m)
        out["messages"] = messages
        return out

    @property
    def summary(self) -> str:
        return ",".join(f"{k}={v}" for k, v in sorted(self.counts.items()))


def redact_text(text: str) -> str:
    """Stateless helper for logs, error messages and trace previews."""
    return Redactor().text(text)