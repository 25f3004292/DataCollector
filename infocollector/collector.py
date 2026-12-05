"""The collect workflow (used by `collect` and `update`): fetch -> filter -> rank -> enrich -> store.

API sources are fetched in parallel threads (the HTTP layer rate-limits per host, so this is polite);
site crawls run one after another because they drive a real browser.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass, field

from . import health, llm, net, storage
from .config import PROFILES_DIR, STORE_DIR
from .models import Document
from .normalize import normalize_date
from .papers import SOURCES, cited_by, enrich, references, resolve_fulltext, s2_recommendations
from .ranker import expand_topic, rank, set_llm_budget
from .sites import SITES

log = logging.getLogger("infocollector.collect")


@dataclass
class CollectOptions:
    papers: list[str] = field(default_factory=list)
    sites: list[str] = field(default_factory=list)
    limit: int = 30
    pages: int = 20
    min_score: float = 4.0
    full_text: bool = False
    allow_enroll: bool = False
    show: bool = False
    dry_run: bool = False
    enrich: bool = False
    expand: int = 0                 # extra query variants per topic (0 = just the topic)
    workers: int = 4
    since: str = ""                 # keep papers published on/after this date (YYYY[-MM[-DD]])
    until: str = ""
    max_llm_calls: int | None = None
    snowball: int = 0               # follow references + citing works of the N best kept papers (121)
    recommend: int = 0              # Semantic Scholar recommendations for the N best kept papers (122)
    auto_expand: int = 0            # add N queries suggested by the store's thin areas for this topic (127)
    adaptive: bool = False          # stop trying query variants once they stop yielding new relevant docs (128)
    quota: int = 0                  # max new docs stored per topic per run, 0 = unlimited (129)
    skip_known: bool = True         # skip enrich/full-text downloads for docs the store already has (130)
    respect_health: bool = True     # skip sources that are cooling down after repeated failures (103)
    new_only: bool = False          # drop docs the library already has before ranking (saves LLM calls)
    full_text_max: int = 0          # full text only for the N best-scored docs (0 = all kept docs)
    cancel: threading.Event | None = field(default=None, repr=False, compare=False)  # set() = stop ASAP

    def to_json(self) -> str:
        return json.dumps({k: v for k, v in self.__dict__.items() if k != "cancel"})

    @classmethod
    def from_json(cls, s: str) -> CollectOptions:
        data = json.loads(s or "{}")
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class SourceStat:
    fetched: int = 0
    kept: int = 0
    added: int = 0
    error: str = ""


@dataclass
class CollectResult:
    topic: str
    stats: dict[str, SourceStat] = field(default_factory=dict)
    interrupted: bool = False
    known: int = 0                                          # results skipped because the library already had them
    added_docs: list[dict] = field(default_factory=list)    # {url, title, source} of every doc stored this run

    @property
    def added(self) -> int:
        return sum(s.added for s in self.stats.values())

    @property
    def fetched(self) -> int:
        return sum(s.fetched for s in self.stats.values())


def in_date_range(published: str, since: str, until: str) -> bool:
    """Docs with an unknown date are kept; known dates must fall inside [since, until]."""
    p = normalize_date(published)
    if not p:
        return True
    if since and p[: len(since)] < since[: len(p)]:
        return False
    if until and p[: len(until)] > until[: len(p)]:
        return False
    return True


def _fetch_source(name: str, queries: list[str], limit: int) -> tuple[str, list[Document], str]:

    docs: list[Document] = []
    t0 = time.perf_counter()
    try:
        for q in queries:
            docs.extend(d for d in SOURCES[name](q, limit) if d.title)
    except Exception as e:  # one failing source must not stop the others
        err = f"{type(e).__name__}: {str(e)[:150]}"
        health.record(name, False, time.perf_counter() - t0, err)
        return name, docs, err
    health.record(name, True, time.perf_counter() - t0)
    return name, docs, ""


# ------------------------------------------------------------------ cancellation
# Stop must work at any moment, including while worker threads are downloading. Work runs in pools that the
# caller polls; on cancel the pool is abandoned (threads finish in the background, results are ignored) and
# KeyboardInterrupt unwinds run_collect, which keeps whatever was already stored.

def _check(o) -> None:
    if o.cancel is not None and o.cancel.is_set():
        raise KeyboardInterrupt


def _pool_map(o, fn, items, workers: int) -> list:
    items = list(items)
    if not items:
        return []
    ex = ThreadPoolExecutor(max_workers=max(1, min(workers, len(items))))
    futs = [ex.submit(fn, x) for x in items]
    try:
        pending = set(futs)
        while pending:
            _check(o)
            done, pending = wait(pending, timeout=0.25, return_when=FIRST_EXCEPTION)
            for f in done:
                if f.exception() is not None:
                    raise f.exception()
        return [f.result() for f in futs]
    except BaseException:
        ex.shutdown(wait=False, cancel_futures=True)
        raise
    finally:
        ex.shutdown(wait=False)


def _abortable(o, fn, *args):
    """Run one blocking call (e.g. LLM ranking) in a thread so cancel can interrupt the wait."""
    if o.cancel is None:
        return fn(*args)
    return _pool_map(o, lambda _: fn(*args), [0], 1)[0]


def _full_text(d: Document) -> None:
    if d.text:
        return
    d.text = resolve_fulltext(d) or (net.fetch_text(d.pdf_url) if d.pdf_url else "")


def _auto_queries(store, topic: str, n: int) -> list[str]:
    """Query suggestions from the store's thin spots that belong to this topic."""
    try:
        from .cmds.report import analyze
    except Exception:
        return []
    words = set(storage.slugify(topic).split("-"))
    out: list[str] = []
    for q in analyze(store).get("suggested_queries", []):
        if set(storage.slugify(q).split("-")) >= words and q.lower() != topic.lower() and q not in out:
            out.append(q)
    return out[:n]


