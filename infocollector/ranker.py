"""Decide which collected items are worth keeping, and label them fundamental vs frontier.

With Claude: items are scored in batches of 20 (title + abstract only, so it's cheap); LLM verdicts are cached
forever in HOME/cache/rank.sqlite and the number of Claude calls can be capped with `set_llm_budget`.
Without Claude: a heuristic using BM25-lite topic relevance, citation velocity, recency, kind and venue hints.
"""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import time
import tomllib
from collections import Counter, defaultdict
from datetime import date
from typing import Literal

from pydantic import BaseModel

from . import config, llm
from .models import Document
from .storage import terms


class Rating(BaseModel):
    index: int
    score: float  # 0-10: usefulness for deeply learning the topic
    tier: Literal["fundamental", "frontier", "survey", "applied", "off-topic"]


class Ratings(BaseModel):
    ratings: list[Rating]



_SYSTEM = """You curate a learning and training corpus on a topic. For each numbered item rate 0-10 how valuable it
is for someone who wants to master the topic, and label its tier:
- fundamental: foundational ideas, classic papers, core course material
- survey: reviews, tutorials, overviews
- frontier: recent, novel research pushing the state of the art
- applied: uses the topic in a specific application
- off-topic: not really about the topic (score it 0-2)
Rate every item exactly once."""


# ---------------------------------------------------------------- LLM budget (33)

_budget: int | None = None
_used = 0
_warned = False


def set_llm_budget(n: int | None) -> None:
    """Cap the number of Claude calls made by this module (None = unlimited). Resets the counter."""
    global _budget, _used, _warned
    _budget, _used, _warned = n, 0, False


def llm_calls_used() -> int:
    return _used


def _llm_ask(system: str, user: str, schema, effort: str = "low"):
    """Budgeted wrapper around llm.ask. Returns None (and logs once) when the budget is exhausted."""
    global _used, _warned
    if _budget is not None and _used >= _budget:
        if not _warned:
            print(f"   ! LLM budget of {_budget} call(s) exhausted; using heuristics")
            _warned = True
        return None
    _used += 1
    return llm.ask(system, user, schema, effort=effort)


def _budget_left() -> bool:
    return _budget is None or _used < _budget


# ---------------------------------------------------------------- cache (32)

def _cache_conn() -> sqlite3.Connection | None:
    try:
        d = config.HOME / "cache"
        d.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(d / "rank.sqlite")
        con.execute("CREATE TABLE IF NOT EXISTS rank (key TEXT PRIMARY KEY, score REAL, tier TEXT, "
                    "source TEXT, ts REAL)")
        return con
    except Exception:
        return None


def _key(doc: Document, topic: str) -> str:
    return hashlib.sha1((topic + doc.title + doc.summary[:800]).encode("utf-8", "replace")).hexdigest()


def _cache_get(con, keys: list[str]) -> dict[str, tuple[float, str]]:
    out: dict[str, tuple[float, str]] = {}
    if con is None:
        return out
    for k in keys:
        row = con.execute("SELECT score, tier FROM rank WHERE key=? AND source='llm'", (k,)).fetchone()
        if row:
            out[k] = (row[0], row[1])
    return out


def _cache_put(con, key: str, score: float, tier: str, source: str) -> None:
    if con is None or source != "llm":  # heuristic results are cheap: recompute instead of caching
        return
    con.execute("INSERT OR REPLACE INTO rank VALUES (?,?,?,?,?)", (key, score, tier, source, time.time()))


# ---------------------------------------------------------------- heuristic (34, 36, 38)

_VENUES = ("neurips", "nips", "iclr", "icml", "nature", "science", "cvpr", "acl", "emnlp", "jmlr", "aaai")
_BONUS_KINDS = {"lecture-notes", "course", "book"}
_BAD_TITLE = re.compile(r"\b(retracted|retraction|erratum|errata|corrigendum)\b|^\s*correction to\b", re.I)


def _parse_date(s: str) -> date | None:
    m = re.match(r"(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?", s or "")
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2] or 6), int(m[3] or 15))
    except ValueError:
        return None


