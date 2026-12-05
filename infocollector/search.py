"""Hybrid search over the layered store: filter syntax, boolean/phrase queries compiled to safe FTS5,
FTS + embedding re-rank, highlighted snippets, similar-docs, saved searches, a small result cache."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

from . import config, embed, storage

FILTER_KEYS = ("source", "kind", "tier", "license", "year", "score", "lang")
_NUMERIC = ("year", "score")
_OPS = {"AND", "OR", "NOT"}
_TOKEN = re.compile(r'"([^"]*)"|(\S+)')
_RANGE = re.compile(r"^(-?\d+(?:\.\d+)?)\.\.(-?\d+(?:\.\d+)?)$")
_COND = re.compile(r"^(>=|<=|>|<|=)?(-?\d+(?:\.\d+)?)$")


# ---------------------------------------------------------------- query parsing (142, 147)

def _numeric_conds(val: str) -> list[tuple[str, float]] | None:
    m = _RANGE.match(val)
    if m:
        return [(">=", float(m[1])), ("<=", float(m[2]))]
    m = _COND.match(val)
    if m:
        return [(m[1] or "=", float(m[2]))]
    return None


def _norm_license(v: str) -> str:
    try:
        from .corpus import normalize_license
        return normalize_license(v)
    except Exception:
        return v.strip().lower()


def parse_query(q: str) -> tuple[str, dict]:
    """Split `q` into (text_query, filters). Recognised `key:value` tokens (source, kind, tier, license, year,
    score, lang) become filters; everything else (phrases, AND/OR/NOT, words) stays in the text query.
    Numeric filters map to a list of (op, number) conditions, e.g. year:2020..2023 -> [(">=",2020),("<=",2023)].
    Malformed filter values are kept as plain text."""
    filters: dict = {}
    rest: list[str] = []
    for m in _TOKEN.finditer(q or ""):
        phrase, word = m.group(1), m.group(2)
        if phrase is not None:
            rest.append(f'"{phrase}"')
            continue
        key, sep, val = word.partition(":")
        key = key.lower()
        if sep and key in FILTER_KEYS and val:
            if key in _NUMERIC:
                conds = _numeric_conds(val)
                if conds is None:
                    rest.append(word)
                else:
                    filters.setdefault(key, []).extend(conds)
            elif key == "license":
                filters[key] = _norm_license(val)
            else:
                filters[key] = val.lower() if key in ("lang", "kind", "tier") else val
        else:
            rest.append(word)
    return " ".join(rest), filters


def _clean(s: str) -> str:
    return " ".join(re.findall(r"\w+", s))


def parse_boolean(text: str) -> list[tuple[list[str], list[str]]]:
    """Text query -> OR of groups; each group = (positive items, negated items). Items are cleaned
    strings (a phrase has spaces). Uppercase AND/OR/NOT are operators; implicit AND between neighbours."""
    groups: list[tuple[list[str], list[str]]] = []
    pos: list[str] = []
    neg: list[str] = []
    negate = False
    for m in _TOKEN.finditer(text or ""):
        phrase, word = m.group(1), m.group(2)
        if phrase is None and word in _OPS:
            if word == "OR":
                if pos or neg:
                    groups.append((pos, neg))
                pos, neg, negate = [], [], False
            elif word == "NOT":
                negate = True
            continue
        item = _clean(phrase if phrase is not None else word)
        if not item:
            continue
        (neg if negate else pos).append(item)
        negate = False
    if pos or neg:
        groups.append((pos, neg))
    return groups


def compile_fts(text: str) -> str | None:
    """Safe FTS5 expression for `text` (every term quoted), or None when nothing searchable remains.
    Groups with only negations are dropped (FTS5 cannot express a bare NOT)."""
    parts = []
    for pos, neg in parse_boolean(text):
        if not pos:
            continue
        expr = " AND ".join(f'"{p}"' for p in pos)
        if neg:
            expr += "".join(f' NOT "{n}"' for n in neg)
        parts.append(f"({expr})")
    return " OR ".join(parts) if parts else None


def positive_words(text: str) -> list[str]:
    words: list[str] = []
    for pos, _ in parse_boolean(text):
        for item in pos:
            words.extend(w for w in item.split() if len(w) > 1)
    return list(dict.fromkeys(words))


# ---------------------------------------------------------------- filters

def _year(published: str) -> int | None:
    y = (published or "")[:4]
    return int(y) if y.isdigit() else None


def _num_ok(val, conds) -> bool:
    if val is None:
        return False
    for op, x in conds:
        if not ((op == ">" and val > x) or (op == ">=" and val >= x) or (op == "<" and val < x)
                or (op == "<=" and val <= x) or (op == "=" and val == x)):
            return False
    return True


def passes(d: dict, f: dict) -> bool:
    for k in ("source", "kind", "tier", "lang"):
        if k in f and str(d.get(k) or "").lower() != str(f[k]).lower():
            return False
    if "license" in f and _norm_license(d.get("license") or "") != f["license"]:
        return False
    if "year" in f and not _num_ok(_year(d.get("published") or ""), f["year"]):
        return False
    if "score" in f and not _num_ok(d.get("score"), f["score"]):
        return False
    return True


# ---------------------------------------------------------------- snippets (143)

def highlight(text: str, words: list[str], color: bool = False) -> str:
    if not words:
        return text
    pat = re.compile("(" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + ")", re.I)
    if color:
        return pat.sub("\x1b[1;33m\\1\x1b[0m", text)
    return pat.sub("**\\1**", text)


def make_snippet(text: str, words: list[str], width: int = 200, color: bool = False) -> str:
    """Best ~width-char window of `text` (most distinct query words), matches highlighted."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return ""
    low = text.lower()
    hits = sorted((m.start(), w) for w in words for m in re.finditer(re.escape(w.lower()), low))
    start = 0
    if hits:
        best = -1
        for pos, _ in hits:
            lo = max(0, pos - 30)
            score = len({w for p, w in hits if lo <= p < lo + width})
            if score > best:
                best, start = score, lo
        if start > 0:  # snap to a word boundary
            sp = text.find(" ", start)
            if 0 <= sp < start + 20:
                start = sp + 1
    chunk = text[start:start + width]
    out = highlight(chunk, words, color)
    return ("..." if start > 0 else "") + out + ("..." if start + width < len(text) else "")


