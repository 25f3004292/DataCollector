"""Learned ranking from your feedback labels: a small pure-python logistic regression over hashed features,
plus a centroid-of-good-docs relevance signal built on `embed.py`. No numpy needed."""

from __future__ import annotations

import json
import math
import random
import re
import zlib
from datetime import date
from pathlib import Path

from . import config, embed

DIM = 1 << 16
MIN_LABELS = 6
_WORD = re.compile(r"[a-z][a-z0-9\-]{2,}")


def model_path() -> Path:
    return config.HOME / "models" / "ranker.json"


def _h(feature: str) -> int:
    return zlib.crc32(feature.encode("utf-8")) % DIM


def _doc_default(key, default):
    from dataclasses import MISSING, fields

    from .models import Document

    for f in fields(Document):
        if f.name == key:
            if f.default is not MISSING:
                return f.default
            if f.default_factory is not MISSING:
                return f.default_factory()
    return default


def _get(doc, key, default=""):
    if isinstance(doc, dict):
        # a dict missing a key behaves like a Document with that field's default (e.g. kind="paper")
        v = doc[key] if key in doc else _doc_default(key, default)
    else:
        v = getattr(doc, key, default)
    return default if v is None else v


def _bag(prefix: str, text: str, out: dict[int, float], weight: float) -> None:
    words = _WORD.findall((text or "").lower())
    if not words:
        return
    scale = weight / math.sqrt(len(words))
    seen: dict[int, float] = {}
    for w in words:
        i = _h(prefix + w)
        seen[i] = seen.get(i, 0.0) + 1.0
    for i, tf in seen.items():
        out[i] = out.get(i, 0.0) + scale * (1.0 + math.log(tf))


def featurize(doc, topic: str | None = None) -> dict[int, float]:
    """Sparse hashed features for a Document or an iter_docs-style dict."""
    f: dict[int, float] = {}
    _bag("t:", _get(doc, "title"), f, 1.0)
    _bag("s:", _get(doc, "summary"), f, 1.0)
    _bag("x:", str(_get(doc, "text"))[:1500], f, 0.7)
    for name in ("source", "kind", "tier"):
        v = str(_get(doc, name)).lower()
        if v:
            f[_h(f"{name}={v}")] = 1.0
    year = str(_get(doc, "published"))[:4]
    if year.isdigit():
        f[_h(f"yr={int(year) // 3 * 3}")] = 1.0  # 3-year bucket
        f[_h("age")] = max(0, date.today().year - int(year)) / 20
    cites = _get(doc, "citations", None)
    if cites:
        f[_h("logcite")] = math.log10(1 + cites) / 3
    if _get(doc, "pdf_url"):
        f[_h("haspdf")] = 1.0
    f[_h("bias-feature")] = 1.0
    if topic:
        q = set(_WORD.findall(topic.lower()))
        if q:
            have = set(_WORD.findall((str(_get(doc, "title")) + " " + str(_get(doc, "summary"))).lower()))
            f[_h("topic-overlap")] = len(q & have) / len(q)
    return f


class Model:
    def __init__(self, weights: dict[int, float] | None = None, bias: float = 0.0, n: int = 0):
        self.weights = weights or {}
        self.bias = bias
        self.n = n

    def decision(self, features: dict[int, float]) -> float:
        return self.bias + sum(self.weights.get(i, 0.0) * v for i, v in features.items())

    def predict(self, features: dict[int, float]) -> float:
        z = max(-30.0, min(30.0, self.decision(features)))
        return 1.0 / (1.0 + math.exp(-z))

    def to_dict(self) -> dict:
        return {"version": 1, "bias": self.bias, "n": self.n,
                "weights": {str(i): round(w, 6) for i, w in self.weights.items() if abs(w) > 1e-6}}

    def save(self, path: Path | str | None = None) -> Path:
        p = Path(path) if path else model_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict()), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: Path | str | None = None) -> Model:
        data = json.loads(Path(path or model_path()).read_text(encoding="utf-8"))
        return cls({int(k): float(v) for k, v in data["weights"].items()}, float(data.get("bias", 0.0)),
                   int(data.get("n", 0)))


