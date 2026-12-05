"""Layered, compressed knowledge store.

Design (inspired by layered / mixture-of-experts memory):

    router.sqlite                       <- the "gate": knows every block's topic profile
    layers/<layer>/<block>.sqlite       <- one "expert" block per topic inside a domain layer

* Layer  = broad domain (ai, math, physics, cs-systems, bio-med, ...).
* Block  = a topic shard inside a layer (e.g. ai/agi, ai/reinforcement-learning).
* Search = the router scores every block's term profile against the query and only opens the
  top-k blocks (like top-k expert routing), so a query never touches the whole corpus.

Space savings:
* Full text is zstd-compressed (zlib fallback) in each block.
* The full-text index is *contentless* FTS5: it indexes words but never stores a second copy.
* Global dedup by canonical id (arXiv id / DOI / URL), content hash and (for papers) title key.

Every database carries a PRAGMA user_version and a list of migrations (see ROUTER_MIGRATIONS and
BLOCK_MIGRATIONS), so old stores are upgraded transparently on open. Connections use WAL + busy_timeout.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import time
import unicodedata
import zipfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from . import config as _cfg
from .config import LOCK, STORE_DIR
from .models import Document
from .normalize import canonical_url, clean_title, normalize_doc

try:  # Python 3.14+
    from compression import zstd as _zstd

    def compress(b: bytes) -> bytes:
        return b"Z" + _zstd.compress(b, level=19)

except ImportError:  # pragma: no cover
    _zstd = None

    def compress(b: bytes) -> bytes:
        import zlib

        return b"L" + zlib.compress(b, 9)


def decompress(b: bytes) -> bytes:
    if not b:
        return b""
    tag, data = b[:1], b[1:]
    if tag == b"Z":
        from compression import zstd

        return zstd.decompress(data)
    import zlib

    return zlib.decompress(data)


# --------------------------------------------------------------------------- helpers

_STOP = set(
    "a an the and or of to in on for with by from as at is are was were be been this that these those "
    "we our it its into via using use based new can not their which such than also more most over under "
    "between towards toward show shows paper study approach method methods results model models".split()
)
_WORD = re.compile(r"[a-z][a-z0-9\-]{2,}")


def terms(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOP]


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "general"


# Layer assignment, most specific first:
# 1. source-native categories (arXiv style), in the order given: exact code, then longest prefix;
# 2. keywords in categories + topic + title, layer by layer in _LAYER_RULES order.
# Deterministic: no dict/set iteration order is involved.
_CAT_EXACT: dict[str, str] = {
    # ai: learning, language, vision, robotics, agents, retrieval, speech
    "cs.ai": "ai", "cs.lg": "ai", "cs.cl": "ai", "cs.cv": "ai", "cs.ne": "ai", "cs.ro": "ai", "cs.ma": "ai",
    "cs.ir": "ai", "cs.sd": "ai", "stat.ml": "ai",
    # theory that is really maths
    "cs.it": "math", "cs.na": "math", "cs.sc": "math", "math-ph": "physics",
    # social / economic / engineering flavoured cs
    "cs.cy": "econ-social", "cs.si": "econ-social", "cs.gt": "econ-social", "cs.ce": "engineering",
    "physics.med-ph": "bio-med", "physics.bio-ph": "bio-med", "physics.soc-ph": "econ-social",
    "physics.chem-ph": "physics", "q-fin": "econ-social",
}
_CAT_PREFIX: list[tuple[str, str]] = sorted(
    [("math.", "math"), ("stat.", "math"), ("physics.", "physics"), ("quant-ph", "physics"), ("hep-", "physics"),
     ("cond-mat", "physics"), ("astro-ph", "physics"), ("gr-qc", "physics"), ("nucl-", "physics"),
     ("nlin.", "physics"), ("q-bio", "bio-med"), ("econ.", "econ-social"), ("q-fin.", "econ-social"),
     ("eess.", "engineering"), ("cs.", "cs-systems")],
    key=lambda x: (-len(x[0]), x[0]))

_LAYER_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("ai", ("cs.ai", "cs.lg", "cs.cl", "cs.cv", "cs.ne", "cs.ro", "cs.ma", "stat.ml", "machine learning",
            "artificial intelligence", "general intelligence", "neural", "deep learning", "reinforcement",
            "language model", "agi", "computer vision", "robotics", "nlp", "transformer")),
    ("math", ("math.", "mathematics", "math", "algebra", "topology", "probability", "statistics", "stat.")),
    ("physics", ("physics", "quant-ph", "quantum", "hep-", "cond-mat", "astro-ph", "astrophysics", "gr-qc",
                 "nucl-")),
    ("bio-med", ("q-bio", "biology", "medicine", "medical", "genomics", "genome", "protein", "neuroscience",
                 "clinical")),
    ("cs-systems", ("cs.", "computer science", "distributed", "operating system", "database", "security",
                    "networking", "compiler", "programming")),
    ("econ-social", ("econ", "q-fin", "economics", "econometrics", "finance", "sociology", "psychology", "policy")),
    ("engineering", ("eess", "engineering", "electrical", "mechanical", "materials", "signal processing")),
]
_LAYER_RE = [(layer, re.compile("|".join(
    (r"(?<![a-z0-9])" + re.escape(k) + (r"(?![a-z0-9])" if len(k) <= 4 and k[-1].isalnum() else ""))
    for k in keys))) for layer, keys in _LAYER_RULES]


def _layer_of_category(cat: str) -> str:
    c = cat.strip().lower()
    if c in _CAT_EXACT:
        return _CAT_EXACT[c]
    for prefix, layer in _CAT_PREFIX:
        if c.startswith(prefix):
            return layer
    return ""


def pick_layer(doc: Document, topic: str) -> str:
    """Domain layer for a doc: its first recognised source category wins (exact code, then longest
    prefix, e.g. cs.CL -> ai, cs.CR -> cs-systems, math.PR -> math, q-bio.NC -> bio-med, eess.SP ->
    engineering); otherwise keywords in categories/topic/title are tried layer by layer; else 'general'."""
    for cat in [*doc.categories, topic]:
        layer = _layer_of_category(cat or "")
        if layer:
            return layer
    hay = " ".join([*doc.categories, topic, doc.title]).lower()
    for layer, rx in _LAYER_RE:
        if rx.search(hay):
            return layer
    return "general"


def _key_for_url(url: str) -> str:
    u = url.lower()
    m = re.search(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5})", u)
    if m:
        return "arxiv:" + m.group(1)
    m = re.search(r"(10\.\d{4,9}/[^\s?#]+)", u)
    if m:
        return "doi:" + m.group(1).rstrip("/")
    return "url:" + re.sub(r"^https?://(www\.)?", "", u).rstrip("/")


def canonical_key(doc: Document) -> str:
    return _key_for_url(doc.url)


def title_key(title: str, min_words: int = 4) -> str:
    """sha1 of the lowercase alphanumeric title (accents stripped), or '' for titles under `min_words` words."""
    t = unicodedata.normalize("NFKD", title or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    words = re.findall(r"[^\W_]+", t)
    if len(words) < min_words:
        return ""
    return hashlib.sha1(" ".join(words).encode()).hexdigest()[:20]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _profile(title: str, summary: str, categories: list[str]) -> Counter:
    return Counter(terms(title) * 3 + terms(summary) + terms(" ".join(categories)) * 2)


# --------------------------------------------------------------------------- schema / migrations

class ReadOnlyStore(RuntimeError):
    """Raised by mutating LayeredStore methods when the store was opened with read_only=True."""


def _connect(path: Path, read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        if not Path(path).is_file():
            raise FileNotFoundError(f"no such database: {path}")
        con = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=30)
        con.execute("PRAGMA busy_timeout=30000")
        return con
    con = sqlite3.connect(path, timeout=30)
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA journal_mode=WAL")
    return con


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def _migrate(con: sqlite3.Connection, migrations: list, read_only: bool = False) -> None:
    v = con.execute("PRAGMA user_version").fetchone()[0]
    if read_only:
        if v < len(migrations):
            raise RuntimeError(f"database schema v{v} is older than v{len(migrations)}: "
                               "open the store read-write once to upgrade it")
        return
    for i in range(v, len(migrations)):
        migrations[i](con)
        con.execute(f"PRAGMA user_version={i + 1}")
        con.commit()


def _r1(con):
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS blocks(
            id INTEGER PRIMARY KEY, layer TEXT, topic TEXT, path TEXT UNIQUE, docs INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS block_terms(
            block_id INTEGER, term TEXT, tf INTEGER, PRIMARY KEY(block_id, term)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS seen(key TEXT PRIMARY KEY, block_id INTEGER, doc_id INTEGER) WITHOUT ROWID;
        """
    )