def citation_velocity(doc: Document, today: date | None = None) -> float:
    """Citations per year since publication (age floored at 0.5y; unknown date counts as 3y)."""
    cites = doc.citations or 0
    d = _parse_date(doc.published)
    today = today or date.today()
    age = max(0.5, (today - d).days / 365.25) if d else 3.0
    return cites / age


def _idf_table(docs: list[Document], qterms: set[str]) -> dict[str, float]:
    n = len(docs)
    df: Counter = Counter()
    for d in docs:
        df.update(qterms & set(terms(d.title + " " + d.summary[:1500])))
    return {t: math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) for t in qterms}


def _bm25_lite(doc: Document, qterms: set[str], idf: dict[str, float]) -> float:
    """0..1: IDF-weighted, tf-saturated coverage of the query terms."""
    if not qterms:
        return 0.0
    tf = Counter(terms(doc.title + " " + doc.summary[:1500]))
    k1 = 1.2
    num = sum(idf.get(t, 1.0) * (tf[t] * (k1 + 1) / (tf[t] + k1)) / (k1 + 1) for t in qterms if tf[t])
    den = sum(idf.get(t, 1.0) for t in qterms)
    return min(1.0, num / den) if den else 0.0


_SURVEY = re.compile(
    r"\b(a survey|survey of|review of|a review|systematic review|tutorial|introduction to|lecture notes|"
    r"primer|overview)\b", re.I)

# ---------------------------------------------------------------- reputation (123)

_DEFAULT_REPUTATION: dict[str, dict[str, float]] = {
    "venues": {v: 0.8 for v in _VENUES},
    "authors": {},
    "institutions": {},
}
_REP_CLIP = 1.5


def _clip_boost(x) -> float:
    try:
        return max(-_REP_CLIP, min(_REP_CLIP, float(x)))
    except (TypeError, ValueError):
        return 0.0


def load_reputation() -> dict[str, dict[str, float]]:
    """Defaults merged with optional HOME/reputation.toml ([venues]/[authors]/[institutions] name = boost).
    Names are lower-cased substrings; every boost is clipped to +/-1.5."""
    rep = {k: dict(v) for k, v in _DEFAULT_REPUTATION.items()}
    path = config.HOME / "reputation.toml"
    if path.exists():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for sec in rep:
            for name, val in (data.get(sec) or {}).items():
                rep[sec][str(name).lower()] = val
    return {sec: {n: _clip_boost(v) for n, v in d.items()} for sec, d in rep.items()}


def reputation_boost(doc: Document, rep: dict | None = None) -> float:
    """Sum of matching venue/author/institution boosts (matched against categories, authors, summary head)."""
    rep = rep or load_reputation()
    cat = " ".join(doc.categories).lower()
    auth = " ".join(doc.authors).lower()
    head = doc.summary[:300].lower()
    total = 0.0
    for name, b in rep.get("venues", {}).items():
        if name in cat:
            total += b
    for name, b in rep.get("authors", {}).items():
        if name in auth:
            total += b
    for name, b in rep.get("institutions", {}).items():
        if name in head or name in auth or name in cat:
            total += b
    return max(-_REP_CLIP, min(_REP_CLIP, total))


def is_survey(doc: Document) -> bool:
    return bool(_SURVEY.search(doc.title) or _SURVEY.search(doc.summary[:300]))


def _components(doc: Document, topic: str, idf: dict[str, float] | None = None, gold=None,
                rep: dict | None = None) -> tuple[dict[str, float], str, float]:
    """Additive score points (before clipping to 0..10), the tier and the raw citation signal."""
    q = set(terms(topic))
    t = set(terms(doc.title + " " + doc.summary[:1500]))
    plain = len(q & t) / max(1, len(q))
    if idf is None:
        idf = {k: 1.0 for k in q}
    raw_cites = math.log10(1 + (doc.citations or 0))
    year = int(doc.published[:4]) if doc.published[:4].isdigit() else 0
    recent = year >= date.today().year - 1
    c: dict[str, float] = {
        "overlap": 3 * plain,
        "bm25": 3 * _bm25_lite(doc, q, idf),
        "citation_velocity": 1.5 * math.log10(1 + citation_velocity(doc) * 3),
        "recency": 1.0 if recent else 0.0,
    }
    if doc.kind in _BONUS_KINDS:
        c["kind_bonus"] = 1.0
    elif doc.kind != "paper":
        c["kind_bonus"] = 0.5
    else:
        c["kind_bonus"] = 0.0
    n = len(doc.summary.strip())
    c["summary"] = -0.5 if n < 40 else 0.3 if 150 <= n <= 3000 else 0.0
    c["authors"] = 0.0 if doc.authors else -0.3
    c["venue_boost"] = reputation_boost(doc, rep)
    survey = plain > 0 and is_survey(doc)
    c["survey"] = 0.5 if survey else 0.0
    c["bad_title"] = -3.0 if _BAD_TITLE.search(doc.title) else 0.0
    if gold:
        from . import learn
        c["gold"] = 2.0 * learn.relevance_to_gold(doc, gold)
    if plain == 0:
        tier = "off-topic"
    elif survey:
        tier = "survey"
    else:
        tier = "fundamental" if raw_cites > 2.5 else "frontier" if recent else "applied"
    return c, tier, raw_cites


