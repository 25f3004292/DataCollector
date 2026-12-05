"""corpus-sample, corpus-diff, corpus-validate commands, plus CLI_OPTIONS for wiring build-corpus flags."""

from __future__ import annotations

import json
import random
from pathlib import Path

from .. import corpus

REQUIRED_KEYS = {"text", "doc_url", "title", "source", "kind", "tier", "score", "license", "chunk_index"}


def _csv(s):
    return [x.strip() for x in s.split(",") if x.strip()]


def _weights(s):
    out = {}
    for part in _csv(s):
        k, _, v = part.partition("=")
        out[k.strip()] = float(v)
    return out


# One entry per build_corpus keyword: argparse flag, add_argument kwargs, and the build_corpus param name.
# `type` entries are callables; the CLI owner can pass them straight to add_argument(**kwargs).
CLI_OPTIONS = [
    dict(flag="--drop-repeated-paragraphs", param="drop_repeated_paragraphs",
         kwargs=dict(action="store_true", help="remove short paragraphs repeated across many docs")),
    dict(flag="--min-quality", param="min_quality",
         kwargs=dict(type=float, default=0.0, help="drop docs whose quality score is below this")),
    dict(flag="--strip-refs", param="strip_refs",
         kwargs=dict(action="store_true", help="cut trailing References sections")),
    dict(flag="--scrub-pii", param="scrub_pii",
         kwargs=dict(action="store_true", help="replace emails, phones, IPs and API keys with placeholders")),
    dict(flag="--decontaminate", param="decontaminate_paths",
         kwargs=dict(type=_csv, default=None, help="comma-separated eval files (txt/jsonl/json) to remove overlap with")),
    dict(flag="--shard-mb", param="shard_mb",
         kwargs=dict(type=float, default=None, help="write numbered shards of about this size")),
    dict(flag="--compress", param="compress",
         kwargs=dict(choices=["none", "gzip", "zstd"], default="none", help="compress output files")),
    dict(flag="--tokenizer", param="tokenizer",
         kwargs=dict(choices=["approx", "tiktoken"], default="approx", help="token counting method")),
    dict(flag="--max-source-share", param="max_source_share",
         kwargs=dict(type=float, default=None, help="cap any one source's share of docs (0-1)")),
    dict(flag="--source-weights", param="source_weights",
         kwargs=dict(type=_weights, default=None, help="relative source weights, e.g. arxiv=2,openalex=1")),
    dict(flag="--stratify", param="stratify",
         kwargs=dict(action="store_true", help="sample val/test docs proportionally per source")),
    dict(flag="--test-fraction", param="test_fraction",
         kwargs=dict(type=float, default=0.0, help="fraction of docs for test.jsonl")),
    dict(flag="--no-attribution", param="attribution",
         kwargs=dict(action="store_false", help="don't write ATTRIBUTION.md (it is written by default: most "
                                                 "licences require crediting the sources)")),
    dict(flag="--extra-fields", param="extra_fields",
         kwargs=dict(type=_csv, default=None, help="extra row fields: published,authors,lang,quality,doc_sha")),
    dict(flag="--fast-minhash", param="fast_minhash",
         kwargs=dict(action="store_true", help="use numpy MinHash if installed")),
]


def _rows(d, split=None):
    return [r for _, r in corpus.iter_rows(d, split)]


def _summary(d: Path) -> dict:
    docs: dict[str, str] = {}
    src_docs: dict[str, set] = {}
    chunks = tokens = 0
    for _, r in corpus.iter_rows(d):
        chunks += 1
        tokens += corpus.est_tokens(r["text"])
        docs[r["doc_url"]] = r["source"]
        src_docs.setdefault(r["source"], set()).add(r["doc_url"])
    return dict(docs=docs, chunks=chunks, tokens=int(tokens), per_source={k: len(v) for k, v in src_docs.items()})