def run_collect(topic: str, o: CollectOptions, store=None, say=print) -> CollectResult:
    res = CollectResult(topic)
    set_llm_budget(o.max_llm_calls)
    queries = expand_topic(topic, o.expand) if o.expand else [topic]
    store = store or storage.LayeredStore()
    if o.auto_expand:
        queries += [q for q in _auto_queries(store, topic, o.auto_expand) if q not in queries]
    if len(queries) > 1:
        say(f"Queries: {' | '.join(queries)}")
    say(f"LLM: {llm.describe()}")
    run_id = None if o.dry_run else store.start_run(topic, ",".join(o.papers + o.sites))
    status = "ok"
    try:
        _collect_papers(topic, queries, o, store, res, say)
        _collect_sites(topic, o, store, res, say)
    except KeyboardInterrupt:
        res.interrupted, status = True, "interrupted"
        say("\nInterrupted: keeping what was already stored.")
    finally:
        if run_id is not None:
            store.finish_run(run_id, res.added, res.fetched, status, "; ".join(
                f"{n}: {s.error}" for n, s in res.stats.items() if s.error))
            store.record_topic_run(topic, docs_added=res.added, options=json.loads(o.to_json()))
            from . import notify

            notify.send("collect_finished", {"topic": topic, "status": status, "added": res.added,
                                             "fetched": res.fetched,
                                             "errors": {n: s.error for n, s in res.stats.items() if s.error}})
    return res


def _sources_to_use(o, res, say) -> list[str]:
    names = []
    for n in o.papers:
        if o.respect_health and not health.is_healthy(n):
            res.stats.setdefault(n, SourceStat()).error = "skipped: cooling down after repeated failures"
            say(f"== {n}: skipped (cooling down after repeated failures; `sources --health` re-checks)")
            continue
        names.append(n)
    return names


def _rank_keep(docs, topic, o) -> list[Document]:
    if not docs:
        return []
    _abortable(o, rank, docs, topic)
    return [d for d in docs if (d.score or 0) >= o.min_score and d.tier != "off-topic"]


def _collect_papers(topic, queries, o, store, res, say) -> None:
    names = _sources_to_use(o, res, say)
    if not names:
        return
    keep: list[Document] = []
    seen_keys: set[str] = set()
    # adaptive mode runs the query variants one at a time so it can stop once they dry up
    batches = [[q] for q in queries] if o.adaptive and len(queries) > 1 else [queries]
    for bi, qs in enumerate(batches):
        fetched = _pool_map(o, lambda n, qs=qs: _fetch_source(n, qs, o.limit), names, o.workers)
        docs: list[Document] = []
        raw = sum(len(got) for _, got, _ in fetched)
        for name, got, err in fetched:
            st = res.stats.setdefault(name, SourceStat())
            st.fetched += len(got)
            st.error = st.error or err
            say(f"== {name}: fetched {len(got)}" + (f" for '{qs[0]}'" if len(batches) > 1 else "")
                + (f"  ! {err}" if err else ""))
            for d in got:
                k = storage.canonical_key(d)
                if k not in seen_keys and in_date_range(d.published, o.since, o.until):
                    seen_keys.add(k)
                    docs.append(d)
        if o.new_only:
            before = len(docs)
            docs = [d for d in docs if not store.knows(d)]
            res.known += before - len(docs)
            if before - len(docs):
                say(f"   {before - len(docs)} result(s) already in your library, skipped")
        if docs:
            say(f"   ranking {len(docs)} results...")
        kept = _rank_keep(docs, topic, o)
        new_rel = [d for d in kept if not store.knows(d)]
        keep += kept
        # yield = relevant docs that are new to this run AND the store, out of everything the variant returned
        if o.adaptive and bi > 0 and raw and len(new_rel) / raw < 0.1:
            say(f"   adaptive stop: '{qs[0]}' found little new ({len(new_rel)}/{raw}); skipping the rest")
            break
    found = _discover(keep, topic, o, seen_keys, say, res)
    if o.new_only:
        found = [d for d in found if not store.knows(d)]
    keep += found
    for d in keep:
        res.stats.setdefault(d.source, SourceStat()).kept += 1
    work = [d for d in keep if not (o.skip_known and store.knows(d))]
    if o.enrich:
        _pool_map(o, enrich, work, o.workers)
    if o.full_text:
        work = sorted(work, key=lambda d: -(d.score or 0))
        if o.quota:  # only the best `quota` new docs will be stored: don't download text for the rest
            work = work[: o.quota + 5]
        if o.full_text_max:
            work = work[: o.full_text_max]
        say(f"   downloading full text for {len(work)} document(s)...")
        _pool_map(o, _full_text, work, o.workers)
    _ingest(keep, topic, o, store, res, say)