def _heuristic(doc: Document, topic: str, idf: dict[str, float] | None = None, gold=None) -> tuple[float, str]:
    c, tier, _ = _components(doc, topic, idf, gold)
    return round(max(0.0, min(10.0, sum(c.values()))), 2), tier


# ---------------------------------------------------------------- learned blend (133)

def _learned_prob(doc: Document, topic: str) -> float | None:
    try:
        from . import learn
        model = learn.load_model()
        if model is None:
            return None
        return model.predict(learn.featurize(doc, topic))
    except Exception:
        return None


def _learned_weight() -> float:
    try:
        w = float(config.get("learned_weight", 0.3))
    except (TypeError, ValueError):
        w = 0.3
    return max(0.0, min(1.0, w))


def explain(doc: Document, topic: str, docs: list[Document] | None = None, gold=None) -> dict:
    """Every score component for one doc. Numeric entries of 'components' (incl. clip, learned and
    calibration adjustments) sum to 'score'. `docs` supplies context for IDF and source calibration."""
    pool = list(docs or [])
    if all(d is not doc for d in pool):
        pool.append(doc)
    idf = _idf_table(pool, set(terms(topic)))
    comps, tier, _ = _components(doc, topic, idf, gold)
    raw = sum(comps.values())
    heur = max(0.0, min(10.0, raw))
    comps["clip"] = heur - raw
    score = heur
    p = _learned_prob(doc, topic)
    w = _learned_weight()
    comps["learned"] = 0.0
    if p is not None and w > 0:
        score = (1 - w) * heur + w * 10 * p
        comps["learned"] = score - heur
    comps["calibration"] = 0.0
    same = [d for d in pool if d.source == doc.source and d is not doc]
    if len(same) + 1 >= 8:
        peers = []
        for d in same:
            c2, _t, _ = _components(d, topic, idf, gold)
            h2 = max(0.0, min(10.0, sum(c2.values())))
            p2 = _learned_prob(d, topic)
            peers.append(h2 if p2 is None or w <= 0 else (1 - w) * h2 + w * 10 * p2)
        allv = sorted(peers + [score])
        n = len(allv)
        lo = allv.index(score)
        hi = n - 1 - allv[::-1].index(score)
        pct = ((lo + hi) / 2) / (n - 1)
        cal = 0.5 * score + 0.5 * 10 * pct
        comps["calibration"] = cal - score
        score = cal
    return {"topic": topic, "components": {k: round(v, 4) for k, v in comps.items()},
            "score": round(score, 2), "tier": tier, "learned_prob": p, "learned_weight": w if p is not None else 0.0}


# ---------------------------------------------------------------- calibration (35)

def calibrate(docs: list[Document], min_docs: int = 8) -> list[Document]:
    """Blend each score 50/50 with its within-source percentile (x10) for sources with >= min_docs scored docs.
    Monotone in the raw score, so order within a source is preserved."""
    by_src: dict[str, list[Document]] = defaultdict(list)
    for d in docs:
        if d.score is not None:
            by_src[d.source].append(d)
    for group in by_src.values():
        if len(group) < min_docs:
            continue
        ordered = sorted(d.score for d in group)
        n = len(ordered)
        for d in group:
            lo = ordered.index(d.score)
            hi = n - 1 - ordered[::-1].index(d.score)
            pct = ((lo + hi) / 2) / (n - 1)
            d.score = round(0.5 * d.score + 0.5 * 10 * pct, 2)
    return docs


