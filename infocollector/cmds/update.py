"""`update` re-runs every topic collected before (using its saved options); `runs` shows history."""

from __future__ import annotations

import json

from .. import storage
from ..collector import CollectOptions, run_collect, summary_table


def run_update(a):
    store = storage.LayeredStore()
    topics = store.list_topics()
    if a.topic:
        topics = [t for t in topics if t["topic"] in a.topic]
    if not topics:
        print("No topics recorded yet. Run `infocollector collect <topic>` first.")
        return 0
    total = 0
    for t in topics:
        opts = CollectOptions.from_json(json.dumps(t["options"]))
        opts.dry_run = a.dry_run
        if a.since:
            opts.since = a.since
        print(f"\n######## {t['topic']}  (last run {t['last_run']}, {t['runs']} runs)")
        res = run_collect(t["topic"], opts, store)
        print("\n" + summary_table(res))
        total += res.added
        if res.interrupted:
            return 130
    print(f"\nDone. {total} new documents." if not a.dry_run else "\nDry run complete.")
    return 0


def run_runs(a):
    runs = storage.LayeredStore().list_runs(a.limit)
    if not runs:
        print("No runs recorded yet.")
    for r in runs:
        print(f"#{r['id']:<4} {r['started']}  {r['status']:11} +{r['added']:<4} of {r['fetched']:<5} "
              f"{r['topic']}  [{','.join(r['sources'])[:40]}]" + (f"  ! {r['notes'][:60]}" if r["notes"] else ""))
    return 0


def register(sub):
    s = sub.add_parser("update", help="re-run all previously collected topics with their saved options")
    s.add_argument("topic", nargs="*", help="only these topics (default: all)")
    s.add_argument("--since", help="only papers published on/after this date")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=run_update)

    s = sub.add_parser("runs", help="show collection run history")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(fn=run_runs)