# ---------------------------------------------------------------- store access

def _fingerprint(store) -> str:
    n, mx = 0, 0
    for bid, path in store._all_blocks():
        con = store._open(bid, path)
        c, m = con.execute("SELECT COUNT(*), COALESCE(MAX(id),0) FROM docs").fetchone()
        n += c
        mx += m
    return f"{n}:{mx}"


def _candidates(store, text: str, filters: dict, limit: int, titles: bool, layer: str | None) -> list[dict]:
    fts = compile_fts(text)
    if fts is None:
        return []
    if titles:
        fts = f"title : ({fts})"
    where, args = [], []
    for k in ("source", "kind", "tier", "lang"):
        if k in filters:
            where.append(f"LOWER(COALESCE(d.{k},''))=LOWER(?)")
            args.append(str(filters[k]))
    sql = ("SELECT d.id, d.title, d.url, d.source, d.kind, d.score, d.tier, d.summary, d.published, d.license, "
           "d.lang, bm25(fts) AS r FROM fts JOIN docs d ON d.id = fts.rowid WHERE fts MATCH ?"
           + "".join(" AND " + w for w in where) + " ORDER BY r LIMIT ?")
    out = []
    plain = " ".join(positive_words(text)) or text
    for bid, path, gate in store.route(plain, 6, layer):
        con = store._open(bid, path)
        try:
            rows = con.execute(sql, [fts, *args, limit]).fetchall()
        except sqlite3.Error:
            continue
        for did, title, url, source, kind, score, tier, summary, pub, lic, lang, r in rows:
            out.append(dict(block=path, doc_id=did, title=title, url=url, source=source, kind=kind, score=score,
                            tier=tier, summary=summary or "", published=pub or "", license=lic or "",
                            lang=lang or "", bm25=-r, gate=gate))
    return out


def _embedding_map(store, wanted: set[tuple[str, int]], layer: str | None) -> dict:
    it = getattr(store, "iter_embeddings", None)
    if it is None or not wanted:
        return {}
    got = {}
    for block, did, _url, blob in it(layer):
        if (block, did) in wanted:
            got[(block, did)] = embed.unpack(blob)
    return got


def _blend(results: list[dict], qvec: list[float] | None, embs: dict) -> None:
    if not results:
        return
    vals = [r["bm25"] for r in results]
    lo, hi = min(vals), max(vals)
    for r in results:
        bm = (r["bm25"] - lo) / (hi - lo) if hi > lo else 1.0
        vec = embs.get((r["block"], r["doc_id"]))
        cos = max(0.0, embed.cosine(qvec, vec)) if (vec and qvec) else None
        r["cosine"] = cos
        sc = (r.get("score") or 0) / 10
        if cos is None:
            r["rank"] = (0.55 * bm + 0.15 * sc) / 0.70
        else:
            r["rank"] = 0.55 * bm + 0.30 * cos + 0.15 * sc


