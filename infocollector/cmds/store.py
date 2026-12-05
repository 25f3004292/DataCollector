"""`infocollector store ...` maintenance commands."""

from __future__ import annotations

import sys


def _store():
    from ..storage import LayeredStore

    return LayeredStore()


def _mb(n: int) -> str:
    return f"{n / 1e6:.2f} MB"


def cmd_verify(a):
    st = _store()
    problems = st.verify()
    if not problems:
        print("OK: store is consistent")
        return
    for p in problems:
        print("  -", p)
    if a.fix:
        print(f"Repaired router counts for {st.repair_counts()} block(s); re-run verify to check the rest.")
    sys.exit(1)


def cmd_compact(a):
    saved = _store().compact()
    print(f"Compacted; saved {_mb(saved)}")


def cmd_backup(a):
    p = _store().backup(a.zip)
    print(f"Backup written to {p} ({_mb(p.stat().st_size)})")


def cmd_restore(a):
    try:
        n = _store().restore(a.zip, force=a.force)
    except FileExistsError as e:
        sys.exit(f"{e} (use --force)")
    print(f"Restored {n} database file(s) from {a.zip}")


def cmd_prune(a):
    lic = [x for x in a.license_not_in.split(",")] if a.license_not_in is not None else None
    if a.min_score is None and a.source is None and lic is None:
        sys.exit("prune: give at least one of --min-score, --source, --license-not-in")
    hits = _store().prune(a.min_score, a.source, lic, dry_run=not a.apply)
    for h in hits[:30]:
        print(f"  {h['score']!s:>5} {h['source']:12} {h['title'][:70]}")
    if len(hits) > 30:
        print(f"  ... and {len(hits) - 30} more")
    print(f"{'Removed' if a.apply else 'Would remove'} {len(hits)} document(s)" + ("" if a.apply else " (use --apply)"))


def cmd_remove(a):
    if _store().remove(a.url):
        print("Removed.")
    else:
        sys.exit("Not found.")


def cmd_dedupe(a):
    rem = _store().dedupe_existing(dry_run=not a.apply)
    for r in rem[:30]:
        print(f"  - {r['title'][:70]}\n      {r['url']}  (keeping {r['kept_url']})")
    print(f"{'Removed' if a.apply else 'Would remove'} {len(rem)} duplicate(s)" + ("" if a.apply else " (use --apply)"))


def cmd_show(a):
    d = _store().get_doc(a.ref)
    if not d:
        sys.exit("Not found.")
    for k in ("title", "url", "source", "kind", "published", "authors", "license", "score", "tier", "lang",
              "quality", "added_at", "block"):
        v = d[k]
        print(f"{k:10} {', '.join(v) if isinstance(v, list) else v}")
    print("\n" + (d["text"] or d["summary"] or "")[:1500])


def cmd_list(a):
    n = 0
    for d in _store().iter_docs(a.layer, source=a.source):
        print(f"{d['score']!s:>5} {d['source']:12} {d['title'][:60]:60} {d['url']}")
        n += 1
        if n >= a.limit:
            break
    print(f"({n} shown)")


def cmd_failed(a):
    st = _store()
    if a.action == "clear":
        print(f"Cleared {st.clear_failed()} failed URL(s)")
        return
    rows = st.failed()
    for r in rows[:50]:
        print(f"  {r['url']}  {r['reason']}")
    print(f"({len(rows)} failed URL(s))")