def _discover(keep, topic, o, seen_keys, say, res=None) -> list[Document]:
    """Citation snowball + recommendations from the best kept papers (121, 122)."""
    if not (o.snowball or o.recommend) or not keep:
        return []
    best = sorted(keep, key=lambda d: -(d.score or 0))
    jobs = []
    for d in best[: o.snowball]:
        jobs += [lambda d=d: references(d, o.limit), lambda d=d: cited_by(d, o.limit)]
    for d in best[: o.recommend]:
        jobs.append(lambda d=d: s2_recommendations(d, o.limit))
    found: list[Document] = []
    for got in _pool_map(o, lambda f: f(), jobs, o.workers):
        for d in got or []:
            k = storage.canonical_key(d)
            if d.title and k not in seen_keys and in_date_range(d.published, o.since, o.until):
                seen_keys.add(k)
                found.append(d)
                if res is not None:  # discovered docs count as fetched for their source
                    res.stats.setdefault(d.source, SourceStat()).fetched += 1
    kept = _rank_keep(found, topic, o)
    say(f"== discovery (snowball {o.snowball}, recommend {o.recommend}): found {len(found)}, keeping {len(kept)}")
    return kept


def _ingest(docs, topic, o, store, res, say) -> None:
    for d in sorted(docs, key=lambda d: -(d.score or 0)):
        _check(o)
        if o.quota and res.added >= o.quota:
            say(f"   quota of {o.quota} new docs for '{topic}' reached")
            return
        st = res.stats.setdefault(d.source, SourceStat())
        if o.dry_run:
            say(f"   would add [{d.score:>4}] {d.tier:11} {d.title[:80]}")
            continue
        try:
            with storage.store_lock():
                ok = store.add(d, topic)
        except Exception as e:  # one malformed record must never abort the whole topic
            log.warning("skipped a document from %s that could not be stored: %s", d.source, e)
            say(f"   ! skipped one malformed result from {d.source}")
            continue
        if ok:
            st.added += 1
            res.added_docs.append({"url": d.url, "title": d.title, "source": d.source, "pdf_url": d.pdf_url,
                                   "published": d.published, "kind": d.kind})
            say(f"   + [{d.score:>4}] {d.tier:11} {d.title[:80]}")


def _collect_sites(topic, o, store, res, say) -> None:
    for name in o.sites:
        from .browser import crawl

        _check(o)
        site = SITES[name]
        st = res.stats.setdefault(name, SourceStat())
        say(f"\n== {name} ({site.org})")
        if site.login == "required" and not (PROFILES_DIR / name / ".logged_in").exists():
            st.error = "needs login"
            say(f"   skipped: needs a one-time login first ->  infocollector login {name}")
            continue
        try:
            docs = list(crawl(site, topic, max_pages=o.pages, headless=not o.show,
                              allow_enroll=o.allow_enroll, store=store))
        except Exception as e:
            st.error = f"{type(e).__name__}: {str(e)[:150]}"
            say(f"   ! {name} failed: {st.error}")
            continue
        st.fetched = len(docs)
        docs = [d for d in docs if in_date_range(d.published, o.since, o.until)]
        rank(docs, topic)
        keep = [d for d in docs if (d.score or 0) >= o.min_score and d.tier != "off-topic"]
        st.kept = len(keep)
        _ingest(keep, topic, o, store, res, say)


def summary_table(res: CollectResult) -> str:
    rows = [f"{'source':18} {'fetched':>8} {'kept':>6} {'added':>6}  note"]
    for n, s in res.stats.items():
        rows.append(f"{n:18} {s.fetched:>8} {s.kept:>6} {s.added:>6}  {s.error}")
    rows.append(f"{'TOTAL':18} {res.fetched:>8} {sum(s.kept for s in res.stats.values()):>6} {res.added:>6}")
    return "\n".join(rows)


__all__ = ["CollectOptions", "CollectResult", "run_collect", "summary_table", "in_date_range", "STORE_DIR"]