def _r2(con):
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS failed(url TEXT PRIMARY KEY, ts REAL, reason TEXT) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS visited(
            site TEXT, topic TEXT, url TEXT, ts REAL, PRIMARY KEY(site, topic, url)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS topics(
            topic TEXT PRIMARY KEY, last_run TEXT, runs INTEGER DEFAULT 0, docs_added INTEGER DEFAULT 0,
            options TEXT) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS runs(
            id INTEGER PRIMARY KEY, started TEXT, finished TEXT, topic TEXT, sources TEXT,
            added INTEGER, fetched INTEGER, status TEXT, notes TEXT);
        """
    )


def _r3(con):
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS labels(url TEXT PRIMARY KEY, label INTEGER, ts REAL) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS snapshots(name TEXT PRIMARY KEY, ts TEXT, fingerprint TEXT, n INTEGER) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS snapshot_docs(
            name TEXT, key TEXT, url TEXT, PRIMARY KEY(name, key)) WITHOUT ROWID;
        """
    )


ROUTER_MIGRATIONS = [_r1, _r2, _r3]


def _b1(con):
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS docs(
            id INTEGER PRIMARY KEY, url TEXT, title TEXT, source TEXT, kind TEXT, published TEXT,
            authors TEXT, categories TEXT, license TEXT, pdf_url TEXT, citations INTEGER,
            score REAL, tier TEXT, summary TEXT, body BLOB, sha TEXT);
        CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(title, summary, body, content='', tokenize='porter');
        """
    )


def _b2(con):
    have = _columns(con, "docs")
    for col, typ in (("lang", "TEXT"), ("quality", "REAL"), ("added_at", "TEXT"), ("title_key", "TEXT")):
        if col not in have:
            con.execute(f"ALTER TABLE docs ADD COLUMN {col} {typ}")
    con.execute("CREATE INDEX IF NOT EXISTS docs_title_key ON docs(title_key)")


FULL_TEXT_CHARS = 1500  # stored bodies at least this long count as text_status 'full'


def _b3(con):
    if "text_status" not in _columns(con, "docs"):
        con.execute("ALTER TABLE docs ADD COLUMN text_status TEXT")
    for did, body in con.execute("SELECT id, body FROM docs WHERE text_status IS NULL").fetchall():
        try:
            n = len(decompress(body))
        except Exception:
            n = 0
        con.execute("UPDATE docs SET text_status=? WHERE id=?", ("full" if n >= FULL_TEXT_CHARS else "abstract", did))


def _b4(con):
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS emb(doc_id INTEGER PRIMARY KEY, vec BLOB);
        CREATE TABLE IF NOT EXISTS history(
            id INTEGER PRIMARY KEY, doc_id INTEGER, ts TEXT, reason TEXT, title TEXT, summary TEXT,
            body BLOB, sha TEXT);
        CREATE INDEX IF NOT EXISTS history_doc ON history(doc_id);
        """
    )


BLOCK_MIGRATIONS = [_b1, _b2, _b3, _b4]

_DOC_COLS = ("id,url,title,source,kind,published,license,score,tier,summary,body,"
             "lang,quality,authors,added_at,sha,text_status")


def _sha(body: str) -> str:
    return hashlib.sha256(re.sub(r"\s+", " ", body.lower()).encode()).hexdigest()[:32] if body else ""


def _status(body: str) -> str:
    return "full" if len(body) >= FULL_TEXT_CHARS else "abstract"


def _analyse(body: str) -> tuple[str, float | None]:
    """(lang, quality) of a body; ('', None) when the optional helpers fail."""
    try:
        from .extract import detect_lang

        lang = detect_lang(body[:5000]) or ""
    except Exception:
        lang = ""
    try:
        from .quality import quality_score

        quality = float(quality_score(body))
    except Exception:
        quality = None
    return lang, quality


def _row_dict(path: str, row) -> dict:
    (did, url, title, source, kind, published, lic, score, tier, summary, body,
     lang, quality, authors, added_at, sha, text_status) = row
    try:
        auth = json.loads(authors) if authors else []
    except ValueError:
        auth = []
    return dict(block=path, id=did, url=url, title=title, source=source, kind=kind, published=published,
                license=lic, score=score, tier=tier, summary=summary, text=decompress(body).decode(),
                lang=lang or "", quality=quality, authors=auth, added_at=added_at, sha=sha,
                text_status=text_status or "")


# --------------------------------------------------------------------------- locking