def register(sub) -> None:
    p = sub.add_parser("store", help="store maintenance: verify, compact, backup, prune, ...")
    ss = p.add_subparsers(dest="store_cmd", required=True)

    s = ss.add_parser("verify", help="check store consistency")
    s.add_argument("--fix", action="store_true", help="also repair router doc counts")
    s.set_defaults(fn=cmd_verify)
    ss.add_parser("compact", help="VACUUM + optimise indexes").set_defaults(fn=cmd_compact)
    s = ss.add_parser("backup", help="write a zip snapshot")
    s.add_argument("zip")
    s.set_defaults(fn=cmd_backup)
    s = ss.add_parser("restore", help="restore from a zip snapshot")
    s.add_argument("zip")
    s.add_argument("--force", action="store_true", help="overwrite a non-empty store")
    s.set_defaults(fn=cmd_restore)
    s = ss.add_parser("prune", help="remove docs matching ALL criteria (dry run unless --apply)")
    s.add_argument("--min-score", type=float, help="remove docs scored below this")
    s.add_argument("--source")
    s.add_argument("--license-not-in", help="comma list of licenses to keep; others are removed")
    s.add_argument("--apply", action="store_true")
    s.set_defaults(fn=cmd_prune)
    s = ss.add_parser("remove", help="remove one document")
    s.add_argument("url")
    s.set_defaults(fn=cmd_remove)
    s = ss.add_parser("dedupe", help="remove cross-block duplicates by title (dry run unless --apply)")
    s.add_argument("--apply", action="store_true")
    s.set_defaults(fn=cmd_dedupe)
    s = ss.add_parser("show", help="show one document")
    s.add_argument("ref", help="URL, arXiv id or key (arxiv:/doi:/url:)")
    s.set_defaults(fn=cmd_show)
    s = ss.add_parser("list", help="list stored documents")
    s.add_argument("--layer")
    s.add_argument("--source")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(fn=cmd_list)
    s = ss.add_parser("failed", help="list or clear the negative cache of failed URLs")
    s.add_argument("action", nargs="?", choices=["list", "clear"], default="list")
    s.set_defaults(fn=cmd_failed)

    # ---- round 2: versions, snapshots, import/merge, rebuilds, size budget (171-180)
    s = ss.add_parser("history", help="earlier versions of one document's text")
    s.add_argument("ref")
    s.set_defaults(fn=cmd_history)
    s = ss.add_parser("snapshot", help="named snapshots of which documents the store holds")
    s.add_argument("action", choices=["create", "list", "diff"])
    s.add_argument("names", nargs="*", help="create NAME | diff OLD NEW")
    s.set_defaults(fn=cmd_snapshot)
    s = ss.add_parser("fingerprint", help="print the store fingerprint (for corpus lineage)")
    s.set_defaults(fn=lambda a: print(_store().fingerprint()))
    s = ss.add_parser("import", help="add documents from an exported .jsonl file")
    s.add_argument("jsonl")
    s.set_defaults(fn=cmd_import_jsonl)
    s = ss.add_parser("merge", help="copy documents and labels from another data folder's store")
    s.add_argument("other", help="path to the other store folder (…/data/store) or its data folder")
    s.set_defaults(fn=cmd_merge)
    ss.add_parser("reindex", help="rebuild search indexes and router profiles from the documents").set_defaults(
        fn=cmd_reindex)
    s = ss.add_parser("gc", help="delete stale temp/lock/orphan files (never touches documents)")
    s.add_argument("--min-age", type=float, default=3600, help="only files older than this many seconds")
    s.set_defaults(fn=cmd_gc)
    s = ss.add_parser("evict", help="shrink the store to a size budget, lowest-score docs first (dry run unless --apply)")
    s.add_argument("max_mb", type=float)
    s.add_argument("--apply", action="store_true")
    s.set_defaults(fn=cmd_evict)


def cmd_history(a):
    h = _store().doc_history(a.ref)
    if not h:
        print("no earlier versions")
    for v in h:
        print({k: v[k] for k in v if k != "text"}, "\n   ", (v.get("text") or "")[:200].replace("\n", " "))


def cmd_snapshot(a):
    from ..storage import store_lock

    st = _store()
    if a.action == "create":
        if len(a.names) != 1:
            sys.exit("usage: store snapshot create NAME")
        with store_lock():
            fp = st.snapshot_create(a.names[0])
        print(f"snapshot {a.names[0]!r} created (fingerprint {fp[:16]})")
    elif a.action == "list":
        rows = st.snapshot_list()
        for r in rows:
            import time

            print(f"  {r['name']:20} {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['ts']))}  "
                  f"{r['n']:6} docs  {r['fingerprint'][:16]}")
        if not rows:
            print("no snapshots")
    else:
        if len(a.names) != 2:
            sys.exit("usage: store snapshot diff OLD NEW")
        d = st.snapshot_diff(*a.names)
        print(f"+{len(d['added'])} added, -{len(d['removed'])} removed")
        for u in d["added"][:50]:
            print("  +", u)
        for u in d["removed"][:50]:
            print("  -", u)


def cmd_import_jsonl(a):
    from ..storage import store_lock

    with store_lock():
        added, skipped = _store().import_jsonl(a.jsonl)
    print(f"imported {added}, skipped {skipped}")


def cmd_merge(a):
    from pathlib import Path

    from ..storage import store_lock

    other = Path(a.other)
    if (other / "store" / "router.sqlite").exists():
        other = other / "store"
    if not (other / "router.sqlite").exists():
        sys.exit(f"no store found at {a.other}")
    with store_lock():
        r = _store().merge_from(other)
    print(f"merged: {r['added']} added, {r['skipped']} duplicates skipped")


def cmd_reindex(a):
    from ..storage import store_lock

    with store_lock():
        n = _store().reindex()
    print(f"reindexed {n} documents")


def cmd_gc(a):
    r = _store().gc(a.min_age)
    print(", ".join(f"{k}={len(v) if isinstance(v, list) else v}" for k, v in r.items()) or "nothing to clean")


def cmd_evict(a):
    from ..storage import store_lock

    with store_lock():
        gone = _store().evict(a.max_mb, dry_run=not a.apply)
    verb = "removed" if a.apply else "would remove"
    print(f"{verb} {len(gone)} document(s)")
    for d in gone[:30]:
        print(f"  [{d.get('score')}] {str(d.get('title', ''))[:80]}")
    if gone and not a.apply:
        print("re-run with --apply to delete them")
