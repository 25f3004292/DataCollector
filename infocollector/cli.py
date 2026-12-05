"""Command line interface.

    infocollector sources                         list paper sources and the 20 sites
    infocollector login edx                       one-time manual sign-in for a site
    infocollector collect "AGI" --sites mit-ocw,deepmind --limit 40 --full-text
    infocollector collect --topics-file topics.txt --since 2023-01-01 --dry-run
    infocollector update                          re-run every topic collected before
    infocollector search "world models for planning" --source arxiv --json
    infocollector stats [--json]
    infocollector report                          what is in the store, and where it is thin
    infocollector export corpus.jsonl --format jsonl|csv|markdown --min-score 6
    infocollector build-corpus out/ --licenses commercial-ok
    infocollector store verify|compact|backup|prune|...      (see `store -h`)
    infocollector doctor | config | licenses | selftest | runs
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

from . import bootstrap

bootstrap.early(sys.argv[1:])  # --home and .env must be applied before config is imported

from . import log, storage  # noqa: E402
from .config import PROFILES_DIR  # noqa: E402
from .papers import SOURCE_INFO, SOURCES  # noqa: E402
from .sites import SITES  # noqa: E402


def LayeredStore():  # resolved at call time so the data dir can be changed (tests, selftest)
    return storage.LayeredStore()

DEFAULT_PAPER_SOURCES = "arxiv,openalex,semanticscholar,europepmc,openreview"


def _version() -> str:
    try:
        from importlib.metadata import version

        return version("infocollector")
    except Exception:
        return "0.2.0"


def _split(value: str, universe: dict) -> list[str]:
    if value in ("", "none"):
        return []
    if value == "all":
        return list(universe)
    names = [v.strip() for v in value.split(",") if v.strip()]
    bad = [n for n in names if n not in universe]
    if bad:
        sys.exit(f"Unknown: {', '.join(bad)}. Choices: {', '.join(universe)}")
    return names


def cmd_sources(a):
    print("Research-paper / open-content sources (official APIs, no login):")
    for n in SOURCES:
        i = SOURCE_INFO.get(n)
        extra = ""
        if i:
            extra = f"{i.description}" + (f"  [needs {i.needs_key}]" if i.needs_key else "")
            if i.default_license:
                extra += f"  license: {i.default_license}"
        print(f"  {n:16} {extra or (SOURCES[n].__doc__ or '').strip()}")
    print("\nInstitute / lab sites (layout-aware browser agent):")
    for s in SITES.values():
        logged = "logged-in" if (PROFILES_DIR / s.name / ".logged_in").exists() else ""
        print(f"  {s.name:19} {s.org:40} login:{s.login:9} {logged}")
    if a.health:
        from . import health

        print("\nPinging paper sources (limit=1 each)...")
        for name, (ok, ms, err) in health.ping_sources().items():
            h = health.stats(name)
            print(f"  {'OK  ' if ok else 'FAIL'} {name:16} {ms:7.0f} ms  calls={h.get('calls', 0)} "
                  f"failures={h.get('failures', 0)}" + (f"  {err[:70]}" if err else ""))
    if a.check:
        from playwright.sync_api import sync_playwright

        from .config import USER_AGENT

        print("\nChecking start pages in a headless browser...")
        with sync_playwright() as pw:
            page = pw.chromium.launch().new_page(user_agent=USER_AGENT)
            for s in SITES.values():
                try:
                    r = page.goto(s.start.replace("{q}", "machine+learning"), wait_until="domcontentloaded", timeout=30000)
                    ok = r is not None and r.status < 400
                    print(f"  {'OK  ' if ok else 'FAIL'} {s.name:19} {r.status if r else '-'}  {page.title()[:50]}")
                except Exception as e:
                    print(f"  FAIL {s.name:19} {type(e).__name__}")


def cmd_login(a):
    from .browser import login

    login(SITES[a.site])


def _topics(a) -> list[str]:
    topics = [a.topic] if a.topic else []
    if a.topics_file:
        lines = Path(a.topics_file).read_text(encoding="utf-8").splitlines()
        topics += [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]
    if not topics:
        sys.exit("Give a topic or --topics-file.")
    return topics


def _options(a):
    from .collector import CollectOptions

    return CollectOptions(
        papers=_split(a.papers, SOURCES), sites=_split(a.sites, SITES), limit=a.limit, pages=a.pages,
        min_score=a.min_score, full_text=a.full_text, allow_enroll=a.allow_enroll, show=a.show,
        dry_run=a.dry_run, enrich=a.enrich, expand=a.expand, workers=a.workers, since=a.since or "",
        until=a.until or "", max_llm_calls=a.max_llm_calls, snowball=a.snowball, recommend=a.recommend,
        auto_expand=a.auto_expand, adaptive=a.adaptive, quota=a.quota, skip_known=not a.refetch_known,
        respect_health=not a.ignore_health)


def cmd_collect(a):
    from .collector import run_collect, summary_table
    from .config import STORE_DIR

    opts, store = _options(a), LayeredStore()
    total_added, interrupted = 0, False
    for topic in _topics(a):
        print(f"\n######## {topic}")
        res = run_collect(topic, opts, store)
        print("\n" + summary_table(res))
        total_added += res.added
        if res.interrupted:
            interrupted = True
            break
    verb = "would be added (dry run)" if opts.dry_run else f"new documents stored in {STORE_DIR}"
    print(f"\nDone. {total_added if not opts.dry_run else '-'} {verb}")
    return 130 if interrupted else 0


def cmd_search(a):
    store = LayeredStore()
    filtered = any([a.source, a.kind, a.tier, a.license])
    rows = store.search(a.query, a.blocks, a.n * (6 if filtered else 1), a.layer)
    if a.source:
        rows = [r for r in rows if r["source"] == a.source]
    if a.kind:
        rows = [r for r in rows if r["kind"] == a.kind]
    if a.tier:
        rows = [r for r in rows if r["tier"] == a.tier]
    if a.license:
        from .corpus import normalize_license

        want = normalize_license(a.license)
        rows = [r for r in rows if normalize_license((store.get_doc(r["url"]) or {}).get("license")) == want]
    rows = rows[: a.n]
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    routed = store.route(a.query, a.blocks, a.layer)
    print("Routed to blocks: " + ", ".join(f"{p.split('layers/')[-1][:-7]} ({g:.2f})" for _, p, g in routed))
    for i, r in enumerate(rows, 1):
        print(f"\n{i}. {r['title']}\n   {r['source']} | {r['kind']} | {r['tier'] or '-'} | score {r['score']}\n   {r['url']}")
        if a.text:
            print("   " + store.get_text(r["block"], r["doc_id"])[:1500].replace("\n", "\n   "))
        else:
            print("   " + (r["summary"] or "")[:300])


def cmd_stats(a):
    s = LayeredStore().stats()
    if a.json:
        print(json.dumps(s, indent=2))
        return
    for b in s["blocks"]:
        print(f"  {b['layer']:12} / {b['topic']:30} {b['docs']:6} docs")
    raw, comp, disk = s["raw_text_bytes"], s["compressed_text_bytes"], s["disk_bytes"]
    print(f"\n  {s['total_docs']} docs | raw text {raw / 1e6:.2f} MB -> compressed {comp / 1e6:.2f} MB"
          + (f" ({raw / comp:.1f}x)" if comp else "")
          + f" | total on disk incl. search index {disk / 1e6:.2f} MB")
    for key, label in (("by_source", "source"), ("by_license", "license"), ("by_tier", "tier"), ("by_lang", "language")):
        if s.get(key):
            print(f"  by {label}: " + ", ".join(f"{k or '-'}={v}" for k, v in sorted(s[key].items(), key=lambda kv: -kv[1])))


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "doc"


def cmd_export(a):
    docs = (d for d in LayeredStore().iter_docs(a.layer) if (d["score"] or 0) >= a.min_score)
    n = 0
    if a.format == "markdown":
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        for d in docs:
            head = "\n".join(f"{k}: {json.dumps(d[k], ensure_ascii=False)}"
                             for k in ("title", "url", "source", "kind", "license", "score", "tier", "published"))
            (out / f"{n:05d}-{_slug(d['title'])}.md").write_text(
                f"---\n{head}\n---\n\n{d['text'] or d['summary']}\n", encoding="utf-8")
            n += 1
    elif a.format == "csv":
        cols = ["url", "title", "source", "kind", "published", "license", "score", "tier", "summary", "text"]
        with Path(a.out).open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for d in docs:
                w.writerow(d)
                n += 1
    else:
        with Path(a.out).open("w", encoding="utf-8") as f:
            for d in docs:
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
                n += 1
    print(f"Wrote {n} documents to {a.out}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="infocollector", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"infocollector {_version()}")
    p.add_argument("-v", "--verbose", action="count", default=0, help="debug logging (and tracebacks on errors)")
    p.add_argument("-q", "--quiet", action="store_true", help="only warnings and errors")
    p.add_argument("--home", metavar="DIR", help="data folder for this run (default: ./data or INFOCOLLECTOR_HOME)")
    p.add_argument("--log-json", action="store_true", help="log as JSON lines (also: config log_json)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("sources", help="list sources and sites")
    s.add_argument("--check", action="store_true", help="test that each site's start page loads")
    s.add_argument("--health", action="store_true", help="live-ping every paper source and show its health record")
    s.set_defaults(fn=cmd_sources)

    s = sub.add_parser("login", help="sign in to a site once (opens a browser)")
    s.add_argument("site", choices=list(SITES))
    s.set_defaults(fn=cmd_login)

    s = sub.add_parser("collect", help="collect material on a topic")
    s.add_argument("topic", nargs="?", help="topic (or use --topics-file)")
    s.add_argument("--topics-file", help="text file with one topic per line (# comments allowed)")
    s.add_argument("--papers", default=DEFAULT_PAPER_SOURCES, help="comma list, 'all' or 'none'")
    s.add_argument("--sites", default="none", help="comma list of site names, 'all' or 'none'")
    s.add_argument("--limit", type=int, default=30, help="results per paper source")
    s.add_argument("--pages", type=int, default=20, help="page budget per site")
    s.add_argument("--min-score", type=float, default=4.0)
    s.add_argument("--since", help="only papers published on/after this date (YYYY, YYYY-MM or YYYY-MM-DD)")
    s.add_argument("--until", help="only papers published on/before this date")
    s.add_argument("--expand", type=int, default=0, metavar="N", help="also search N query variants of the topic")
    s.add_argument("--workers", type=int, default=4, help="parallel API sources / downloads")
    s.add_argument("--max-llm-calls", type=int, default=None, help="cap Claude calls (falls back to heuristics)")
    s.add_argument("--enrich", action="store_true", help="look up missing licenses / open PDFs / full text")
    s.add_argument("--dry-run", action="store_true", help="fetch and rank but store nothing")
    s.add_argument("--full-text", action="store_true", help="download open-access PDFs and store full text")
    s.add_argument("--allow-enroll", action="store_true", help="let the agent click Enroll/Audit (asks you each time)")
    s.add_argument("--show", action="store_true", help="show the browser instead of running headless")
    g = s.add_argument_group("discovery")
    g.add_argument("--snowball", type=int, default=0, metavar="N",
                   help="also collect references + citing works of the N best papers")
    g.add_argument("--recommend", type=int, default=0, metavar="N",
                   help="also collect Semantic Scholar recommendations for the N best papers")
    g.add_argument("--auto-expand", type=int, default=0, metavar="N",
                   help="add N queries suggested by thin areas of the store for this topic")
    g.add_argument("--adaptive", action="store_true", help="stop query variants once they stop finding new relevant docs")
    g.add_argument("--quota", type=int, default=0, metavar="N", help="store at most N new docs per topic per run")
    g.add_argument("--refetch-known", action="store_true", help="re-download full text even for docs already stored")
    g.add_argument("--ignore-health", action="store_true", help="also try sources that are cooling down after failures")
    s.set_defaults(fn=cmd_collect)

    s = sub.add_parser("search", help="search the store (routes to the best blocks)")
    s.add_argument("query")
    s.add_argument("-n", type=int, default=10)
    s.add_argument("--blocks", type=int, default=3, help="how many blocks the router opens (top-k)")
    s.add_argument("--layer")
    s.add_argument("--source")
    s.add_argument("--kind")
    s.add_argument("--tier")
    s.add_argument("--license", help="e.g. cc-by (messy forms are normalised)")
    s.add_argument("--json", action="store_true")
    s.add_argument("--text", action="store_true", help="print full-text excerpt")
    s.set_defaults(fn=cmd_search)

    s = sub.add_parser("stats", help="show layers, blocks and compression")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_stats)

    s = sub.add_parser("export", help="export documents (jsonl, csv or a folder of markdown files)")
    s.add_argument("out")
    s.add_argument("--format", choices=["jsonl", "csv", "markdown"], default="jsonl")
    s.add_argument("--layer")
    s.add_argument("--min-score", type=float, default=0)
    s.set_defaults(fn=cmd_export)

    s = sub.add_parser("build-corpus", help="build a cleaned, deduplicated train/val dataset")
    s.add_argument("out_dir")
    s.add_argument("--min-score", type=float, default=5)
    s.add_argument("--licenses", default="noncommercial-training",
                   help="which licences to include: 'noncommercial-training' (default: open licences, no ND, no "
                        "unknown), 'commercial-ok', 'any-open', 'all', or a comma list. See USAGE_RULES.md")
    s.add_argument("--chunk-tokens", type=int, default=1024)
    s.add_argument("--overlap", type=int, default=128)
    s.add_argument("--val-fraction", type=float, default=0.02)
    s.add_argument("--seed", type=int, default=0)
    from .cmds.corpus_cmds import CLI_OPTIONS

    for opt in CLI_OPTIONS:
        s.add_argument(opt["flag"], dest=opt["param"], **opt["kwargs"])

    def cmd_build_corpus(a):
        from .corpus import build_corpus

        params = {"min_score": a.min_score, "licenses": a.licenses, "chunk_tokens": a.chunk_tokens,
                  "overlap": a.overlap, "val_fraction": a.val_fraction, "seed": a.seed}
        params.update({opt["param"]: getattr(a, opt["param"]) for opt in CLI_OPTIONS})
        r = build_corpus(a.out_dir, **params)
        print(f"Wrote {r['train_chunks']} train / {r['val_chunks']} val chunks from {r['docs']} docs "
              f"(~{r['tokens']:,} tokens) to {a.out_dir}\nDropped: {r['dropped']}")

    s.set_defaults(fn=cmd_build_corpus)

    from .cmds import register_all

    register_all(sub)

    a = p.parse_args(argv)
    if a.home:
        from . import config

        if Path(a.home).expanduser().resolve() != config.HOME:
            sys.exit("--home must be given on the command line itself (it is applied before startup); "
                     "for programmatic calls set INFOCOLLECTOR_HOME instead")
    from . import config

    log.setup(-1 if a.quiet else a.verbose, json_lines=a.log_json or bool(config.get("log_json")),
              log_file=config.HOME / "logs" / "infocollector.log")
    try:
        return a.fn(a) or 0
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    except (BrokenPipeError, SystemExit):
        raise
    except Exception as e:
        if a.verbose:
            raise
        print(f"error: {type(e).__name__}: {e}  (run with -v for a traceback)", file=sys.stderr)
        return 1


def entry():
    sys.exit(main())


if __name__ == "__main__":
    entry()
