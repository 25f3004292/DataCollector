"""`fetch-fulltext` (118) and `import` (124-126): get more and better text into the store."""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor

from .. import storage
from ..models import Document


def _doc_from_row(d: dict) -> Document:
    return Document(url=d["url"], title=d["title"], source=d["source"], summary=d.get("summary") or "",
                    kind=d.get("kind") or "paper", license=d.get("license") or "", pdf_url=d.get("pdf_url") or "",
                    published=d.get("published") or "")


def cmd_fetch_fulltext(a):
    """Backfill full text for docs that only have an abstract."""
    from ..papers import resolve_fulltext

    store = storage.LayeredStore()
    todo = []
    for d in store.iter_docs(a.layer, source=a.source, text_status="abstract"):
        todo.append(d)
        if a.limit and len(todo) >= a.limit:
            break
    print(f"{len(todo)} abstract-only document(s) to try" + (" (dry run)" if a.dry_run else ""))
    if a.dry_run or not todo:
        return 0

    def work(d):
        return d, resolve_fulltext(_doc_from_row(d))

    ok = 0
    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        for d, text in ex.map(work, todo):
            if text and len(text) > len(d.get("text") or ""):
                with storage.store_lock():
                    if store.update_text(d["url"], text):
                        ok += 1
                        print(f"  + {len(text):>7,} chars  {d['title'][:80]}")
            else:
                print(f"  - no full text   {d['title'][:80]}")
    print(f"Upgraded {ok}/{len(todo)} document(s) to full text.")
    return 0


def cmd_import(a):
    """Import a reading list (seed list / .bib / .ris) or an exported .jsonl back into the store."""
    from .. import importers
    from ..ranker import rank

    store = storage.LayeredStore()
    if a.path.lower().endswith(".jsonl"):
        with storage.store_lock():
            added, skipped = store.import_jsonl(a.path)
        print(f"Imported {added} document(s), skipped {skipped} duplicate(s)/invalid line(s).")
        return 0
    docs = importers.read_any(a.path)
    if not docs:
        sys.exit(f"nothing recognisable in {a.path} (expected DOIs/arXiv ids/URLs, BibTeX or RIS)")
    print(f"Read {len(docs)} item(s) from {a.path}")
    if not a.offline:
        with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
            docs = list(ex.map(importers.resolve, docs))
    docs = [d for d in docs if d.title]
    topic = a.topic or "imported"
    rank(docs, topic)
    added = 0
    for d in docs:
        if a.dry_run:
            print(f"  would add  {d.title[:90]}")
            continue
        with storage.store_lock():
            if store.add(d, topic):
                added += 1
                print(f"  + {d.title[:90]}")
    if not a.dry_run:
        print(f"Added {added} new document(s) under topic '{topic}' ({len(docs) - added} already known).")
    return 0


def register(sub) -> None:
    s = sub.add_parser("fetch-fulltext", help="backfill full text for abstract-only documents")
    s.add_argument("--layer")
    s.add_argument("--source", help="only documents from this source")
    s.add_argument("--limit", type=int, default=0, help="at most N documents (0 = all)")
    s.add_argument("--workers", type=int, default=4)
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_fetch_fulltext)

    s = sub.add_parser("import", help="import a reading list (DOIs/arXiv ids/URLs, .bib, .ris) or an exported .jsonl")
    s.add_argument("path")
    s.add_argument("--topic", help="topic (block) to file the items under (default: imported)")
    s.add_argument("--offline", action="store_true", help="don't look items up online (keep what the file says)")
    s.add_argument("--workers", type=int, default=4)
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_import)