def diff(dir_a, dir_b) -> dict:
    a, b = _summary(Path(dir_a)), _summary(Path(dir_b))
    added, removed = sorted(set(b["docs"]) - set(a["docs"])), sorted(set(a["docs"]) - set(b["docs"]))
    sources = sorted(set(a["per_source"]) | set(b["per_source"]))
    return dict(
        docs=(len(a["docs"]), len(b["docs"])), chunks=(a["chunks"], b["chunks"]), tokens=(a["tokens"], b["tokens"]),
        added=added, removed=removed,
        per_source={s: (a["per_source"].get(s, 0), b["per_source"].get(s, 0)) for s in sources})


def validate(d) -> list[str]:
    """Return a list of problems (empty if the corpus directory is consistent)."""
    d = Path(d)
    problems: list[str] = []
    seen: dict[str, str] = {}
    last: dict[tuple, int] = {}
    n = 0
    try:
        rows = list(corpus.iter_rows(d))
    except (OSError, ValueError, EOFError) as e:
        rows = []
        problems.append(f"unreadable data file: {type(e).__name__}: {e}")
    for split, r in rows:
        n += 1
        missing = REQUIRED_KEYS - set(r)
        if missing:
            problems.append(f"{split} row {n}: missing keys {sorted(missing)}")
            continue
        url = r["doc_url"]
        if seen.setdefault(url, split) != split:
            problems.append(f"doc in both {seen[url]} and {split}: {url}")
        key = (split, url)
        expect = last.get(key, -1) + 1
        if r["chunk_index"] != expect:
            problems.append(f"{split} {url}: chunk_index {r['chunk_index']} (expected {expect})")
        last[key] = r["chunk_index"]
    if n == 0 and not (d / "manifest.json").exists():
        problems.append("no corpus files found")
    mf = d / "manifest.json"
    if mf.exists():
        m = json.loads(mf.read_text(encoding="utf-8"))
        for f in m.get("files", []):
            p = d / f["path"]
            if not p.exists():
                problems.append(f"manifest file missing: {f['path']}")
            elif corpus._sha256_file(p) != f["sha256"]:
                problems.append(f"sha256 mismatch: {f['path']}")
    else:
        problems.append("manifest.json not found (hashes not checked)")
    return problems


def cmd_sample(a) -> int:
    rows = _rows(a.dir, a.split)
    if not rows:
        print("no rows found")
        return 1
    rng = random.Random(a.seed)
    for r in rng.sample(rows, min(a.n, len(rows))):
        text = r["text"].replace("\n", " ")
        print(f"--- {r['source']} | {r['title'][:70]} | chunk {r['chunk_index']} | {r['license']}\n"
              f"{r['doc_url']}\n{text[:a.width]}{'...' if len(text) > a.width else ''}\n")
    return 0


def cmd_diff(a) -> int:
    r = diff(a.dir_a, a.dir_b)
    for k in ("docs", "chunks", "tokens"):
        x, y = r[k]
        print(f"{k:<7} {x:>10,} -> {y:>10,}  ({y - x:+,})")
    print(f"docs added: {len(r['added'])}, removed: {len(r['removed'])}")
    for label in ("added", "removed"):
        for u in r[label][:10]:
            print(f"  {'+' if label == 'added' else '-'} {u}")
    print("per source:")
    for s, (x, y) in r["per_source"].items():
        print(f"  {s:<20} {x:>6} -> {y:>6} ({y - x:+})")
    return 0


def cmd_validate(a) -> int:
    problems = validate(a.dir)
    for p in problems[:50]:
        print("PROBLEM:", p)
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


def register(sub) -> None:
    s = sub.add_parser("corpus-sample", help="print random chunks from a built corpus")
    s.add_argument("dir")
    s.add_argument("-n", type=int, default=5)
    s.add_argument("--split", choices=["train", "val", "test"], default=None)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--width", type=int, default=400, help="characters shown per chunk")
    s.set_defaults(fn=cmd_sample)

    s = sub.add_parser("corpus-diff", help="compare two corpus builds")
    s.add_argument("dir_a")
    s.add_argument("dir_b")
    s.set_defaults(fn=cmd_diff)

    s = sub.add_parser("corpus-validate", help="check a built corpus for schema/leakage/hash problems")
    s.add_argument("dir")
    s.set_defaults(fn=cmd_validate)
