"""`find` (hybrid search with filters, boolean queries, saved searches, export) and `similar`."""

from __future__ import annotations

import json
import sys


def _store():
    from .. import storage

    return storage.LayeredStore()


def _print(results, as_json: bool, color: bool, from_cache: bool = False) -> None:
    if as_json:
        print(json.dumps(results, indent=2, default=str))
        return
    if not results:
        print("no results")
        return
    for i, r in enumerate(results, 1):
        bits = [r.get("source") or "", r.get("kind") or "", (r.get("published") or "")[:4],
                f"score {r['score']}" if r.get("score") is not None else ""]
        print(f"{i:>2}. {r['title']}  [{', '.join(b for b in bits if b)}]")
        print(f"    {r['url']}")
        if r.get("snippet"):
            print(f"    {r['snippet']}")
    if from_cache:
        print("(cached)")


def cmd_find(a):
    from .. import search

    if a.list_saved:
        saved = search.load_saved()
        if a.json:
            print(json.dumps(saved, indent=2))
        else:
            for name, s in sorted(saved.items()):
                print(f"{name}: {s.get('query', '')}")
            if not saved:
                print("no saved searches")
        return
    opts = {"n": a.n, "offset": a.offset, "titles": a.titles, "layer": a.layer}
    query = a.query
    if a.run:
        s = search.load_saved().get(a.run)
        if s is None:
            sys.exit(f"no saved search named {a.run!r} (see --list-saved)")
        query = " ".join(x for x in (s.get("query", ""), a.query or "") if x)

        if a.titles is False and s.get("titles"):
            opts["titles"] = True
        if a.layer is None and s.get("layer"):
            opts["layer"] = s["layer"]
    if not query:
        sys.exit("find: give a query (or --run NAME / --list-saved)")
    if a.save:
        search.save_search(a.save, query, titles=opts["titles"], layer=opts["layer"])
        print(f"saved search {a.save!r}", file=sys.stderr)
    st = _store()
    results, cached = search.cached_search(st, query, color=a.color, use_cache=not a.no_cache, **opts)
    if a.out:
        p = search.export_results(results, a.out)
        print(f"wrote {len(results)} result(s) to {p}", file=sys.stderr)
    _print(results, a.json, a.color, cached)


def cmd_similar(a):
    from .. import search

    try:
        res = search.similar(_store(), a.ref, a.n)
    except (LookupError, RuntimeError) as e:
        sys.exit(str(e))
    if a.json:
        print(json.dumps(res, indent=2, default=str))
        return
    if not res:
        print("no embedded documents to compare (run: infocollector embed-index)")
    for i, r in enumerate(res, 1):
        print(f"{i:>2}. {r['similarity']:.3f}  {r['title']}\n    {r['url']}")


def register(sub) -> None:
    s = sub.add_parser(
        "find", help="hybrid search: find \"query\" [source:arxiv year:>2022 license:cc-by ...] (AND/OR/NOT, \"phrases\")")
    s.add_argument("query", nargs="?")
    s.add_argument("-n", type=int, default=10)
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--titles", action="store_true", help="match titles only (fast)")
    s.add_argument("--layer")
    s.add_argument("--color", action="store_true", help="ANSI highlight instead of **")
    s.add_argument("--out", help="export results to FILE (.jsonl or .csv)")
    s.add_argument("--save", metavar="NAME", help="save this search under NAME")
    s.add_argument("--run", metavar="NAME", help="run a saved search")
    s.add_argument("--list-saved", action="store_true")
    s.add_argument("--no-cache", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_find)

    s = sub.add_parser("similar", help="documents most similar to one (embedding cosine)")
    s.add_argument("ref", help="URL, key or arXiv id")
    s.add_argument("-n", type=int, default=10)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_similar)
