"""Text -> unit vector, for the semantic cache.

HashingEmbedder (default) needs no model, network or extra package: signed feature hashing of
word unigrams, word bigrams and character trigrams. It catches rephrasings that share most of
their words ("what's your refund policy" / "What is the refund policy?"). It does NOT understand
synonyms; use the OpenAI embedder for that (costs one embeddings call per cache lookup).
"""
import hashlib
import math
import re
import unicodedata

import httpx

from ..providers.base import raise_for_status, transport_error

_WORD = re.compile(r"\w+", re.UNICODE)
# Contractions are expanded so "what's" and "what is" produce the same features.
_CONTRACTIONS = {"what's": "what is", "it's": "it is", "that's": "that is", "where's": "where is",
                 "how's": "how is", "who's": "who is", "there's": "there is", "i'm": "i am",
                 "can't": "can not", "cannot": "can not", "won't": "will not", "don't": "do not",
                 "doesn't": "does not", "didn't": "did not", "isn't": "is not", "aren't": "are not",
                 "i've": "i have", "you're": "you are", "we're": "we are", "they're": "they are",
                 "i'd": "i would", "i'll": "i will", "let's": "let us"}
# Very common words carry little meaning; they get a small weight instead of being dropped,
# so negations and short questions still register.
_STOP = {"a", "an", "the", "is", "are", "am", "was", "were", "be", "to", "of", "and", "or", "in", "on", "for",
         "at", "by", "with", "my", "your", "our", "me", "i", "you", "we", "it", "this", "that", "please", "pls",
         "can", "could", "would", "will", "do", "does", "tell", "about", "hi", "hello", "hey"}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    text = re.sub(r"[a-z]+'[a-z]+", lambda m: _CONTRACTIONS.get(m.group(0), m.group(0).replace("'", "")), text)
    return " ".join(text.split())


def _bucket(feature: str, dim: int) -> tuple[int, float]:
    h = hashlib.blake2b(feature.encode(), digest_size=8).digest()
    n = int.from_bytes(h, "little")
    return n % dim, (1.0 if (n >> 63) & 1 else -1.0)


class HashingEmbedder:
    name = "hashing"

    def __init__(self, dim: int = 384):
        if dim < 32:
            raise ValueError("embedding dim must be >= 32")
        self.dim = dim

    def embed_sync(self, text: str) -> list[float]:
        words = _WORD.findall(normalize(text))
        feats: dict[str, float] = {}

        def add(f: str, w: float) -> None:
            feats[f] = feats.get(f, 0.0) + w

        content = [w for w in words if w not in _STOP] or words
        for a, b in zip(content, content[1:]):       # bigrams over content words: word order matters
            add(f"b:{a}_{b}", 1.0)
        for w in words:
            weight = 0.3 if w in _STOP else 1.0
            add("w:" + w, 2.0 * weight)
            padded = f"<{w}>"
            for j in range(len(padded) - 2):
                add("c:" + padded[j:j + 3], 0.5 * weight)
        vec = [0.0] * self.dim
        for f, w in feats.items():
            idx, sign = _bucket(f, self.dim)
            vec[idx] += sign * math.sqrt(w)
        norm = math.sqrt(sum(x * x for x in vec))
        return [x / norm for x in vec] if norm else vec

    async def embed(self, text: str) -> list[float]:
        return self.embed_sync(text)


class OpenAIEmbedder:
    """OpenAI embeddings endpoint. `dimensions` shortens text-embedding-3-* vectors to `dim`."""
    name = "openai"

    def __init__(self, client: httpx.AsyncClient, api_key: str, base_url: str, model: str, dim: int):
        self.client, self.api_key, self.base_url, self.model, self.dim = client, api_key, base_url.rstrip("/"), model, dim

    async def embed(self, text: str) -> list[float]:
        try:
            resp = await self.client.post(f"{self.base_url}/embeddings",
                                          headers={"Authorization": f"Bearer {self.api_key}"},
                                          json={"model": self.model, "input": text[:8000], "dimensions": self.dim})
        except httpx.HTTPError as e:
            raise transport_error("openai-embeddings", e) from e
        await raise_for_status("openai-embeddings", resp)
        vec = resp.json()["data"][0]["embedding"]
        if len(vec) != self.dim:
            raise ValueError(f"embedding has {len(vec)} dims, expected {self.dim}")
        norm = math.sqrt(sum(x * x for x in vec))
        return [x / norm for x in vec] if norm else vec


def cosine(a: list[float], b: list[float]) -> float:
    """Both vectors are unit length, so the dot product is the cosine similarity."""
    return sum(x * y for x, y in zip(a, b))