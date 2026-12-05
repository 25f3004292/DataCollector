"""Turn the layered store into a clean, deduplicated, training-ready dataset.

    build_corpus("out/", licenses="commercial-ok")  ->  out/train.jsonl, out/val.jsonl, out/dataset_card.md

Pipeline: score/licence/quality filter -> clean PDF artifacts -> length + language filter ->
MinHash/LSH near-duplicate removal -> mixture control -> split by document -> chunk -> write.

Memory: pass 1 streams the store and keeps only small per-document records (MinHash signature + metadata);
the text of kept documents is re-read lazily from the store in the writing pass.
No required third-party dependencies (``langdetect``, ``tiktoken``, ``numpy`` are used if installed).
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import math
import random
import re
import time
import warnings
from array import array
from collections import Counter, defaultdict
from pathlib import Path

from . import storage

TOKENS_PER_WORD = 1.3
MIN_WORDS = 200

# --------------------------------------------------------------------------- licences

COMMERCIAL_OK = frozenset({"cc-by", "cc-by-sa", "cc0", "public-domain"})
ANY_OPEN = COMMERCIAL_OK | {"cc-by-nc", "cc-by-nc-sa"}
# "noncommercial-training": what you may train a non-commercial model on: everything openly licensed, excluding
# NoDerivatives (ND) licences and documents whose licence is unknown (treat those as "all rights reserved").
LICENSE_PRESETS = {"commercial-ok": COMMERCIAL_OK, "any-open": ANY_OPEN, "noncommercial-training": ANY_OPEN}

_CC_BY = re.compile(r"(?<![a-z])cc[\s_-]*by((?:[\s_/-]*(?:nc|sa|nd))*)(?![a-z])")
_CC_URL = re.compile(r"creativecommons\.org/licenses/(by(?:-(?:nc|sa|nd))*)(?:/|$)")


def normalize_license(raw: str | None) -> str:
    """Map a messy licence string to a canonical id, or "unknown"."""
    s = (raw or "").strip().lower()
    if not s:
        return "unknown"
    if "creativecommons.org/publicdomain/zero" in s or re.search(r"(?<![a-z0-9])cc[\s_-]*(0|zero)(?![a-z0-9])", s):
        return "cc0"
    if "creativecommons.org/publicdomain/mark" in s or re.search(r"public[\s_-]*domain|^pd$", s):
        return "public-domain"
    m = _CC_URL.search(s)
    suffix = m.group(1)[2:] if m else None
    if m is None:
        m = _CC_BY.search(s)
        suffix = m.group(1) if m else None
    if m is None:
        return "unknown"
    mods = set(re.findall(r"nc|sa|nd", suffix or ""))
    return "cc-by" + "".join(f"-{x}" for x in ("nc", "sa", "nd") if x in mods)


def resolve_licenses(licenses) -> frozenset[str] | None:
    """None -> keep everything. Accepts a preset name, a comma string, or an iterable of licence strings."""
    if licenses is None or (isinstance(licenses, str) and licenses.strip().lower() == "all"):
        return None
    items = [p.strip() for p in licenses.split(",")] if isinstance(licenses, str) else list(licenses)
    out: set[str] = set()
    for item in items:
        if not item:
            continue
        if item.lower() in LICENSE_PRESETS:
            out |= LICENSE_PRESETS[item.lower()]
        else:
            out.add(normalize_license(item))
    return frozenset(out)


def license_audit(store=None, examples: int = 3) -> dict:
    """Count documents per normalised licence (incl. "unknown") with a few example docs each."""
    store = store or storage.LayeredStore()
    counts: Counter = Counter()
    ex: dict[str, list[dict]] = defaultdict(list)
    raw_counts: dict[str, Counter] = defaultdict(Counter)
    total = 0
    for d in store.iter_docs():
        total += 1
        raw = d.get("license") or ""
        lic = normalize_license(raw)
        counts[lic] += 1
        raw_counts[lic][raw] += 1
        if len(ex[lic]) < examples:
            ex[lic].append(dict(url=d.get("url"), title=d.get("title"), raw_license=raw))
    return dict(total=total, counts=dict(counts.most_common()), examples=dict(ex),
                raw={k: dict(v.most_common(5)) for k, v in raw_counts.items()})


# --------------------------------------------------------------------------- cleaning

_LIGATURES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
              "\ufb05": "st", "\ufb06": "st", "\u00ad": ""}
_PAGE_NO = re.compile(
    r"^\s*(?:(?:page|p\.)\s*)?\d{1,4}(?:\s*(?:/|of)\s*\d{1,4})?\s*$"
    r"|^\s*[-\u2013\u2014]\s*\d{1,4}\s*[-\u2013\u2014]\s*$", re.I)
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _line_key(line: str) -> str:
    return re.sub(r"\d+", "#", line.strip().lower())


def clean_text(text: str) -> str:
    """Fix common PDF-extraction artifacts."""
    for k, v in _LIGATURES.items():
        text = text.replace(k, v)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    text = _CTRL.sub(" ", text)

    lines = text.split("\n")
    counts = Counter(_line_key(l) for l in lines if l.strip())
    kept = []
    for l in lines:
        s = l.strip()
        if s:
            if _PAGE_NO.match(s):
                continue
            k = _line_key(s)
            if counts[k] >= 3 and len(s) <= 80 and re.search(r"[a-z]", k):
                continue  # repeated running header / footer
        kept.append(l.rstrip())
    text = "\n".join(kept)

    text = re.sub(r"([a-z])-[ \t]*\n[ \t]*([a-z])", r"\1\2", text)           # hyphenated line breaks
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"(?<![.!?:;\n])\n(?!\n)", " ", text)                       # reflow hard-wrapped lines
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{2,}", "\n\n", text)
    text = re.sub(r" {2,}", " ", text)
    return text.strip()


_REF_HEAD = re.compile(r"^\s*(?:\d+\.?\s*)?(?:references|bibliography|works cited)\s*:?\s*$", re.I | re.M)


def _simple_strip_references(text: str) -> str:
    """Cut a trailing References/Bibliography section (only if it starts in the last 60% of the text)."""
    cut = None
    for m in _REF_HEAD.finditer(text):
        if m.start() >= len(text) * 0.4:
            cut = m.start()
    return text[:cut].rstrip() if cut is not None else text


def strip_refs_text(text: str) -> str:
    try:
        from . import extract

        fn = getattr(extract, "strip_references", None)
        if fn is not None:
            text = fn(text)
    except Exception:
        pass
    return _simple_strip_references(text)


_EN_STOP = set("the of and to in a is that for it as with was on are by this be or from at an which not have "
               "we can has but their these also been were its than such if our".split())


def is_english(text: str) -> bool:
    sample = " ".join(text.split()[:3000])
    try:
        from langdetect import DetectorFactory, detect  # optional

        DetectorFactory.seed = 0
        return detect(sample) == "en"
    except ImportError:
        pass
    except Exception:  # langdetect failed on this text; fall through to the heuristic
        pass
    letters = [c for c in sample if c.isalpha()]
    if not letters:
        return False
    if sum(c.isascii() for c in letters) / len(letters) < 0.9:
        return False
    words = re.findall(r"[a-z']+", sample.lower())
    return bool(words) and sum(w in _EN_STOP for w in words) / len(words) >= 0.15


def est_tokens(text: str) -> float:
    return len(text.split()) * TOKENS_PER_WORD


# --------------------------------------------------------------------------- PII scrubbing

_EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_KEYS = re.compile(
    r"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|xox[abp]-[A-Za-z0-9-]{10,})")
_KV_SECRET = re.compile(
    r"(?i)\b((?:api[_-]?key|secret(?:[_-]?key)?|access[_-]?(?:key|token)|auth[_-]?token|token|passwd|password)"
    r"\s*[:=]\s*[\"']?)[A-Za-z0-9+/_=-]{20,}")
_IPV4 = re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\w]|\.\d)")
_PHONE = re.compile(
    r"(?<![\w.])(?:\+\d{1,3}[\s.-]?\(?\d{1,4}\)?(?:[\s.-]\d{2,4}){2,3}"
    r"|\(\d{3}\)\s?\d{3}[\s.-]\d{4}"
    r"|\d{3}[.-]\d{3}[.-]\d{4})(?![\w-])")


def _scrub(text: str, counts: Counter | None = None) -> str:
    def sub(rx, repl, label, s):
        s, n = rx.subn(repl, s)
        if n and counts is not None:
            counts[label] += n
        return s

    text = sub(_EMAIL, "[EMAIL]", "email", text)
    text = sub(_KEYS, "[API_KEY]", "api_key", text)
    text = sub(_KV_SECRET, r"\1[SECRET]", "secret", text)
    text = sub(_IPV4, "[IP]", "ip", text)
    text = sub(_PHONE, "[PHONE]", "phone", text)
    return text


def scrub_pii(text: str) -> str:
    """Replace emails, phone numbers, IPv4 addresses and API-key-looking tokens with placeholders."""
    return _scrub(text)


# --------------------------------------------------------------------------- near-duplicates

_P = (1 << 61) - 1
_NUM_PERM, _BANDS = 128, 16  # 16 bands x 8 rows: ~95% recall at Jaccard 0.8
_rng = random.Random(1337)
_PERMS = [(_rng.randrange(1, _P), _rng.randrange(0, _P)) for _ in range(_NUM_PERM)]


def _shingle_hashes(text: str, shingle: int, max_words: int) -> list[int]:
    words = re.findall(r"\w+", text.lower())[:max_words]
    grams = {" ".join(words[i:i + shingle]) for i in range(max(1, len(words) - shingle + 1))}
    return [int.from_bytes(hashlib.blake2b(g.encode(), digest_size=8).digest(), "big") for g in grams]


def minhash(text: str, shingle: int = 5, max_words: int = 20000, fast: bool = False) -> list[int]:
    """128-value MinHash signature. ``fast=True`` uses numpy (uint64 wraparound; different values, same quality)."""
    hs = _shingle_hashes(text, shingle, max_words)
    if fast:
        try:
            import numpy as np
        except ImportError:
            fast = False
        else:
            a = np.array([p[0] | 1 for p in _PERMS], dtype=np.uint64)[:, None]
            b = np.array([p[1] for p in _PERMS], dtype=np.uint64)[:, None]
            h = np.array(hs, dtype=np.uint64)[None, :]
            with np.errstate(over="ignore"):
                return [int(x) for x in (a * h + b).min(axis=1)]
    return [min((a * h + b) % _P for h in hs) for a, b in _PERMS]


class _LSH:
    """Incremental banded-LSH index over MinHash signatures."""

    def __init__(self, threshold: float):
        self.threshold = threshold
        self.rows = _NUM_PERM // _BANDS
        self.buckets: dict[tuple, list[int]] = defaultdict(list)
        self.sigs: list[array] = []

    def add_if_new(self, sig) -> bool:
        sig = array("Q", sig)
        keys = [(b, hash(sig[b * self.rows:(b + 1) * self.rows].tobytes())) for b in range(_BANDS)]
        cands = {i for k in keys for i in self.buckets.get(k, ())}
        for i in cands:
            other = self.sigs[i]
            if sum(x == y for x, y in zip(sig, other)) / _NUM_PERM >= self.threshold:
                return False
        idx = len(self.sigs)
        self.sigs.append(sig)
        for k in keys:
            self.buckets[k].append(idx)
        return True


def dedupe(docs: list[dict], threshold: float = 0.8) -> tuple[list[dict], int]:
    """Drop near-duplicates, keeping the highest-scored copy. Returns (kept, n_dropped)."""
    order = sorted(docs, key=lambda d: (-(d["score"] or 0), -len(d["text"]), d["url"]))
    lsh = _LSH(threshold)
    kept = [d for d in order if lsh.add_if_new(minhash(d["text"]))]
    return kept, len(docs) - len(kept)


# --------------------------------------------------------------------------- chunking

_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")


def _units(text: str) -> list[tuple[str, str]]:
    """(separator, piece) pairs: sentences, with "\\n\\n" marking paragraph starts."""
    out = []
    for p, para in enumerate(re.split(r"\n\s*\n", text)):
        for s, sent in enumerate(_SENT.split(para.strip())):
            if sent.strip():
                out.append(("\n\n" if s == 0 and (p or out) else " ", sent.strip()))
    return out


def _join(units: list[tuple[str, str]]) -> str:
    return "".join((sep if i else "") + t for i, (sep, t) in enumerate(units))


def chunk_text(text: str, chunk_tokens: int = 1024, overlap: int = 128, count=None) -> list[str]:
    """Split into ~chunk_tokens chunks, preferring paragraph/sentence boundaries.

    Tokens are estimated as words * 1.3 unless ``count`` (a callable str -> int) is given; then the
    document's own tokens-per-word ratio from ``count`` sizes the chunks.
    """
    tpw = TOKENS_PER_WORD
    if count is not None:
        nw = len(text.split())
        if nw:
            tpw = max(0.05, count(text) / nw)
    max_w = max(1, int(chunk_tokens / tpw))
    ov_w = max(0, min(int(overlap / tpw), max_w // 2))
    chunks: list[str] = []
    buf: list[tuple[str, str]] = []
    carry = 0   # leading units in buf that are overlap from the previous chunk
    size = 0

    def wc(u):
        return len(u[1].split())

    def flush():
        nonlocal buf, carry, size
        chunks.append(_join(buf))
        keep, w = [], 0
        for u in reversed(buf):
            if w + wc(u) > ov_w:
                break
            keep.insert(0, u)
            w += wc(u)
        buf, carry, size = keep, len(keep), w

    for sep, sent in _units(text):
        n = len(sent.split())
        if n > max_w:  # a "sentence" longer than a chunk: hard-split by words with overlap
            if len(buf) > carry:
                flush()
            buf, carry, size = [], 0, 0
            words = sent.split()
            step = max(1, max_w - ov_w)
            for i in range(0, len(words), step):
                chunks.append(" ".join(words[i:i + max_w]))
                if i + max_w >= len(words):
                    break
            continue
        if size + n > max_w:
            if len(buf) > carry:
                flush()
            if size + n > max_w:   # carry alone leaves no room: drop it
                buf, carry, size = [], 0, 0
        buf.append((sep, sent))
        size += n
    if len(buf) > carry:
        chunks.append(_join(buf))
    return chunks


# --------------------------------------------------------------------------- helpers

def _make_counter(tokenizer: str):
    """-> (count callable or None for the word*1.3 estimate, label)."""
    if tokenizer == "tiktoken":
        try:
            import tiktoken

            enc = tiktoken.get_encoding("cl100k_base")
            return (lambda t: len(enc.encode(t, disallowed_special=()))), "tiktoken cl100k_base"
        except Exception as e:
            warnings.warn(f"tiktoken unavailable ({e}); falling back to approximate token counts", stacklevel=3)
    elif tokenizer not in ("approx", None):
        warnings.warn(f"unknown tokenizer {tokenizer!r}; using approx", stacklevel=3)
    return None, f"approx (words x {TOKENS_PER_WORD})"


def _h8(s: str) -> int:
    return int.from_bytes(hashlib.blake2b(s.encode("utf-8", "ignore"), digest_size=8).digest(), "big")


def _para_key(p: str) -> str:
    return re.sub(r"\W+", " ", p.lower()).strip()


def _paragraphs(text: str) -> list[str]:
    return [p for p in re.split(r"\n\s*\n", text) if p.strip()]


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def _shingles(words: list[str], n: int = 13):
    for i in range(len(words) - n + 1):
        yield _h8(" ".join(words[i:i + n]))


def _collect_strings(obj, out: list[str]) -> None:
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        if isinstance(obj.get("text"), str):
            out.append(obj["text"])
        else:
            for v in obj.values():
                _collect_strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _collect_strings(v, out)


def load_eval_shingles(paths, n: int = 13) -> set[int]:
    """Hash set of n-word shingles from eval files (.txt per line, .jsonl 'text' field, .json)."""
    hashes: set[int] = set()
    for p in paths or ():
        p = Path(p)
        raw = p.read_text(encoding="utf-8", errors="ignore")
        texts: list[str] = []
        if p.suffix.lower() == ".jsonl":
            for line in raw.splitlines():
                if line.strip():
                    try:
                        _collect_strings(json.loads(line), texts)
                    except ValueError:
                        texts.append(line)
        elif p.suffix.lower() == ".json":
            try:
                _collect_strings(json.loads(raw), texts)
            except ValueError:
                texts.append(raw)
        else:
            texts = raw.splitlines()
        for t in texts:
            hashes.update(_shingles(_words(t), n))
    return hashes


def _resolve_compress(compress: str) -> tuple[str, str]:
    if compress in (None, "none"):
        return "none", ""
    if compress == "gzip":
        return "gzip", ".gz"
    if compress == "zstd":
        try:
            from compression import zstd  # noqa: F401  (Python 3.14+)

            return "zstd", ".zst"
        except ImportError:
            warnings.warn("zstd not available (needs Python 3.14+); falling back to gzip", stacklevel=3)
            return "gzip", ".gz"
    raise ValueError(f"compress must be 'none', 'gzip' or 'zstd', not {compress!r}")


def _open_write(path: Path, kind: str):
    """-> (text file object, list of objects to close afterwards)."""
    raw = path.open("wb")
    closers = [raw]
    if kind == "gzip":
        bin_f = gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0)
        closers.insert(0, bin_f)
    elif kind == "zstd":
        from compression import zstd

        bin_f = zstd.ZstdFile(raw, "wb")
        closers.insert(0, bin_f)
    else:
        bin_f = raw
    tf = io.TextIOWrapper(bin_f, encoding="utf-8", newline="\n", write_through=False)
    return tf, closers


def _open_read(path: Path):
    s = path.suffix
    if s == ".gz":
        return gzip.open(path, "rt", encoding="utf-8")
    if s == ".zst":
        from compression import zstd

        return zstd.open(path, "rt", encoding="utf-8")
    return path.open("r", encoding="utf-8")


class _Sink:
    """Writes JSONL lines to one file or to size-capped shards, optionally compressed."""

    def __init__(self, out: Path, name: str, shard_mb, kind: str, ext: str):
        self.out, self.name, self.kind, self.ext = out, name, kind, ext
        self.cap = int(shard_mb * 1024 * 1024) if shard_mb else None
        self.files: list[dict] = []
        self._f = None
        self._closers: list = []
        self._bytes = 0
        self._cur: dict | None = None

    def _open(self):
        n = len(self.files)
        fname = f"{self.name}.jsonl{self.ext}" if self.cap is None else f"{self.name}-{n:05d}.jsonl{self.ext}"
        self._cur = dict(path=fname, rows=0)
        self.files.append(self._cur)
        self._f, self._closers = _open_write(self.out / fname, self.kind)
        self._bytes = 0

    def _close_cur(self):
        if self._f is not None:
            self._f.close()
            for c in self._closers:
                c.close()
            self._f = None

    def write(self, line: str):
        if self._f is None or (self.cap and self._bytes >= self.cap and self._cur["rows"] > 0):
            self._close_cur()
            self._open()
        self._f.write(line)
        self._bytes += len(line.encode("utf-8"))
        self._cur["rows"] += 1

    def close(self) -> list[dict]:
        if not self.files:
            self._open()
        self._close_cur()
        return self.files


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def split_files(out_dir, split: str) -> list[Path]:
    """Data files of a split ('train'/'val'/'test'), via manifest if present, else by globbing."""
    d = Path(out_dir)
    mf = d / "manifest.json"
    if mf.exists():
        try:
            m = json.loads(mf.read_text(encoding="utf-8"))
            return [d / f["path"] for f in m.get("files", []) if f.get("split") == split]
        except (ValueError, KeyError):
            pass
    found = list(d.glob(f"{split}.jsonl*")) + list(d.glob(f"{split}-[0-9]*.jsonl*"))
    return sorted(found)


def iter_rows(out_dir, split: str | None = None):
    """Yield rows of a built corpus (all splits when split is None); handles shards and compression."""
    for sp in ([split] if split else ["train", "val", "test"]):
        for p in split_files(out_dir, sp):
            if not p.exists():
                continue
            with _open_read(p) as f:
                for line in f:
                    if line.strip():
                        yield sp, json.loads(line)


# --------------------------------------------------------------------------- splitting & mixture

def _split_docs(docs: list[dict], val_fraction: float, seed: int) -> tuple[list[dict], list[dict]]:
    docs = sorted(docs, key=lambda d: d["url"])
    random.Random(seed).shuffle(docs)
    n_val = round(len(docs) * val_fraction)
    if val_fraction > 0 and len(docs) >= 2:
        n_val = max(1, n_val)
    return docs[n_val:], docs[:n_val]


def _split3(docs: list[dict], val_fraction: float, test_fraction: float, seed: int, stratify: bool):
    """-> (train, val, test). Doc-level, deterministic; reduces to _split_docs when test=0, stratify=False."""
    def one(group: list[dict], rng) -> tuple[list, list, list]:
        group = sorted(group, key=lambda d: d["url"])
        rng.shuffle(group)
        n = len(group)
        nv, nt = round(n * val_fraction), round(n * test_fraction)
        if val_fraction > 0 and n >= 2:
            nv = max(1, nv)
        if test_fraction > 0 and n >= 3:
            nt = max(1, nt)
        if (test_fraction > 0 or stratify) and n >= 2:
            while nv + nt > n - 1 and (nv > 0 or nt > 0):
                if nt > 0 and (nt >= nv or nv == 0):
                    nt -= 1
                else:
                    nv -= 1
        return group[nv + nt:], group[:nv], group[nv:nv + nt]

    if not stratify:
        return one(docs, random.Random(seed))
    by_src: dict[str, list[dict]] = defaultdict(list)
    for d in docs:
        by_src[d["source"]].append(d)
    tr, va, te = [], [], []
    for src in sorted(by_src):
        a, b, c = one(by_src[src], random.Random(f"{seed}:{src}"))
        tr += a
        va += b
        te += c
    return tr, va, te


def _pick_order(d: dict, seed: int):
    return (-(d["score"] or 0), _h8(f"{seed}:{d['url']}"), d["url"])


def _apply_mixture(docs: list[dict], max_source_share, source_weights, seed: int) -> list[dict]:
    """Deterministic downsampling per source; highest-scored docs are kept first."""
    by_src: dict[str, list[dict]] = defaultdict(list)
    for d in docs:
        by_src[d["source"]].append(d)
    quota = {s: len(v) for s, v in by_src.items()}
    if source_weights:
        w = {s: float(source_weights.get(s, 1.0)) for s in quota}
        pos = {s: x for s, x in w.items() if x > 0}
        if pos:
            t = min(quota[s] / pos[s] for s in pos)
            quota = {s: (max(1, min(quota[s], int(t * pos[s]))) if s in pos else 0) for s in quota}
        else:
            quota = {s: 0 for s in quota}
    if max_source_share and len(quota) > 1 and 0 < max_source_share < 1:
        cap = 1
        for c in range(max(quota.values()), 0, -1):
            if c <= max_source_share * sum(min(q, c) for q in quota.values()):
                cap = c
                break
        quota = {s: min(q, cap) for s, q in quota.items()}
    kept = []
    for s, v in by_src.items():
        kept += sorted(v, key=lambda d: _pick_order(d, seed))[:quota[s]]
    return kept


# --------------------------------------------------------------------------- reporting

class _Acc:
    """Streaming chunk statistics (no rows kept in memory)."""

    def __init__(self, chunk_tokens: int):
        self.n = 0
        self.tokens = 0
        self.chunk_tokens = max(1, chunk_tokens)
        self.hist = [0] * 10
        self.by: dict[str, Counter] = {f: Counter() for f in ("source", "kind", "tier", "license")}
        self.tok_by: dict[str, Counter] = {f: Counter() for f in ("source", "kind", "tier", "license")}

    def add(self, row: dict, tok: float):
        self.n += 1
        self.tokens += tok
        self.hist[min(9, int(tok / self.chunk_tokens * 10))] += 1
        for f in self.by:
            k = row[f] or "-"
            self.by[f][k] += 1
            self.tok_by[f][k] += tok


def _table(title: str, field: str, docs: list[dict], accs: list[_Acc]) -> str:
    dc = Counter((d[field] or "-") for d in docs)
    cc, tc = Counter(), Counter()
    for a in accs:
        cc.update(a.by[field])
        tc.update(a.tok_by[field])
    lines = [f"### By {title}", "", f"| {title} | docs | chunks | est. tokens |", "|---|---:|---:|---:|"]
    for k, n in dc.most_common():
        lines.append(f"| {k} | {n} | {cc[k]} | {int(tc[k]):,} |")
    return "\n".join(lines) + "\n"


def _pct(n: int, total: int) -> str:
    return f"{100 * n / total:.1f}%" if total else "0.0%"


def _histogram(accs: list[_Acc], chunk_tokens: int) -> str:
    hist = [sum(a.hist[i] for a in accs) for i in range(10)]
    top = max(hist) or 1
    lines = ["```"]
    for i, n in enumerate(hist):
        lo, hi = int(chunk_tokens * i / 10), int(chunk_tokens * (i + 1) / 10)
        lines.append(f"{lo:>6}-{hi:<6} | {'#' * round(30 * n / top):<30} {n:,}")
    lines.append("```")
    return "\n".join(lines)


def _author_str(a) -> str:
    if not a:
        return ""
    return ", ".join(str(x) for x in a) if isinstance(a, (list, tuple)) else str(a)


def write_attribution(out_dir, docs: list[dict]) -> Path:
    """Write ATTRIBUTION.md listing title, authors, url and normalised licence for every doc."""
    lines = ["# Attribution", "",
             "Documents included in this dataset. Licences such as CC BY / CC BY-SA require attribution.", ""]
    for d in sorted(docs, key=lambda d: (d.get("url") or "")):
        title = (d.get("title") or d.get("url") or "").replace("\n", " ")
        lic = normalize_license(d.get("license"))
        authors = _author_str(d.get("authors"))
        lines.append(f"- [{title}]({d.get('url')})" + (f" - {authors}" if authors else "") + f" - license: {lic}")
    path = Path(out_dir) / "ATTRIBUTION.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return path


EXTRA_FIELDS = ("published", "authors", "lang", "quality", "doc_sha")


# --------------------------------------------------------------------------- pipeline

def build_corpus(out_dir, *, min_score=5, licenses=None, chunk_tokens=1024, overlap=128,
                 val_fraction=0.02, seed=0, dedup_threshold=0.8,
                 drop_repeated_paragraphs=False, min_quality=0.0, strip_refs=False, scrub_pii=False,
                 decontaminate_paths=None, shard_mb=None, compress="none", tokenizer="approx",
                 max_source_share=None, source_weights=None, stratify=False, test_fraction=0.0,
                 attribution=False, extra_fields=None, fast_minhash=False) -> dict:
    """Build train.jsonl, val.jsonl (and optionally test.jsonl) + dataset_card.md + manifest.json in out_dir."""
    config = {k: v for k, v in locals().items() if k != "out_dir"}
    config["licenses"] = licenses if licenses is None or isinstance(licenses, str) else sorted(licenses)
    config["decontaminate_paths"] = [str(p) for p in decontaminate_paths] if decontaminate_paths else None
    extra_fields = list(extra_fields or [])
    bad = [f for f in extra_fields if f not in EXTRA_FIELDS]
    if bad:
        raise ValueError(f"unknown extra_fields {bad}; choose from {EXTRA_FIELDS}")
    if val_fraction + test_fraction > 1:
        raise ValueError("val_fraction + test_fraction must be <= 1")
    scrub_enabled = scrub_pii  # the parameter shadows the module-level function
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    allowed = resolve_licenses(licenses)
    count, tok_label = _make_counter(tokenizer)
    tokens_of = count or est_tokens
    kind, ext = _resolve_compress(compress)
    stats = Counter({k: 0 for k in ("total", "low_score", "license", "low_quality", "too_short", "non_english",
                                    "near_duplicate", "mixture")})
    store = storage.LayeredStore()

    def prepare(text: str) -> str:
        text = clean_text(text)
        return strip_refs_text(text) if strip_refs else text

    # ---- pass 1: stream, filter, sign; keep small records only
    handles: list[dict] = []
    para_counts: Counter = Counter()
    n_passed = 0
    for d in store.iter_docs():
        stats["total"] += 1
        if (d["score"] or 0) < min_score:
            stats["low_score"] += 1
            continue
        lic = normalize_license(d["license"])
        if allowed is not None and lic not in allowed:
            stats["license"] += 1
            continue
        q = d.get("quality")
        if min_quality and q is not None and q < min_quality:
            stats["low_quality"] += 1
            continue
        raw = d["text"] or d["summary"] or ""
        text = prepare(raw)
        if len(text.split()) < MIN_WORDS:
            stats["too_short"] += 1
            continue
        if not is_english(text):
            stats["non_english"] += 1
            continue
        n_passed += 1
        if drop_repeated_paragraphs:
            para_counts.update({_h8(_para_key(p)) for p in _paragraphs(text)
                                if len(p) < 300 and _para_key(p)})
        handles.append(dict(
            block=d.get("block"), id=d.get("id"), url=d["url"], title=d["title"] or "", source=d["source"],
            kind=d["kind"] or "", tier=d["tier"] or "", score=d["score"] or 0, license=lic,
            published=d.get("published"), authors=d.get("authors"), lang=d.get("lang"), quality=q,
            sha=d.get("sha") or hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
            len=len(text), words=len(text.split()),
            summary=None if d["text"] else d["summary"],
            sig=array("Q", minhash(text, fast=fast_minhash))))
        del d, raw, text

    # ---- dedupe on signatures
    handles.sort(key=lambda h: (-h["score"], -h["len"], h["url"]))
    lsh = _LSH(dedup_threshold)
    before = len(handles)
    handles = [h for h in handles if lsh.add_if_new(h["sig"])]
    stats["near_duplicate"] = before - len(handles)
    del lsh
    for h in handles:
        h.pop("sig", None)

    if max_source_share or source_weights:
        before = len(handles)
        handles = _apply_mixture(handles, max_source_share, source_weights, seed)
        stats["mixture"] = before - len(handles)

    boiler: set[int] = set()
    if drop_repeated_paragraphs:
        thresh = max(5, math.ceil(0.01 * n_passed))
        boiler = {k for k, c in para_counts.items() if c >= thresh}
    del para_counts

    train, val, test = _split3(handles, val_fraction, test_fraction, seed, stratify)
    eval_hashes = load_eval_shingles(decontaminate_paths) if decontaminate_paths else set()

    # ---- pass 2: re-read text lazily, re-clean, chunk, write
    pii: Counter = Counter()
    extra_stats = Counter()
    fields = ("published", "authors", "lang", "quality")

    def write_split(name: str, docs: list[dict]) -> tuple[_Acc, list[dict]]:
        acc = _Acc(chunk_tokens)
        sink = _Sink(out, name, shard_mb, kind, ext)
        for h in docs:
            raw = store.get_text(h["block"], h["id"]) if h["block"] is not None else ""
            text = prepare(raw or h["summary"] or "")
            if boiler:
                paras = _paragraphs(text)
                keep = [p for p in paras if not (len(p) < 300 and _h8(_para_key(p)) in boiler)]
                extra_stats["paragraphs_removed"] += len(paras) - len(keep)
                text = "\n\n".join(keep)
            if scrub_enabled:
                text = _scrub(text, pii)
            idx = 0
            for c in chunk_text(text, chunk_tokens, overlap, count):
                if eval_hashes:
                    extra_stats["chunks_checked"] += 1
                    if any(s in eval_hashes for s in _shingles(_words(c))):
                        extra_stats["chunks_decontaminated"] += 1
                        continue
                row = dict(text=c, doc_url=h["url"], title=h["title"], source=h["source"], kind=h["kind"],
                           tier=h["tier"], score=h["score"], license=h["license"], chunk_index=idx)
                for f in extra_fields:
                    row["doc_sha" if f == "doc_sha" else f] = h["sha"] if f == "doc_sha" else h[f]
                sink.write(json.dumps(row, ensure_ascii=False) + "\n")
                acc.add(row, tokens_of(c))
                idx += 1
        return acc, sink.close()

    train_acc, train_files = write_split("train", train)
    val_acc, val_files = write_split("val", val)
    accs = [train_acc, val_acc]
    split_files_list = [("train", train_files), ("val", val_files)]
    if test_fraction > 0:
        test_acc, test_files = write_split("test", test)
        accs.append(test_acc)
        split_files_list.append(("test", test_files))
    all_docs = train + val + test
    n_chunks = sum(a.n for a in accs)
    n_tokens = int(sum(a.tokens for a in accs))

    # ---- dataset card
    total = stats["total"]
    langs = Counter((h["lang"] or "en") for h in all_docs)
    quals = [h["quality"] for h in all_docs if h["quality"] is not None]
    words = [h["words"] for h in all_docs]
    dup_rate = stats["near_duplicate"] / before if before else 0.0
    def ts(a):
        return f"{int(a.tokens):,}"

    split_line = f"train {len(train):,}, val {len(val):,}" + (f", test {len(test):,}" if test_fraction > 0 else "")
    chunk_line = f"train {train_acc.n:,}, val {val_acc.n:,}" + (f", test {accs[2].n:,}" if test_fraction > 0 else "")
    tok_line = f"train {ts(train_acc)}, val {ts(val_acc)}" + (f", test {ts(accs[2])}" if test_fraction > 0 else "")
    card = [
        "# Dataset card", "",
        "Built by `infocollector build-corpus` from the layered store.", "",
        "## Summary", "",
        f"- Documents: {len(all_docs):,} ({split_line}); split by document, seed {seed}"
        f"{', stratified by source' if stratify else ''}",
        f"- Chunks: {n_chunks:,} ({chunk_line})",
        f"- Estimated tokens ({tok_label}): {n_tokens:,} ({tok_line})",
        f"- Average document length: {int(sum(words) / len(words)) if words else 0:,} words",
        f"- Near-duplicate rate: {100 * dup_rate:.1f}% of documents that passed filters", "",
        "## Filters used", "",
        f"- Minimum score: {min_score}",
        f"- Licenses: {'all (no filter)' if allowed is None else ', '.join(sorted(allowed)) or 'none'}"
        f"{f' (requested: {licenses})' if isinstance(licenses, str) else ''}",
        f"- Minimum length: {MIN_WORDS} words; English only "
        f"({'langdetect' if _has_langdetect() else 'stopword heuristic'})",
        f"- Near-duplicate removal: MinHash/LSH, 5-word shingles, Jaccard >= {dedup_threshold}, keeps higher score",
        f"- Chunking: ~{chunk_tokens} tokens, {overlap} overlap, paragraph/sentence boundaries where possible",
        "- Cleaning: ligatures, hyphenated line breaks, page numbers, repeated headers/footers, whitespace",
    ]
    if min_quality:
        card.append(f"- Minimum quality: {min_quality}")
    if strip_refs:
        card.append("- References sections stripped")
    if drop_repeated_paragraphs:
        card.append(f"- Repeated short paragraphs removed ({len(boiler):,} boilerplate paragraphs, "
                    f"{extra_stats['paragraphs_removed']:,} occurrences)")
    if scrub_enabled:
        card.append("- PII scrubbed: " + (", ".join(f"{k} {v:,}" for k, v in sorted(pii.items())) or "nothing found"))
    if decontaminate_paths:
        card.append(f"- Decontamination vs {len(decontaminate_paths)} eval file(s) (13-word shingles): "
                    f"{extra_stats['chunks_decontaminated']:,} of {extra_stats['chunks_checked']:,} chunks dropped")
    if max_source_share or source_weights:
        card.append(f"- Mixture control: max_source_share={max_source_share}, source_weights={source_weights}")
    card += [
        "", "## Documents dropped", "",
        f"- Scanned in store: {total:,}",
        f"- Below min score: {stats['low_score']:,}",
        f"- License not allowed: {stats['license']:,}",
        f"- Under {MIN_WORDS} words: {stats['too_short']:,}",
        f"- Non-English: {stats['non_english']:,}",
        f"- Near-duplicates: {stats['near_duplicate']:,}", "",
        "### Per-stage drops", "", "| stage | dropped | % of scanned |", "|---|---:|---:|",
    ]
    for label, key in (("below min score", "low_score"), ("license", "license"), ("low quality", "low_quality"),
                       ("too short", "too_short"), ("non-English", "non_english"),
                       ("near-duplicate", "near_duplicate"), ("mixture cap", "mixture")):
        card.append(f"| {label} | {stats[key]:,} | {_pct(stats[key], total)} |")
    card += ["", "## Chunk length", "", f"Estimated tokens per chunk (target {chunk_tokens}):", "",
             _histogram(accs, chunk_tokens), "",
             "## Languages", "", ", ".join(f"{k}: {v:,}" for k, v in langs.most_common()) or "-", ""]
    if quals:
        card += ["## Quality", "",
                 f"{len(quals):,} docs with a quality score: min {min(quals):.2f}, "
                 f"mean {sum(quals) / len(quals):.2f}, max {max(quals):.2f}", ""]
    card += ["## Composition", ""]
    for title, field in (("source", "source"), ("kind", "kind"), ("tier", "tier"), ("license", "license")):
        card += [_table(title, field, all_docs, accs)]
    (out / "dataset_card.md").write_text("\n".join(card), encoding="utf-8", newline="\n")

    extra_files = ["dataset_card.md"]
    if attribution:
        write_attribution(out, all_docs)
        extra_files.append("ATTRIBUTION.md")

    # ---- manifest
    try:
        from . import __version__ as pkg_version
    except ImportError:
        pkg_version = None
    import sys

    files = []
    for split, flist in split_files_list:
        for f in flist:
            p = out / f["path"]
            files.append(dict(path=f["path"], split=split, rows=f["rows"], bytes=p.stat().st_size,
                              sha256=_sha256_file(p)))
    for name in extra_files:
        p = out / name
        files.append(dict(path=name, split=None, bytes=p.stat().st_size, sha256=_sha256_file(p)))
    manifest = dict(
        config=config,
        versions=dict(infocollector=pkg_version, python=sys.version.split()[0], tokenizer=tok_label,
                      langdetect=_has_langdetect(), compress=kind),
        counts=dict(docs=len(all_docs), train_docs=len(train), val_docs=len(val), test_docs=len(test),
                    chunks=n_chunks, train_chunks=train_acc.n, val_chunks=val_acc.n,
                    test_chunks=accs[2].n if test_fraction > 0 else 0, tokens=n_tokens),
        dropped=dict(stats),
        scrubbed=dict(pii),
        decontamination=dict(chunks_checked=extra_stats["chunks_checked"],
                             chunks_dropped=extra_stats["chunks_decontaminated"]),
        paragraphs_removed=extra_stats["paragraphs_removed"],
        files=files,
        built_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    )
    mpath = out / "manifest.json"
    mpath.write_text(json.dumps(manifest, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8", newline="\n")

    return dict(docs=len(all_docs), train_docs=len(train), val_docs=len(val), test_docs=len(test),
                train_chunks=train_acc.n, val_chunks=val_acc.n,
                test_chunks=accs[2].n if test_fraction > 0 else 0, tokens=n_tokens, dropped=dict(stats),
                pii=dict(pii), chunks_decontaminated=extra_stats["chunks_decontaminated"],
                paragraphs_removed=extra_stats["paragraphs_removed"], manifest=str(mpath))


def _has_langdetect() -> bool:
    try:
        import langdetect  # noqa: F401
        return True
    except ImportError:
        return False