@contextlib.contextmanager
def store_lock(path: Path | str | None = None, timeout: float = 30.0):
    """Exclusive data-dir lock (cross-process). Raises TimeoutError if not acquired within `timeout` s.
    Not taken automatically by add()/add_many(): wrap long-running writers in it."""
    path = Path(path or LOCK)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    try:
        import msvcrt as _lk

        mode = "msvcrt"
    except ImportError:
        try:
            import fcntl as _lk

            mode = "fcntl"
        except ImportError:  # pragma: no cover
            mode = "pid"

    if mode == "pid":  # pragma: no cover - exotic platforms
        pidfile = path.with_suffix(path.suffix + ".pid")
        while True:
            try:
                fd = os.open(pidfile, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                break
            except FileExistsError:
                try:
                    pid = int(pidfile.read_text() or 0)
                    os.kill(pid, 0)
                    stale = False
                except (ValueError, OSError):
                    stale = True
                if stale:
                    with contextlib.suppress(OSError):
                        pidfile.unlink()
                    continue
                if time.monotonic() > deadline:
                    raise TimeoutError(f"store is locked by pid {pid} ({pidfile})") from None
                time.sleep(0.1)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                pidfile.unlink()
        return

    f = open(path, "a+b")
    try:
        while True:
            try:
                if mode == "msvcrt":
                    f.seek(0)
                    _lk.locking(f.fileno(), _lk.LK_NBLCK, 1)
                else:
                    _lk.flock(f.fileno(), _lk.LOCK_EX | _lk.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"store is locked by another process ({path})") from None
                time.sleep(0.1)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                if mode == "msvcrt":
                    f.seek(0)
                    _lk.locking(f.fileno(), _lk.LK_UNLCK, 1)
                else:
                    _lk.flock(f.fileno(), _lk.LOCK_UN)
    finally:
        f.close()


# --------------------------------------------------------------------------- store

class LayeredStore:
    def __init__(self, root: Path = STORE_DIR, read_only: bool = False):
        """Open (and migrate) the store at `root`. With read_only=True the databases are opened with
        sqlite `mode=ro`, nothing is created, migrated or written (an out-of-date schema raises
        RuntimeError), and every mutating method raises `ReadOnlyStore`.
        Config `index_body` (default True): when False, new/updated bodies are NOT put into the FTS
        index (only title+summary are searchable); `reindex()` rebuilds the index under the current
        setting. Override per store via the `index_body` attribute."""
        self.root = Path(root)
        self.read_only = read_only
        self.index_body = bool(_cfg.get("index_body", True))
        if read_only:
            if not self.root.is_dir():
                raise FileNotFoundError(f"no such store: {self.root}")
        else:
            self.root.mkdir(parents=True, exist_ok=True)
        self.merge_count = 0        # duplicates whose metadata was merged into an existing row (cumulative)
        self.last_merge_count = 0   # same, for the most recent add()/add_many() call
        self._blocks: dict[int, sqlite3.Connection] = {}
        self.router = self._open_router()

    def _open_router(self) -> sqlite3.Connection:
        con = _connect(self.root / "router.sqlite", self.read_only)
        _migrate(con, ROUTER_MIGRATIONS, self.read_only)
        return con

    def _rw(self) -> None:
        if self.read_only:
            raise ReadOnlyStore(f"store {self.root} is open read-only")

    def close(self) -> None:
        for con in self._blocks.values():
            con.close()
        self._blocks.clear()
        self.router.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- blocks -------------------------------------------------------------
    def _block(self, layer: str, topic: str) -> tuple[int, sqlite3.Connection]:
        rel = f"layers/{layer}/{slugify(topic)}.sqlite"
        row = self.router.execute("SELECT id FROM blocks WHERE path=?", (rel,)).fetchone()
        if row is None:
            cur = self.router.execute("INSERT INTO blocks(layer, topic, path) VALUES(?,?,?)", (layer, slugify(topic), rel))
            bid = cur.lastrowid
        else:
            bid = row[0]
        return bid, self._open(bid, rel)

    def _open(self, bid: int, rel: str) -> sqlite3.Connection:
        if bid not in self._blocks:
            p = self.root / rel
            if not self.read_only:
                p.parent.mkdir(parents=True, exist_ok=True)
            con = _connect(p, self.read_only)
            _migrate(con, BLOCK_MIGRATIONS, self.read_only)
            self._blocks[bid] = con
        return self._blocks[bid]

    def _all_blocks(self, layer: str | None = None) -> list[tuple[int, str]]:
        q = "SELECT id, path FROM blocks" + (" WHERE layer=?" if layer else "") + " ORDER BY id"
        return self.router.execute(q, (layer,) if layer else ()).fetchall()

    def _path_of(self, bid: int) -> str | None:
        r = self.router.execute("SELECT path FROM blocks WHERE id=?", (bid,)).fetchone()
        return r[0] if r else None

    def _commit(self) -> None:
        for con in self._blocks.values():
            con.commit()
        self.router.commit()

    def _rollback(self) -> None:
        for con in self._blocks.values():
            con.rollback()
        self.router.rollback()
        for con in self._blocks.values():  # block ids may be re-issued after the rollback
            con.close()
        self._blocks.clear()

    # -- write --------------------------------------------------------------
    def add(self, doc: Document, topic: str) -> bool:
        """Store a document. Returns False if it was a duplicate (by canonical id, content hash or, for
        papers, title key). A duplicate is not stored, but any metadata the existing row lacks (license,
        pdf_url, summary, published, higher citations) is merged into it; see `last_merge_count`."""
        return self.add_many([(doc, topic)]) == 1

    def add_many(self, docs_with_topic) -> int:
        """Add many (doc, topic) pairs; each block is written in a single transaction, committed together
        at the end. Returns the number of documents actually added."""
        self._rw()
        self.last_merge_count = 0
        added = 0
        try:
            for doc, topic, *rest in docs_with_topic:  # an optional 3rd item forces the layer
                if self._add_one(doc, topic, rest[0] if rest else None):
                    added += 1
            self._commit()
        except BaseException:
            self._rollback()
            raise
        self.merge_count += self.last_merge_count
        return added

    def _add_one(self, doc: Document, topic: str, layer: str | None = None) -> bool:
        normalize_doc(doc)
        key = canonical_key(doc)
        body = (doc.text or doc.summary or "").strip()
        sha = _sha(body)
        tkey = title_key(doc.title) if doc.kind == "paper" else ""
        keys = [key] + (["sha:" + sha] if sha else []) + (["title:" + tkey] if tkey else [])

        ph = ",".join("?" * len(keys))
        hits = {k: (b, d) for k, b, d in self.router.execute(
            f"SELECT key, block_id, doc_id FROM seen WHERE key IN ({ph})", keys)}
        for k in keys:
            if k in hits:
                if self._merge(doc, *hits[k]):
                    return False
                self.router.execute("DELETE FROM seen WHERE key=?", (k,))  # stale entry: target is gone

        if not doc.lang or doc.quality is None:
            lang, quality = _analyse(body)
            doc.lang = doc.lang or lang
            if doc.quality is None:
                doc.quality = quality
        doc.text_status = doc.text_status or _status(body)

        layer = layer or pick_layer(doc, topic)
        bid, con = self._block(layer, topic)
        summary = doc.summary[:2000]
        cur = con.execute(
            "INSERT INTO docs(url,title,source,kind,published,authors,categories,license,pdf_url,citations,"
            "score,tier,summary,body,sha,lang,quality,added_at,title_key,text_status) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (doc.url, doc.title, doc.source, doc.kind, doc.published, json.dumps(doc.authors),
             json.dumps(doc.categories), doc.license, doc.pdf_url, doc.citations, doc.score, doc.tier,
             summary, compress(body.encode()), sha, doc.lang, doc.quality, _now(), tkey, doc.text_status),
        )
        did = cur.lastrowid
        con.execute("INSERT INTO fts(rowid,title,summary,body) VALUES(?,?,?,?)", (did, doc.title, summary, body if self.index_body else ""))

        # router: seen keys + the block's term profile (title+summary weighted)
        self.router.executemany("INSERT OR IGNORE INTO seen VALUES(?,?,?)", [(k, bid, did) for k in keys])
        tf = _profile(doc.title, summary, doc.categories)
        self.router.executemany(
            "INSERT INTO block_terms VALUES(?,?,?) ON CONFLICT(block_id,term) DO UPDATE SET tf=tf+excluded.tf",
            [(bid, t, c) for t, c in tf.items()],
        )
        self.router.execute("UPDATE blocks SET docs=docs+1 WHERE id=?", (bid,))
        return True

    def _merge(self, doc: Document, bid: int, did: int) -> bool:
        """Fill gaps of the existing row from a duplicate. False if the existing row no longer exists.
        (The stored summary is updated but the FTS index is not re-indexed for it.)"""
        path = self._path_of(bid)
        if path is None:
            return False
        con = self._open(bid, path)
        r = con.execute("SELECT license,pdf_url,summary,citations,published,text_status FROM docs WHERE id=?",
                        (did,)).fetchone()
        if r is None:
            return False
        lic, pdf, summ, cit, pub, status = r
        upd = {}
        if doc.text and _status(doc.text) == "full" and status != "full":
            # the duplicate brings real full text where we only had an abstract: upgrade the body
            if self._replace_body(con, did, doc.text, "merge"):
                self.last_merge_count += 1
        if not lic and doc.license:
            upd["license"] = doc.license
        if not pdf and doc.pdf_url:
            upd["pdf_url"] = doc.pdf_url
        if not summ and doc.summary:
            upd["summary"] = doc.summary[:2000]
        if not pub and doc.published:
            upd["published"] = doc.published
        if doc.citations is not None and (cit is None or doc.citations > cit):
            upd["citations"] = doc.citations
        if upd:
            con.execute(f"UPDATE docs SET {','.join(k + '=?' for k in upd)} WHERE id=?", [*upd.values(), did])
            self.last_merge_count += 1
        return True

    def _replace_body(self, con: sqlite3.Connection, did: int, text: str, reason: str) -> bool:
        """Swap a doc's body (no commit): records the old one in `history`, reindexes FTS, recomputes
        sha / lang / quality / text_status and moves the doc's 'sha:' seen key. False if unchanged."""
        r = con.execute("SELECT title,summary,body,sha FROM docs WHERE id=?", (did,)).fetchone()
        text = (text or "").strip()
        if r is None or not text:
            return False
        title, summary, old_body, old_sha = r
        new_sha = _sha(text)
        if new_sha == old_sha:
            return False
        old_text = decompress(old_body).decode()
        con.execute("INSERT INTO history(doc_id,ts,reason,title,summary,body,sha) VALUES(?,?,?,?,?,?,?)",
                    (did, _now(), reason, title, summary, old_body, old_sha))
        try:
            con.execute("INSERT INTO fts(fts,rowid,title,summary,body) VALUES('delete',?,?,?,?)",
                        (did, title, summary or "", old_text if self.index_body else ""))
        except sqlite3.DatabaseError:
            pass
        con.execute("INSERT INTO fts(rowid,title,summary,body) VALUES(?,?,?,?)",
                    (did, title, summary or "", text if self.index_body else ""))
        lang, quality = _analyse(text)
        con.execute("UPDATE docs SET body=?, sha=?, lang=?, quality=?, text_status=? WHERE id=?",
                    (compress(text.encode()), new_sha, lang, quality, _status(text), did))
        bid = next((b for b, c in self._blocks.items() if c is con), None)
        if bid is not None:
            if old_sha:
                self.router.execute("DELETE FROM seen WHERE key=? AND block_id=? AND doc_id=?",
                                    ("sha:" + old_sha, bid, did))
            self.router.execute("INSERT OR IGNORE INTO seen VALUES(?,?,?)", ("sha:" + new_sha, bid, did))
        return True

    def update_text(self, ref: str, text: str) -> bool:
        """Replace the stored body of a doc (ref = URL / seen-key / arXiv id, like get_doc). Reindexes
        FTS, recomputes sha, quality, lang and text_status, swaps its 'sha:' seen key and records the
        previous body in the version history. False if not found, text empty or body unchanged."""
        self._rw()
        loc = self._locate(ref)
        if not loc:
            return False
        bid, path, did = loc
        try:
            ok = self._replace_body(self._open(bid, path), did, text, "update_text")
            self._commit()
        except BaseException:
            self._rollback()
            raise
        return ok

    def doc_history(self, ref: str) -> list[dict]:
        """Earlier versions of a doc's body, oldest first: dicts with ts, reason, sha, chars."""
        loc = self._locate(ref)
        if not loc:
            return []
        bid, path, did = loc
        rows = self._open(bid, path).execute(
            "SELECT ts,reason,sha,body FROM history WHERE doc_id=? ORDER BY id", (did,)).fetchall()
        return [dict(ts=ts, reason=reason, sha=sha, chars=len(decompress(body).decode()))
                for ts, reason, sha, body in rows]

    def _ref_key(self, ref: str) -> str:
        ref = (ref or "").strip()
        if not ref:
            return ""
        if re.match(r"^(arxiv|doi|url|sha|title):", ref):
            return ref
        if re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", ref):
            return "arxiv:" + ref.split("v")[0]
        return _key_for_url(canonical_url(ref))

    def knows(self, ref_or_doc) -> bool:
        """True if the store already has a doc with this URL / canonical key (Document or string) or
        the same paper title key. Only router `seen` lookups: no block is opened."""
        if isinstance(ref_or_doc, str):
            keys = [self._ref_key(ref_or_doc)]
            if "://" not in ref_or_doc and not re.match(r"^\w+:", ref_or_doc.strip()):
                tk = title_key(ref_or_doc)
                if tk:
                    keys.append("title:" + tk)
        else:
            keys = [_key_for_url(canonical_url(ref_or_doc.url or ""))] if ref_or_doc.url else []
            if (ref_or_doc.kind or "paper") == "paper":
                tk = title_key(clean_title(ref_or_doc.title))
                if tk:
                    keys.append("title:" + tk)
        keys = [k for k in keys if k]
        if not keys:
            return False
        ph = ",".join("?" * len(keys))
        return self.router.execute(f"SELECT 1 FROM seen WHERE key IN ({ph}) LIMIT 1", keys).fetchone() is not None

    # -- labels (feedback for the learned ranker) ----------------------------
    def set_label(self, url: str, label: int) -> None:
        """+1 good, -1 bad, 0 clears the label."""
        self._rw()
        if label not in (-1, 0, 1):
            raise ValueError("label must be -1, 0 or 1")
        u = canonical_url(url)
        if label == 0:
            self.router.execute("DELETE FROM labels WHERE url=?", (u,))
        else:
            self.router.execute("INSERT OR REPLACE INTO labels VALUES(?,?,?)", (u, label, time.time()))
        self.router.commit()

    def get_labels(self) -> dict[str, int]:
        return {u: lab for u, lab in self.router.execute("SELECT url,label FROM labels ORDER BY url")}

    # -- embeddings ----------------------------------------------------------
    def put_embedding(self, block: str, doc_id: int, blob: bytes) -> None:
        """Store a vector for doc `doc_id` of block path `block` (as returned in iter_docs 'block')."""
        self._rw()
        bid = self.router.execute("SELECT id FROM blocks WHERE path=?", (block,)).fetchone()
        if bid is None:
            raise KeyError(f"unknown block {block}")
        con = self._open(bid[0], block)
        con.execute("INSERT OR REPLACE INTO emb(doc_id, vec) VALUES(?,?)", (doc_id, bytes(blob)))
        con.commit()

    def iter_embeddings(self, layer: str | None = None):
        """Yield (block_path, doc_id, url, blob) for every stored vector (optionally one layer)."""
        for bid, path in self._all_blocks(layer):
            rows = self._open(bid, path).execute(
                "SELECT d.id, d.url, e.vec FROM emb e JOIN docs d ON d.id=e.doc_id ORDER BY d.id").fetchall()
            for did, url, vec in rows:
                yield path, did, url, vec

    def missing_embeddings(self, limit: int | None = None) -> list[tuple[str, int]]:
        """(block_path, doc_id) of docs that have no vector yet, in block/id order."""
        out: list[tuple[str, int]] = []
        for bid, path in self._all_blocks():
            rows = self._open(bid, path).execute(
                "SELECT d.id FROM docs d LEFT JOIN emb e ON e.doc_id=d.id WHERE e.doc_id IS NULL ORDER BY d.id")
            for (did,) in rows:
                out.append((path, did))
                if limit is not None and len(out) >= limit:
                    return out
        return out

    # -- read ---------------------------------------------------------------
    def route(self, query: str, k: int = 3, layer: str | None = None) -> list[tuple[int, str, float]]:
        """Top-k gating: score each block by TF-IDF overlap between query and block profile."""
        q = set(terms(query))
        blocks = self.router.execute(
            "SELECT id, path, layer FROM blocks" + (" WHERE layer=?" if layer else ""), (layer,) if layer else ()
        ).fetchall()
        if not blocks or not q:
            return [(b[0], b[1], 0.0) for b in blocks[:k]]
        n = len(blocks)
        ph = ",".join("?" * len(q))
        df = dict(self.router.execute(f"SELECT term, COUNT(*) FROM block_terms WHERE term IN ({ph}) GROUP BY term", list(q)))
        scored = []
        for bid, path, _ in blocks:
            rows = self.router.execute(f"SELECT term, tf FROM block_terms WHERE block_id=? AND term IN ({ph})", [bid, *q])
            total = self.router.execute("SELECT COALESCE(SUM(tf),1) FROM block_terms WHERE block_id=?", (bid,)).fetchone()[0]
            s = sum((1 + math.log(tf)) * math.log(1 + n / df[t]) for t, tf in rows) / math.log(2 + total)
            scored.append((bid, path, s))
        scored.sort(key=lambda x: -x[2])
        hits = [b for b in scored if b[2] > 0]
        return (hits or scored)[:k]

    def search(self, query: str, k_blocks: int = 3, limit: int = 10, layer: str | None = None) -> list[dict]:
        fts_q = " OR ".join(f'"{t}"' for t in terms(query)) or '""'
        results = []
        for bid, path, gate in self.route(query, k_blocks, layer):
            con = self._open(bid, path)
            rows = con.execute(
                "SELECT d.id, d.title, d.url, d.source, d.kind, d.score, d.tier, d.summary, bm25(fts) AS r "
                "FROM fts JOIN docs d ON d.id = fts.rowid WHERE fts MATCH ? ORDER BY r LIMIT ?",
                (fts_q, limit),
            ).fetchall()
            for did, title, url, source, kind, score, tier, summary, r in rows:
                results.append(dict(block=path, doc_id=did, title=title, url=url, source=source, kind=kind,
                                    score=score, tier=tier, summary=summary, rank=-r + 0.5 * gate + 0.1 * (score or 0)))
        results.sort(key=lambda x: -x["rank"])
        return results[:limit]

    def get_text(self, block_path: str, doc_id: int) -> str:
        bid = self.router.execute("SELECT id FROM blocks WHERE path=?", (block_path,)).fetchone()[0]
        row = self._open(bid, block_path).execute("SELECT body FROM docs WHERE id=?", (doc_id,)).fetchone()
        return decompress(row[0]).decode() if row else ""

    def iter_docs(self, layer: str | None = None, *, source: str | None = None, kind: str | None = None,
                  tier: str | None = None, min_score: float | None = None, license: str | None = None,
                  topic: str | None = None, text_status: str | None = None):
        """Yield stored documents as dicts (for exporting a training corpus). Keyword filters are ANDed;
        `topic` matches the block topic (slugified), `license` is a case-insensitive exact match,
        `min_score` keeps score >= min_score (unscored docs are excluded), `text_status` is 'full' or 'abstract'."""
        where, args = [], []
        for col, val in (("source", source), ("kind", kind), ("tier", tier)):
            if val is not None:
                where.append(f"{col}=?")
                args.append(val)
        if min_score is not None:
            where.append("score>=?")
            args.append(min_score)
        if license is not None:
            where.append("LOWER(COALESCE(license,''))=LOWER(?)")
            args.append(license)
        if text_status is not None:
            where.append("COALESCE(text_status,'')=?")
            args.append(text_status)
        sql = f"SELECT {_DOC_COLS} FROM docs" + (" WHERE " + " AND ".join(where) if where else "")
        blocks = self._all_blocks(layer)
        if topic is not None:
            slug = slugify(topic)
            ids = {r[0] for r in self.router.execute("SELECT id FROM blocks WHERE topic=?", (slug,))}
            blocks = [b for b in blocks if b[0] in ids]
        for bid, path in blocks:
            for row in self._open(bid, path).execute(sql, args):
                yield _row_dict(path, row)

    def _locate(self, ref: str) -> tuple[int, str, int] | None:
        """Find (block_id, path, doc_id) from a URL, a seen-key (arxiv:/doi:/url:/sha:/title:) or a bare arXiv id."""
        ref = (ref or "").strip()
        if not ref:
            return None
        if re.match(r"^(arxiv|doi|url|sha|title):", ref):
            key = ref
        elif re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", ref):
            key = "arxiv:" + ref.split("v")[0]
        else:
            key = _key_for_url(canonical_url(ref))
        r = self.router.execute("SELECT block_id, doc_id FROM seen WHERE key=?", (key,)).fetchone()
        if r:
            path = self._path_of(r[0])
            if path and self._open(r[0], path).execute("SELECT 1 FROM docs WHERE id=?", (r[1],)).fetchone():
                return r[0], path, r[1]
        for url in {ref, canonical_url(ref)}:  # fallback: scan for the literal URL
            for bid, path in self._all_blocks():
                row = self._open(bid, path).execute("SELECT id FROM docs WHERE url=?", (url,)).fetchone()
                if row:
                    return bid, path, row[0]
        return None

    def iter_meta(self):
        """Every stored document's catalogue fields (no full text, so it's fast), with its block topic."""
        topics = dict(self.router.execute("SELECT id, topic FROM blocks").fetchall())
        cols = "url,title,source,kind,published,license,score,tier,summary,authors,citations,added_at,text_status"
        for bid, path in self._all_blocks():
            con = self._open(bid, path)
            for r in con.execute(f"SELECT {cols} FROM docs"):
                d = dict(zip(cols.split(","), r))
                d["topic"] = topics.get(bid) or ""
                yield d

    def pdf_info(self, url: str) -> tuple[str, str]:
        """(pdf_url, published) for a stored document, or ('', '') if unknown."""
        loc = self._locate(url)
        if not loc:
            return "", ""
        bid, path, did = loc
        row = self._open(bid, path).execute("SELECT pdf_url, published FROM docs WHERE id=?", (did,)).fetchone()
        return (row[0] or "", row[1] or "") if row else ("", "")

    def get_doc(self, url: str) -> dict | None:
        """Full record (same keys as iter_docs, incl. text) for a URL / key / arXiv id, or None."""
        loc = self._locate(url)
        if not loc:
            return None
        bid, path, did = loc
        row = self._open(bid, path).execute(f"SELECT {_DOC_COLS} FROM docs WHERE id=?", (did,)).fetchone()
        return _row_dict(path, row) if row else None

    def stats(self) -> dict:
        blocks = self.router.execute("SELECT layer, topic, docs, path FROM blocks ORDER BY layer, topic").fetchall()
        size = sum(p.stat().st_size for p in self.root.rglob("*.sqlite*") if p.is_file())
        raw = comp = 0
        by = {c: Counter() for c in ("source", "license", "tier", "lang", "text_status")}
        for _, _, _, path in blocks:
            bid = self.router.execute("SELECT id FROM blocks WHERE path=?", (path,)).fetchone()[0]
            con = self._open(bid, path)
            for (b,) in con.execute("SELECT body FROM docs"):
                raw += len(decompress(b))
                comp += len(b)
            for col, ctr in by.items():
                for val, n in con.execute(f"SELECT COALESCE({col},''), COUNT(*) FROM docs GROUP BY 1"):
                    ctr[val] += n
        return dict(blocks=[dict(layer=l, topic=t, docs=d) for l, t, d, _ in blocks],
                    total_docs=sum(b[2] for b in blocks), disk_bytes=size, raw_text_bytes=raw, compressed_text_bytes=comp,
                    by_source=dict(by["source"]), by_license=dict(by["license"]),
                    by_tier=dict(by["tier"]), by_lang=dict(by["lang"]),
                    by_text_status=dict(by["text_status"]))

    # -- maintenance --------------------------------------------------------
    def verify(self) -> list[str]:
        """Return a list of problems (empty = healthy)."""
        self._commit()
        problems: list[str] = []
        r = self.router.execute("PRAGMA integrity_check").fetchone()[0]
        if r != "ok":
            problems.append(f"router: integrity_check: {r}")

        for bid, path in self._all_blocks():
            if not (self.root / path).exists():
                problems.append(f"{path}: block file missing")
                continue
            con = self._open(bid, path)
            r = con.execute("PRAGMA integrity_check").fetchone()[0]
            if r != "ok":
                problems.append(f"{path}: integrity_check: {r}")
            ids = {x[0] for x in con.execute("SELECT id FROM docs")}
            n_fts = con.execute("SELECT COUNT(*) FROM fts_docsize").fetchone()[0]
            if n_fts != len(ids):
                problems.append(f"{path}: fts has {n_fts} rows but docs has {len(ids)}")
            declared = self.router.execute("SELECT docs FROM blocks WHERE id=?", (bid,)).fetchone()[0]
            if declared != len(ids):
                problems.append(f"{path}: router says {declared} docs but block has {len(ids)}")
            dangling = [d for (d,) in self.router.execute("SELECT doc_id FROM seen WHERE block_id=?", (bid,))
                        if d not in ids]
            if dangling:
                problems.append(f"{path}: {len(dangling)} seen entries point to missing docs")
        orphans = self.router.execute(
            "SELECT COUNT(*) FROM seen WHERE block_id NOT IN (SELECT id FROM blocks)").fetchone()[0]
        if orphans:
            problems.append(f"{orphans} seen entries point to unknown blocks")

        return problems

    def repair_counts(self) -> int:
        """Set each block's router doc count to the real number. Returns how many blocks were fixed."""
        self._rw()
        fixed = 0
        for bid, path in self._all_blocks():
            if not (self.root / path).exists():
                continue
            n = self._open(bid, path).execute("SELECT COUNT(*) FROM docs").fetchone()[0]
            cur = self.router.execute("UPDATE blocks SET docs=? WHERE id=? AND docs IS NOT ?", (n, bid, n))
            fixed += cur.rowcount
        self.router.commit()
        return fixed

    def _disk_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.root.rglob("*.sqlite*") if p.is_file())

    def compact(self) -> int:
        """VACUUM every database and optimise each FTS index. Returns bytes saved (>= 0)."""
        self._rw()
        self._commit()
        before = self._disk_bytes()
        for bid, path in self._all_blocks():
            con = self._open(bid, path)
            con.execute("INSERT INTO fts(fts) VALUES('optimize')")
            con.commit()
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            con.execute("VACUUM")
        self.router.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.router.execute("VACUUM")
        return max(0, before - self._disk_bytes())

    def backup(self, dest_zip) -> Path:
        """Consistent snapshot (sqlite backup API) of router + all blocks into a zip."""
        self._commit()
        dest = Path(dest_zip)
        dest.parent.mkdir(parents=True, exist_ok=True)
        files = [("router.sqlite", self.router)] + [(p, self._open(b, p)) for b, p in self._all_blocks()
                                                    if (self.root / p).exists()]
        with tempfile.TemporaryDirectory() as td, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            for i, (rel, src) in enumerate(files):
                tmp = Path(td) / f"{i}.sqlite"
                out = sqlite3.connect(tmp)
                try:
                    src.backup(out)
                finally:
                    out.close()
                z.write(tmp, rel)
        return dest

    def restore(self, src_zip, force: bool = False) -> int:
        """Replace this store's contents with a backup zip. Refuses to overwrite a non-empty store unless
        force=True. Returns the number of databases restored."""
        self._rw()
        with zipfile.ZipFile(src_zip) as z:
            names = [n for n in z.namelist() if n.endswith(".sqlite")]
            if "router.sqlite" not in names:
                raise ValueError(f"{src_zip} is not an infocollector backup (no router.sqlite)")
            for n in names:
                if n.startswith(("/", "\\")) or ".." in Path(n).parts or ":" in n:
                    raise ValueError(f"unsafe path in backup: {n}")
            current = self.router.execute("SELECT COALESCE(SUM(docs),0) FROM blocks").fetchone()[0]
            if current and not force:
                raise FileExistsError(f"store already holds {current} documents; pass force=True to overwrite")
            self.close()
            for p in list(self.root.rglob("*.sqlite*")):
                p.unlink()
            for n in names:
                target = self.root / n
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(n))
        self.router = self._open_router()
        return len(names)

    def _delete_doc(self, bid: int, path: str, did: int) -> bool:
        """Remove one doc and its router footprint (no commit)."""
        con = self._open(bid, path)
        r = con.execute("SELECT title,summary,body,categories FROM docs WHERE id=?", (did,)).fetchone()
        if r is None:
            return False
        title, summary, body, cats = r
        con.execute("DELETE FROM docs WHERE id=?", (did,))
        con.execute("DELETE FROM emb WHERE doc_id=?", (did,))
        con.execute("DELETE FROM history WHERE doc_id=?", (did,))
        try:  # contentless FTS5 needs the original values to delete
            con.execute("INSERT INTO fts(fts,rowid,title,summary,body) VALUES('delete',?,?,?,?)",
                        (did, title, summary or "", decompress(body).decode() if self.index_body else ""))
        except sqlite3.DatabaseError:
            pass
        try:
            categories = json.loads(cats) if cats else []
        except ValueError:
            categories = []
        tf = _profile(title or "", summary or "", categories)
        self.router.executemany("UPDATE block_terms SET tf=tf-? WHERE block_id=? AND term=?",
                                [(c, bid, t) for t, c in tf.items()])
        self.router.execute("DELETE FROM block_terms WHERE block_id=? AND tf<=0", (bid,))
        # seen keys for the doc are deleted too, so it can be collected again later
        self.router.execute("DELETE FROM seen WHERE block_id=? AND doc_id=?", (bid, did))
        self.router.execute("UPDATE blocks SET docs=MAX(docs-1,0) WHERE id=?", (bid,))
        return True

    def remove(self, url_or_key: str) -> bool:
        """Delete one document (by URL, seen-key or arXiv id). Its seen keys are removed as well."""
        self._rw()
        loc = self._locate(url_or_key)
        if not loc:
            return False
        ok = self._delete_doc(*loc)
        self._commit()
        return ok

    def prune(self, min_score: float | None = None, source: str | None = None,
              license_not_in=None, dry_run: bool = True) -> list[dict]:
        """Select docs matching ALL given criteria (score < min_score, source == source, license not in
        `license_not_in`; unscored docs are never matched by min_score) and delete them unless dry_run.
        Returns the matched docs as small dicts. At least one criterion is required."""
        if not dry_run:
            self._rw()
        if min_score is None and source is None and license_not_in is None:
            raise ValueError("prune needs at least one of min_score, source, license_not_in")
        where, args = [], []
        if min_score is not None:
            where.append("score IS NOT NULL AND score<?")
            args.append(min_score)
        if source is not None:
            where.append("source=?")
            args.append(source)
        if license_not_in is not None:
            lic = [x.strip().lower() for x in license_not_in]
            where.append(f"LOWER(COALESCE(license,'')) NOT IN ({','.join('?' * len(lic))})" if lic else "1")
            args.extend(lic)
        sql = "SELECT id,url,title,source,score,license FROM docs WHERE " + " AND ".join(where)
        hits = []
        for bid, path in self._all_blocks():
            for did, url, title, src, score, lic_ in self._open(bid, path).execute(sql, args).fetchall():
                hits.append(dict(block=path, id=did, url=url, title=title, source=src, score=score,
                                 license=lic_, _bid=bid))
        if not dry_run:
            for h in hits:
                self._delete_doc(h["_bid"], h["block"], h["id"])
            self._commit()
        for h in hits:
            h.pop("_bid")
        return hits

    def dedupe_existing(self, dry_run: bool = True) -> list[dict]:
        """Find papers across blocks that share a title key (backfilling title_key on old rows), keep the
        highest-scoring one and remove the rest. Returns the removed (or, in dry-run, removable) docs."""
        if not dry_run:
            self._rw()
        groups: dict[str, list[tuple]] = {}
        for bid, path in self._all_blocks():
            con = self._open(bid, path)
            for did, url, title, kind, score, tkey in con.execute(
                    "SELECT id,url,title,kind,score,title_key FROM docs").fetchall():
                if not tkey:
                    tkey = title_key(title) if kind == "paper" else ""
                    if tkey and not dry_run:
                        con.execute("UPDATE docs SET title_key=? WHERE id=?", (tkey, did))
                if tkey:
                    groups.setdefault(tkey, []).append((-(score if score is not None else -1), path, did, bid, url, title))
        removed = []
        for tkey, items in groups.items():
            if len(items) < 2:
                continue
            items.sort(key=lambda x: (x[0], x[1], x[2]))
            keep = items[0]
            for _, path, did, bid, url, title in items[1:]:
                removed.append(dict(block=path, id=did, url=url, title=title, kept_url=keep[4]))
                if not dry_run:
                    self._delete_doc(bid, path, did)
            if not dry_run:
                self.router.execute("INSERT OR IGNORE INTO seen VALUES(?,?,?)", ("title:" + tkey, keep[3], keep[2]))
        if not dry_run:
            self._commit()
        return removed

    # -- negative cache -----------------------------------------------------
    def mark_failed(self, url: str, reason: str = "") -> None:
        self._rw()
        self.router.execute("INSERT OR REPLACE INTO failed VALUES(?,?,?)", (canonical_url(url), time.time(), reason))
        self.router.commit()

    def is_failed(self, url: str, max_age_days: float = 14) -> bool:
        r = self.router.execute("SELECT ts FROM failed WHERE url=?", (canonical_url(url),)).fetchone()
        return bool(r) and (time.time() - r[0]) <= max_age_days * 86400

    def failed(self) -> list[dict]:
        return [dict(url=u, ts=t, reason=r) for u, t, r in
                self.router.execute("SELECT url,ts,reason FROM failed ORDER BY ts DESC")]

    def clear_failed(self) -> int:
        self._rw()
        n = self.router.execute("DELETE FROM failed").rowcount
        self.router.commit()
        return n

    # -- crawl checkpoints --------------------------------------------------
    def mark_visited(self, site: str, topic: str, url: str) -> None:
        self._rw()
        self.router.execute("INSERT OR REPLACE INTO visited VALUES(?,?,?,?)", (site, topic, url, time.time()))
        self.router.commit()

    def visited(self, site: str, topic: str) -> set[str]:
        return {r[0] for r in self.router.execute("SELECT url FROM visited WHERE site=? AND topic=?", (site, topic))}

    def clear_visited(self, site: str | None = None, topic: str | None = None) -> int:
        self._rw()
        where, args = [], []
        if site is not None:
            where.append("site=?")
            args.append(site)
        if topic is not None:
            where.append("topic=?")
            args.append(topic)
        n = self.router.execute("DELETE FROM visited" + (" WHERE " + " AND ".join(where) if where else ""), args).rowcount
        self.router.commit()
        return n

    # -- topics & runs ------------------------------------------------------
    def record_topic_run(self, topic: str, docs_added: int = 0, options: dict | None = None) -> None:
        self._rw()
        opts = json.dumps(options) if options is not None else None
        self.router.execute(
            "INSERT INTO topics(topic,last_run,runs,docs_added,options) VALUES(?,?,1,?,?) "
            "ON CONFLICT(topic) DO UPDATE SET last_run=excluded.last_run, runs=runs+1, "
            "docs_added=docs_added+excluded.docs_added, options=COALESCE(excluded.options, options)",
            (topic, _now(), docs_added, opts))
        self.router.commit()

    def list_topics(self) -> list[dict]:
        out = []
        for topic, last, runs, added, opts in self.router.execute(
                "SELECT topic,last_run,runs,docs_added,options FROM topics ORDER BY topic"):
            out.append(dict(topic=topic, last_run=last, runs=runs, docs_added=added,
                            options=json.loads(opts) if opts else {}))
        return out

    def start_run(self, topic: str, sources=()) -> int:
        self._rw()
        srcs = json.dumps(list(sources) if not isinstance(sources, str) else [sources])
        cur = self.router.execute("INSERT INTO runs(started,topic,sources,status) VALUES(?,?,?,'running')",
                                  (_now(), topic, srcs))
        self.router.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, added: int = 0, fetched: int = 0, status: str = "ok", notes: str = "") -> None:
        self._rw()
        self.router.execute("UPDATE runs SET finished=?, added=?, fetched=?, status=?, notes=? WHERE id=?",
                            (_now(), added, fetched, status, notes, run_id))
        self.router.commit()

    def list_runs(self, limit: int = 20) -> list[dict]:
        rows = self.router.execute(
            "SELECT id,started,finished,topic,sources,added,fetched,status,notes FROM runs ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()
        return [dict(id=i, started=s, finished=f, topic=t, sources=json.loads(src) if src else [],
                     added=a, fetched=fe, status=st, notes=n) for i, s, f, t, src, a, fe, st, n in rows]

    # -- fingerprint & snapshots ---------------------------------------------
    def fingerprint(self) -> str:
        """Deterministic sha256 over every doc's (url, sha), sorted. Reads only those two columns."""
        pairs = []
        for bid, path in self._all_blocks():
            pairs.extend(self._open(bid, path).execute("SELECT url, COALESCE(sha,'') FROM docs"))
        h = hashlib.sha256()
        for url, sha in sorted(pairs):
            h.update(f"{url}\t{sha}\n".encode())
        return h.hexdigest()

    def _identities(self) -> dict[str, str]:
        """{stable doc key: url}. The key is the canonical id of the URL (arxiv:/doi:/url:), so a doc
        whose text was later updated is still the *same* doc across snapshots."""
        out: dict[str, str] = {}
        for bid, path in self._all_blocks():
            for (url,) in self._open(bid, path).execute("SELECT url FROM docs ORDER BY id"):
                out.setdefault(_key_for_url(url or ""), url)
        return out

    def snapshot_create(self, name: str) -> str:
        """Record the current set of docs under `name` (replacing an older snapshot of that name).
        Returns the store fingerprint."""
        self._rw()
        name = (name or "").strip()
        if not name:
            raise ValueError("snapshot name required")
        ids = self._identities()
        fp = self.fingerprint()
        self.router.execute("DELETE FROM snapshot_docs WHERE name=?", (name,))
        self.router.executemany("INSERT INTO snapshot_docs VALUES(?,?,?)", [(name, k, u) for k, u in ids.items()])
        self.router.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?)", (name, _now(), fp, len(ids)))
        self.router.commit()
        return fp

    def snapshot_list(self) -> list[dict]:
        return [dict(name=n, ts=t, fingerprint=f, n=c) for n, t, f, c in self.router.execute(
            "SELECT name,ts,fingerprint,n FROM snapshots ORDER BY ts, name")]

    def snapshot_diff(self, a: str, b: str) -> dict:
        """Docs added / removed going from snapshot `a` to snapshot `b`, as sorted URL lists."""
        def load(name):
            if not self.router.execute("SELECT 1 FROM snapshots WHERE name=?", (name,)).fetchone():
                raise KeyError(f"no such snapshot: {name}")
            return dict(self.router.execute("SELECT key, url FROM snapshot_docs WHERE name=?", (name,)))

        da, db = load(a), load(b)
        return dict(added=sorted(db[k] for k in db if k not in da), removed=sorted(da[k] for k in da if k not in db))

    # -- eviction ---------------------------------------------------------------
    def evict(self, max_mb: float, dry_run: bool = True) -> list[dict]:
        """If raw + compressed text bytes exceed `max_mb` (x 1e6), pick docs to remove: lowest score
        first (unscored count as lowest), then oldest added_at, until the total fits. Deletes them
        (with their seen keys, vectors and history) unless dry_run. Returns the removed docs."""
        if not dry_run:
            self._rw()
        budget = max_mb * 1e6
        docs, total = [], 0
        for bid, path in self._all_blocks():
            for did, url, title, source, score, added, body in self._open(bid, path).execute(
                    "SELECT id,url,title,source,score,COALESCE(added_at,''),body FROM docs"):
                size = len(body) + len(decompress(body))
                total += size
                docs.append((score if score is not None else -1.0, added, path, did, bid, url, title, source, size))
        docs.sort(key=lambda d: d[:4])
        out = []
        for score, added, path, did, bid, url, title, source, size in docs:
            if total <= budget:
                break
            total -= size
            out.append(dict(block=path, id=did, url=url, title=title, source=source,
                            score=None if score == -1.0 else score, added_at=added, bytes=size))
            if not dry_run:
                self._delete_doc(bid, path, did)
        if not dry_run:
            self._commit()
        return out

    # -- import / merge / reindex -------------------------------------------------
    def import_jsonl(self, path) -> tuple[int, int]:
        """Add docs from a JSONL file in the iter_docs/export format (url, title, source, kind, published,
        license, score, tier, summary, text, [authors], [lang], [quality]). Topic = `topic`, else the block
        topic from `block` (layers/<layer>/<topic>.sqlite), else 'imported'; the layer comes from
        pick_layer. Returns (added, skipped): skipped = bad lines + duplicates."""
        self._rw()
        added = skipped = 0
        batch: list[tuple[Document, str]] = []

        def flush():
            nonlocal added, skipped
            n = self.add_many(batch)
            added += n
            skipped += len(batch) - n
            batch.clear()

        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                    if not isinstance(r, dict) or not r.get("url") or not r.get("title"):
                        raise ValueError("missing url/title")
                    topic = r.get("topic") or (Path(r["block"]).stem if r.get("block") else "") or "imported"
                    score, quality = r.get("score"), r.get("quality")
                    doc = Document(
                        url=str(r["url"]), title=str(r["title"]), source=str(r.get("source") or "imported"),
                        text=str(r.get("text") or ""), summary=str(r.get("summary") or ""),
                        authors=[str(a) for a in r.get("authors") or []], published=str(r.get("published") or ""),
                        kind=str(r.get("kind") or "paper"), license=str(r.get("license") or ""),
                        score=float(score) if score is not None else None, tier=str(r.get("tier") or ""),
                        lang=str(r.get("lang") or ""), quality=float(quality) if quality is not None else None,
                        text_status=str(r.get("text_status") or ""))
                except (ValueError, TypeError):
                    skipped += 1
                    continue
                batch.append((doc, topic))
                if len(batch) >= 500:
                    flush()
        flush()
        return added, skipped

    def _iter_documents(self):
        """Yield (Document, topic, layer) for every stored doc, with all metadata (used by merge_from)."""
        info = {p: (lay, top) for p, lay, top in self.router.execute("SELECT path, layer, topic FROM blocks")}
        for bid, path in self._all_blocks():
            layer, topic = info.get(path, ("general", "imported"))
            for (url, title, source, kind, published, authors, cats, lic, pdf, cit, score, tier, summary, body,
                 lang, quality, status) in self._open(bid, path).execute(
                    "SELECT url,title,source,kind,published,authors,categories,license,pdf_url,citations,score,"
                    "tier,summary,body,lang,quality,text_status FROM docs ORDER BY id"):
                yield Document(
                    url=url, title=title or "", source=source or "", text=decompress(body).decode(),
                    summary=summary or "", authors=json.loads(authors) if authors else [],
                    published=published or "", kind=kind or "paper", categories=json.loads(cats) if cats else [],
                    license=lic or "", pdf_url=pdf or "", citations=cit, score=score, tier=tier or "",
                    lang=lang or "", quality=quality, text_status=status or ""), topic, layer

    def merge_from(self, other_root) -> dict:
        """Copy docs (and labels) from another store directory, opened read-only, keeping their layer and
        topic and honouring dedupe. Returns {'added': n, 'skipped': n (duplicates)}."""
        self._rw()
        other_root = Path(other_root)
        if other_root.resolve() == self.root.resolve():
            raise ValueError("cannot merge a store into itself")
        src = LayeredStore(other_root, read_only=True)
        added = skipped = 0
        try:
            batch = []

            def flush():
                nonlocal added, skipped
                n = self.add_many(batch)
                added += n
                skipped += len(batch) - n
                batch.clear()

            for doc, topic, layer in src._iter_documents():
                batch.append((doc, topic, layer))
                if len(batch) >= 500:
                    flush()
            flush()
            for u, lab, ts in src.router.execute("SELECT url,label,ts FROM labels"):
                self.router.execute("INSERT OR IGNORE INTO labels VALUES(?,?,?)", (u, lab, ts))
            self.router.commit()
        finally:
            src.close()
        return dict(added=added, skipped=skipped)

    def reindex(self) -> int:
        """Rebuild every block's FTS index (honouring `index_body`) and the router's block_terms and doc
        counts from the docs themselves. Returns the number of docs reindexed."""
        self._rw()
        self._commit()
        n = 0
        for bid, path in self._all_blocks():
            if not (self.root / path).exists():
                continue
            con = self._open(bid, path)
            con.execute("DROP TABLE IF EXISTS fts")
            con.execute("CREATE VIRTUAL TABLE fts USING fts5(title, summary, body, content='', tokenize='porter')")
            tf: Counter = Counter()
            count = 0
            for did, title, summary, body, cats in con.execute(
                    "SELECT id,title,summary,body,categories FROM docs ORDER BY id").fetchall():
                text = decompress(body).decode() if self.index_body else ""
                con.execute("INSERT INTO fts(rowid,title,summary,body) VALUES(?,?,?,?)",
                            (did, title or "", summary or "", text))
                try:
                    categories = json.loads(cats) if cats else []
                except ValueError:
                    categories = []
                tf.update(_profile(title or "", summary or "", categories))
                count += 1
            con.commit()
            self.router.execute("DELETE FROM block_terms WHERE block_id=?", (bid,))
            self.router.executemany("INSERT INTO block_terms VALUES(?,?,?)", [(bid, t, c) for t, c in tf.items()])
            self.router.execute("UPDATE blocks SET docs=? WHERE id=?", (count, bid))
            n += count
        self.router.commit()
        return n

    # -- gc ----------------------------------------------------------------------
    def gc(self, min_age_s: float = 3600.0) -> dict:
        """Delete leftovers that are safe to lose: `*.tmp` / `*.part` / `*.lock` files older than
        `min_age_s` under the store dir and the sibling `cache/` dir, orphan sqlite `-wal/-shm/-journal`
        files whose database no longer exists, and empty cache sub-directories. Never touches *.sqlite
        data or the data-dir lock. Returns {'removed_files': files + empty dirs removed, 'bytes': n}."""
        self._rw()
        removed = size = 0
        now = time.time()
        cache = self.root.parent / "cache"
        for base in (self.root, cache):
            if not base.is_dir():
                continue
            for p in sorted(base.rglob("*")):
                if not p.is_file():
                    continue
                name = p.name.lower()
                orphan = False
                for suf in ("-wal", "-shm", "-journal"):
                    if ".sqlite" in name and name.endswith(suf):
                        orphan = not p.with_name(p.name[: -len(suf)]).exists()
                temp = name.endswith((".tmp", ".part")) or (base == cache and name.endswith(".lock"))
                if not (orphan or temp):
                    continue
                try:
                    st = p.stat()
                    if not orphan and now - st.st_mtime < min_age_s:
                        continue
                    p.unlink()
                except OSError:
                    continue
                removed += 1
                size += st.st_size
        if cache.is_dir():
            for d in sorted((x for x in cache.rglob("*") if x.is_dir()), key=lambda x: -len(x.parts)):
                try:
                    d.rmdir()  # fails (and is ignored) unless empty
                    removed += 1
                except OSError:
                    pass
        return dict(removed_files=removed, bytes=size)