def search(store, query: str, n: int = 10, offset: int = 0, titles: bool = False, layer: str | None = None,
           color: bool = False, snippets: bool = True) -> list[dict]:
    """Full pipeline (no cache). Returns dicts with title/url/source/kind/score/tier/published/license/rank/snippet."""
    text, filters = parse_query(query)
    words = positive_words(text)
    if compile_fts(text) is None:
        docs = [d for d in store.iter_docs(layer) if passes(d, filters)]
        docs.sort(key=lambda d: -(d.get("score") or 0))
        out = [dict(block=d["block"], doc_id=d["id"], title=d["title"], url=d["url"], source=d["source"],
                    kind=d["kind"], score=d["score"], tier=d["tier"], published=d["published"],
                    license=d["license"], rank=(d.get("score") or 0) / 10,
                    snippet=make_snippet(d["summary"], [], color=color)) for d in docs[offset:offset + n]]
        return out
    cands = _candidates(store, text, filters, max(50, (n + offset) * 5), titles, layer)
    cands = [c for c in cands if passes(c, filters)]
    seen, uniq = set(), []
    for c in cands:
        if c["url"] not in seen:
            seen.add(c["url"])
            uniq.append(c)
    qvec = embed.embed(" ".join(words)) if words else None
    embs = _embedding_map(store, {(c["block"], c["doc_id"]) for c in uniq}, layer) if qvec else {}
    _blend(uniq, qvec, embs)
    uniq.sort(key=lambda r: -r["rank"])
    page = uniq[offset:offset + n]
    for r in page:
        if snippets and not titles:
            try:
                body = store.get_text(r["block"], r["doc_id"])
            except Exception:
                body = ""
            r["snippet"] = make_snippet(body or r["summary"], words, color=color)
        else:
            r["snippet"] = highlight(r["title"], words, color)
        r["rank"] = round(r["rank"], 4)
        if r.get("cosine") is not None:
            r["cosine"] = round(r["cosine"], 4)
    return page


# ---------------------------------------------------------------- cache (150)

def _cache_conn() -> sqlite3.Connection | None:
    try:
        d = config.HOME / "cache"
        d.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(d / "find.sqlite")
        con.execute("CREATE TABLE IF NOT EXISTS find (key TEXT PRIMARY KEY, ts REAL, payload TEXT)")
        return con
    except sqlite3.Error:
        return None


def cache_key(store, query: str, **opts) -> str:
    text, filters = parse_query(query)
    norm = json.dumps([" ".join(text.split()), filters, opts, _fingerprint(store)], sort_keys=True, default=str)
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()


def cached_search(store, query: str, n: int = 10, offset: int = 0, titles: bool = False, layer: str | None = None,
                  color: bool = False, use_cache: bool = True, ttl: float = 86400.0) -> tuple[list[dict], bool]:
    """(results, from_cache)."""
    con = _cache_conn() if use_cache else None
    key = None
    if con is not None:
        key = cache_key(store, query, n=n, offset=offset, titles=titles, layer=layer, color=color)
        row = con.execute("SELECT ts, payload FROM find WHERE key=?", (key,)).fetchone()
        if row and time.time() - row[0] < ttl:
            con.close()
            return json.loads(row[1]), True
    res = search(store, query, n, offset, titles, layer, color)
    if con is not None:
        con.execute("INSERT OR REPLACE INTO find VALUES (?,?,?)", (key, time.time(), json.dumps(res)))
        con.commit()
        con.close()
    return res, False


# ---------------------------------------------------------------- similar (144)

def similar(store, ref: str, n: int = 10) -> list[dict]:
    """Docs closest (embedding cosine) to the doc `ref`. Raises LookupError for an unknown doc."""
    getter = getattr(store, "get_doc", None)
    if getter is None or not hasattr(store, "iter_embeddings"):
        raise RuntimeError("this store has no embedding support (storage.iter_embeddings/get_doc missing)")
    doc = getter(ref)
    if doc is None:
        raise LookupError(f"no such document: {ref}")
    qvec = None
    rows = []
    for block, did, url, blob in store.iter_embeddings():
        vec = embed.unpack(blob)
        if url == doc["url"]:
            qvec = vec
            continue
        rows.append((block, did, url, vec))
    if qvec is None:
        qvec = embed.embed_doc(doc)
    scored = sorted(((embed.cosine(qvec, v), b, i, u) for b, i, u, v in rows), reverse=True)[:n]
    out = []
    for cos, b, i, u in scored:
        d = store.get_doc(u) or {}
        out.append(dict(block=b, doc_id=i, url=u, title=d.get("title", ""), source=d.get("source", ""),
                        score=d.get("score"), similarity=round(cos, 4)))
    return out


# ---------------------------------------------------------------- saved searches (145) and export (146)

def _saved_path() -> Path:
    return config.HOME / "searches.json"


def load_saved() -> dict[str, dict]:
    try:
        data = json.loads(_saved_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_search(name: str, query: str, **opts) -> None:
    data = load_saved()
    data[name] = {"query": query, **opts}
    _saved_path().parent.mkdir(parents=True, exist_ok=True)
    _saved_path().write_text(json.dumps(data, indent=2), encoding="utf-8")


EXPORT_FIELDS = ["title", "url", "source", "kind", "score", "tier", "published", "license", "rank", "snippet"]


def export_results(results: list[dict], path: str | Path) -> Path:
    """Write results as .csv or (default) .jsonl according to the extension."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.suffix.lower() == ".csv":
        with p.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=EXPORT_FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(results)
    else:
        with p.open("w", encoding="utf-8") as f:
            for r in results:
                f.write(json.dumps({k: r.get(k) for k in EXPORT_FIELDS}, ensure_ascii=False) + "\n")
    return p


def open_store():
    return storage.LayeredStore()