def train(examples, epochs: int = 30, lr: float = 0.3, l2: float = 1e-4) -> Model:
    """SGD logistic regression. examples = [(features, label 0/1)]. Deterministic."""
    data = [(f, 1.0 if y else 0.0) for f, y in examples]
    m = Model(n=len(data))
    rng = random.Random(0)
    for _ in range(epochs):
        rng.shuffle(data)
        for f, y in data:
            err = m.predict(f) - y
            for i, v in f.items():
                w = m.weights.get(i, 0.0)
                m.weights[i] = w - lr * (err * v + l2 * w)
            m.bias -= lr * err
    return m


def accuracy(model: Model, examples) -> float:
    ex = list(examples)
    if not ex:
        return 0.0
    return sum((model.predict(f) >= 0.5) == bool(y) for f, y in ex) / len(ex)


_cache: dict = {}


def load_model() -> Model | None:
    """Saved model or None (missing/corrupt). Cached by file mtime + size (mtime alone can repeat when two
    writes land in the same filesystem timestamp tick, e.g. on Windows / OneDrive folders)."""
    p = model_path()
    try:
        st = p.stat()
    except OSError:
        return None
    key = (str(p), st.st_mtime_ns, st.st_size)
    if _cache.get("key") != key:
        try:
            _cache["model"] = Model.load(p)
        except Exception:
            _cache["model"] = None
        _cache["key"] = key
    return _cache["model"]


def labeled_examples(store, topic: str | None = None):
    """[(features, 0/1)] for every stored doc that has a non-zero label."""
    getter = getattr(store, "get_labels", None)
    if getter is None:
        raise RuntimeError("this store has no label support (storage.get_labels missing)")
    labels = {u: v for u, v in getter().items() if v}
    out = []
    for d in store.iter_docs():
        v = labels.get(d["url"])
        if v:
            out.append((featurize(d, topic), 1 if v > 0 else 0))
    return out


def train_from_store(store, topic: str | None = None) -> Model | None:
    ex = labeled_examples(store, topic)
    ys = {y for _, y in ex}
    if len(ex) < MIN_LABELS or ys != {0, 1}:
        return None
    return train(ex)


# ---------------------------------------------------------------- centroid relevance

def gold_centroid(store, topic: str | None = None, top: int = 20) -> list[float] | None:
    """Centroid of the embeddings of +1-labelled docs (or the top-scored docs when nothing is labelled)."""
    labels = getattr(store, "get_labels", lambda: {})()
    gold = {u for u, v in labels.items() if v > 0}
    docs = {d["url"]: d for d in store.iter_docs(topic=topic)} if topic else {d["url"]: d for d in store.iter_docs()}
    if gold:
        gold &= set(docs) if topic else gold
    else:
        scored = [d for d in docs.values() if d.get("score") is not None]
        scored.sort(key=lambda d: -d["score"])
        gold = {d["url"] for d in scored[:top]}
    if not gold:
        return None
    blobs: dict[str, bytes] = {}
    it = getattr(store, "iter_embeddings", None)
    if it is not None:
        for _b, _i, url, blob in it():
            if url in gold:
                blobs[url] = blob
    vecs = []
    for url in gold:
        if url in blobs:
            vecs.append(embed.unpack(blobs[url]))
        elif url in docs:
            vecs.append(embed.embed_doc(docs[url]))
    return embed.centroid(vecs) or None


def relevance_to_gold(doc, cen) -> float:
    """Cosine of the doc's embedding to the gold centroid, clipped to 0..1."""
    if not cen:
        return 0.0
    return max(0.0, min(1.0, embed.cosine(embed.embed_doc(doc, len(cen)), cen)))
