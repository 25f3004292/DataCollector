"""Feedback-driven ranking commands: label, labels, label-suggest, train, embed-index, why."""

from __future__ import annotations

import json
import sys
from collections import Counter

LABEL_VALUES = {"good": 1, "bad": -1, "clear": 0}


def _store():
    from .. import storage

    return storage.LayeredStore()


def _need(store, *names):
    missing = [n for n in names if not hasattr(store, n)]
    if missing:
        sys.exit(f"this version of the store lacks {', '.join(missing)} (storage upgrade not installed yet)")


def _emit(a, obj, text_fn):
    if getattr(a, "json", False):
        print(json.dumps(obj, indent=2, default=str))
    else:
        text_fn(obj)


def cmd_label(a):
    st = _store()
    _need(st, "set_label")
    v = LABEL_VALUES[a.value]
    done = 0
    for url in a.urls:
        doc = st.get_doc(url) if hasattr(st, "get_doc") else None
        key = doc["url"] if doc else url
        if doc is None:
            print(f"  ? not in store (labelling anyway): {url}", file=sys.stderr)
        st.set_label(key, v)
        done += 1
    print(f"{a.value}: {done} url(s)")


def cmd_labels(a):
    st = _store()
    _need(st, "get_labels")
    c = Counter(st.get_labels().values())
    out = {"good": c.get(1, 0), "bad": c.get(-1, 0), "total": c.get(1, 0) + c.get(-1, 0)}
    _emit(a, out, lambda o: print(f"labels: {o['good']} good, {o['bad']} bad ({o['total']} total)"))


def cmd_label_suggest(a):
    from .. import learn

    st = _store()
    labels = st.get_labels() if hasattr(st, "get_labels") else {}
    model = learn.load_model()
    cands = []
    for d in st.iter_docs(topic=a.topic) if a.topic else st.iter_docs():
        if labels.get(d["url"]):
            continue
        if model is not None:
            p = model.predict(learn.featurize(d, a.topic))
            cands.append((abs(p - 0.5), p, d))
        elif d.get("score") is not None:
            cands.append((abs(d["score"] - 5.0) / 10, d["score"] / 10, d))
    cands.sort(key=lambda x: x[0])
    out = [{"url": d["url"], "title": d["title"], "p": round(p, 3), "score": d.get("score")}
           for _, p, d in cands[:a.n]]

    def show(rows):
        mode = "model" if model is not None else "mid-scored"
        print(f"{len(rows)} doc(s) to label next ({mode}):")
        for r in rows:
            print(f"  p={r['p']:.2f}  {r['title'][:70]}\n        {r['url']}")

    _emit(a, out, show)


def cmd_train(a):
    from .. import learn

    st = _store()
    _need(st, "get_labels")
    ex = learn.labeled_examples(st, a.topic)
    pos = sum(1 for _, y in ex if y)
    model = learn.train_from_store(st, a.topic)
    if model is None:
        sys.exit(f"need at least {learn.MIN_LABELS} labels with both good and bad ones "
                 f"(have {pos} good, {len(ex) - pos} bad)")
    path = model.save()
    acc = learn.accuracy(model, ex)
    out = {"good": pos, "bad": len(ex) - pos, "train_accuracy": round(acc, 3), "path": str(path)}
    _emit(a, out, lambda o: print(f"trained on {o['good']} good / {o['bad']} bad; "
                                  f"training accuracy {o['train_accuracy']:.0%}; saved to {o['path']}"))


def cmd_embed_index(a):
    from .. import embed

    st = _store()
    _need(st, "missing_embeddings", "put_embedding")
    todo = st.missing_embeddings(a.limit)
    wanted = {(b, i) for b, i in todo}
    done = 0
    if wanted:
        for d in st.iter_docs():
            key = (d["block"], d["id"])
            if key not in wanted:
                continue
            text = " ".join([d["title"] or "", d["summary"] or "", (d["text"] or "")[:2000]])
            st.put_embedding(d["block"], d["id"], embed.pack(embed.embed(text)))
            wanted.discard(key)
            done += 1
            if not wanted:
                break
    _emit(a, {"embedded": done, "requested": len(todo)}, lambda o: print(f"embedded {o['embedded']} doc(s)"))


def cmd_why(a):
    from .. import ranker
    from ..models import Document

    st = _store()
    _need(st, "get_doc")
    d = st.get_doc(a.ref)
    if d is None:
        sys.exit(f"no such document: {a.ref}")
    doc = Document(url=d["url"], title=d["title"], source=d["source"], text=d.get("text", ""),
                   summary=d.get("summary", ""), authors=d.get("authors", []), published=d.get("published", ""),
                   kind=d.get("kind", "paper"), license=d.get("license", ""), citations=d.get("citations"),
                   categories=d.get("categories", []))
    topic = a.topic or d["title"]
    gold = None
    if a.gold:
        from .. import learn

        gold = learn.gold_centroid(st, a.topic)
    res = ranker.explain(doc, topic, gold=gold)
    res["url"] = doc.url
    res["stored_score"] = d.get("score")
    res["stored_tier"] = d.get("tier")

    def show(r):
        print(f"{doc.title}\n  topic: {topic}" + ("" if a.topic else "  (no --topic: using the title)"))
        for k, v in r["components"].items():
            print(f"  {k:<18}{v:+.2f}")
        print(f"  {'=> score':<18}{r['score']:.2f}   tier: {r['tier']}   "
              f"(stored: {r['stored_score']} / {r['stored_tier']})")

    _emit(a, res, show)


def register(sub) -> None:
    s = sub.add_parser("label", help="mark documents good/bad (trains the learned ranker)")
    s.add_argument("value", choices=list(LABEL_VALUES))
    s.add_argument("urls", nargs="+", metavar="url")
    s.set_defaults(fn=cmd_label)

    s = sub.add_parser("labels", help="count your good/bad labels")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_labels)

    s = sub.add_parser("label-suggest", help="suggest the most informative documents to label next")
    s.add_argument("--topic")
    s.add_argument("-n", type=int, default=10)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_label_suggest)

    s = sub.add_parser("train", help="train the learned ranker from your labels")
    s.add_argument("--topic")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_train)

    s = sub.add_parser("embed-index", help="compute embeddings for documents that lack one")
    s.add_argument("--limit", type=int)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_embed_index)

    s = sub.add_parser("why", help="explain a document's score")
    s.add_argument("ref", help="URL, key or arXiv id")
    s.add_argument("--topic")
    s.add_argument("--gold", action="store_true", help="include the gold-centroid term")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_why)
