"""Tiny deterministic text embeddings: feature hashing of word unigrams + bigrams (pure stdlib).

No model, no download. Good enough for "is this about the same thing" cosine comparisons.
"""

from __future__ import annotations

import hashlib
import math
import re
import sys
from array import array
from collections import Counter

DIM = 256

_TOKEN = re.compile(r"[a-z0-9][a-z0-9\-]*")
_STOP = frozenset(
    "a an and are as at be been but by can for from has have in into is it its of on or such that the their "
    "there these they this to was we were which will with our not also than then so if no do does using use "
    "used via can may might more most other some any each both between over under about".split()
)


def tokens(text: str) -> list[str]:
    return [w for w in _TOKEN.findall((text or "").lower()) if w not in _STOP and len(w) > 1]


def _hash(feature: str) -> int:
    return int.from_bytes(hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest(), "little")


def embed(text: str, dim: int = DIM) -> list[float]:
    """L2-normalised signed feature-hash vector (zero vector for empty text)."""
    toks = tokens(text)
    counts: Counter = Counter(toks)
    counts.update(f"{a} {b}" for a, b in zip(toks, toks[1:]))
    vec = [0.0] * dim
    for feat, tf in counts.items():
        h = _hash(feat)
        vec[h % dim] += (1.0 if (h >> 63) & 1 else -1.0) * (1.0 + math.log(tf))
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0:
        return vec
    return [x / norm for x in vec]


def pack(vec) -> bytes:
    """Little-endian float32 bytes."""
    a = array("f", vec)
    if sys.byteorder == "big":
        a.byteswap()
    return a.tobytes()


def unpack(blob: bytes) -> list[float]:
    a = array("f")
    a.frombytes(bytes(blob))
    if sys.byteorder == "big":
        a.byteswap()
    return list(a)


def cosine(a, b) -> float:
    n = min(len(a), len(b))
    dot = sum(a[i] * b[i] for i in range(n))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def centroid(vecs) -> list[float]:
    """L2-normalised mean of the vectors ([] for no vectors)."""
    vecs = list(vecs)
    if not vecs:
        return []
    dim = len(vecs[0])
    acc = [0.0] * dim
    for v in vecs:
        for i in range(min(dim, len(v))):
            acc[i] += v[i]
    norm = math.sqrt(sum(x * x for x in acc))
    return [x / norm for x in acc] if norm else acc


def doc_text(d, text_chars: int = 2000) -> str:
    """Text used to embed a document (Document or dict): title + summary + head of the body."""
    get = d.get if isinstance(d, dict) else (lambda k, default="": getattr(d, k, default))
    return " ".join(
        [get("title", "") or "", get("summary", "") or "", (get("text", "") or "")[:text_chars]]
    )


def embed_doc(d, dim: int = DIM) -> list[float]:
    return embed(doc_text(d), dim)