# ---------------------------------------------------------------- topic expansion (37)

_ACRONYMS = {
    "agi": "artificial general intelligence", "rl": "reinforcement learning", "llm": "large language model",
    "nlp": "natural language processing", "cv": "computer vision", "gan": "generative adversarial network",
    "gnn": "graph neural network", "cnn": "convolutional neural network", "rnn": "recurrent neural network",
    "ml": "machine learning", "dl": "deep learning", "ai": "artificial intelligence",
}


class _Syn(BaseModel):
    synonyms: list[str]


def expand_topic(topic: str, n: int = 4) -> list[str]:
    """[topic, *variants] (at most n+1 entries). Heuristic variants always; Claude synonyms when available."""
    topic = topic.strip()
    out = [topic]
    low = topic.lower()
    words = low.split()
    cands: list[str] = []
    for w in words:
        if w in _ACRONYMS:
            cands.append(" ".join(_ACRONYMS[w] if x == w else x for x in words))
    rev = {v: k for k, v in _ACRONYMS.items()}
    if low in rev:
        cands.append(rev[low])
    if "-" in low:
        cands.append(low.replace("-", " "))
    elif len(words) > 1:
        cands.append("-".join(words))
    if low.endswith("s") and len(low) > 3:
        cands.append(low[:-1])
    elif words:
        cands.append(low + "s")
    cands += [f"{low} survey", f"{low} tutorial", f"introduction to {low}"]
    if llm.available() and _budget_left():
        try:
            res = _llm_ask("Give short search-query synonyms or closely related phrasings for the research topic. "
                           "Return at most 5, no explanations.", f"Topic: {topic}", _Syn)
            if res:
                cands = [s for s in res.synonyms if isinstance(s, str)] + cands
        except Exception:
            pass
    seen = {low}
    for c in cands:
        if len(out) >= n + 1:
            break
        c = c.strip()
        if c and c.lower() not in seen:
            seen.add(c.lower())
            out.append(c)
        if len(out) >= n + 1:
            break
    return out


# ---------------------------------------------------------------- rank

def rank(docs: list[Document], topic: str, gold=None) -> list[Document]:
    if not docs:
        return docs
    idf = _idf_table(docs, set(terms(topic)))
    use_llm = llm.available()
    con = _cache_conn() if use_llm else None
    try:
        pending: list[Document] = []
        for d in docs:
            d.score = d.tier = None  # type: ignore[assignment]
        if use_llm:
            keys = {id(d): _key(d, topic) for d in docs}
            hits = _cache_get(con, list(keys.values()))
            for d in docs:
                if keys[id(d)] in hits:
                    d.score, d.tier = hits[keys[id(d)]]
                else:
                    pending.append(d)
        for start in range(0, len(pending), 20):
            batch = pending[start:start + 20]
            listing = "\n\n".join(
                f"[{i}] ({d.source}, {d.kind}, {d.published[:4] or 'n.d.'}, "
                f"cites={d.citations if d.citations is not None else '?'})\n"
                f"{d.title}\n{d.summary[:800]}" for i, d in enumerate(batch))
            try:
                out = _llm_ask(_SYSTEM, f"Topic: {topic}\n\n{listing}", Ratings, effort="low")
            except Exception as e:
                print(f"   ! ranking via Claude failed ({type(e).__name__}); using heuristic")
                out = None
            got = {r.index: r for r in (out.ratings if out else [])}
            for i, d in enumerate(batch):
                if i in got:
                    d.score, d.tier = got[i].score, got[i].tier
                    _cache_put(con, _key(d, topic), d.score, d.tier, "llm")
        if con is not None:
            con.commit()
        for d in docs:
            if d.score is None:
                d.score, d.tier = _heuristic(d, topic, idf, gold)
    finally:
        if con is not None:
            con.close()
    w = _learned_weight()
    if w > 0:
        for d in docs:
            p = _learned_prob(d, topic)
            if p is not None and d.score is not None:
                d.score = round(max(0.0, min(10.0, (1 - w) * d.score + w * 10 * p)), 2)
    calibrate(docs)
    return docs
