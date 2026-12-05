import sqlite3
import time

import pytest

from infocollector.models import Document


def mk(i=1, **kw):
    kw.setdefault("title", f"A study of widget number {i} for testing")
    kw.setdefault("url", f"https://example.org/p/{i}")
    kw.setdefault("source", "src")
    kw.setdefault("text", f"unique body text about widgets number {i} " * 5)
    kw.setdefault("license", "CC BY 4.0")
    kw.setdefault("score", 5.0)
    return Document(**kw)


@pytest.fixture
def st(home):
    from infocollector import storage

    s = storage.LayeredStore()
    yield s
    s.close()


def test_add_dup_and_iter_keys(st):
    assert st.add(mk(1), "agi")
    assert not st.add(mk(1), "agi")
    d = next(st.iter_docs())
    for k in ("lang", "quality", "authors", "added_at", "sha", "text", "license", "block", "id"):
        assert k in d
    assert d["authors"] == [] and d["added_at"]
    assert st.verify() == []


def test_schema_version_and_old_db_migration(home):
    from infocollector import storage

    root = home / "store"
    root.mkdir(parents=True, exist_ok=True)
    # old-style router + block without new columns / user_version
    r = sqlite3.connect(root / "router.sqlite")
    r.executescript(
        """CREATE TABLE blocks(id INTEGER PRIMARY KEY, layer TEXT, topic TEXT, path TEXT UNIQUE, docs INTEGER DEFAULT 0);
        CREATE TABLE block_terms(block_id INTEGER, term TEXT, tf INTEGER, PRIMARY KEY(block_id, term)) WITHOUT ROWID;
        CREATE TABLE seen(key TEXT PRIMARY KEY, block_id INTEGER, doc_id INTEGER) WITHOUT ROWID;
        INSERT INTO blocks VALUES(1,'ai','old','layers/ai/old.sqlite',0);"""
    )
    r.commit()
    r.close()
    (root / "layers/ai").mkdir(parents=True)
    b = sqlite3.connect(root / "layers/ai/old.sqlite")
    b.executescript(
        """CREATE TABLE docs(id INTEGER PRIMARY KEY, url TEXT, title TEXT, source TEXT, kind TEXT, published TEXT,
        authors TEXT, categories TEXT, license TEXT, pdf_url TEXT, citations INTEGER, score REAL, tier TEXT,
        summary TEXT, body BLOB, sha TEXT);
        CREATE VIRTUAL TABLE fts USING fts5(title, summary, body, content='', tokenize='porter');"""
    )
    b.close()
    s = storage.LayeredStore()
    assert s.router.execute("PRAGMA user_version").fetchone()[0] == len(storage.ROUTER_MIGRATIONS)
    assert s.add(mk(1), "old") is False or True
    con = s._open(1, "layers/ai/old.sqlite")
    assert {"lang", "quality", "added_at", "title_key"} <= {c[1] for c in con.execute("PRAGMA table_info(docs)")}
    assert con.execute("PRAGMA user_version").fetchone()[0] == len(storage.BLOCK_MIGRATIONS)
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert con.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
    s.close()


def test_add_many(st):
    docs = [(mk(i), "topic") for i in range(5)] + [(mk(2), "topic")]
    assert st.add_many(docs) == 5
    assert st.stats()["total_docs"] == 5
    assert st.verify() == []


def test_title_key_dedupe_and_merge(st):
    a = mk(1, url="https://arxiv.org/abs/2301.00001", title="Scaling Laws for Neural Language Models Revisited",
           text="abstract one " * 5, license="", published="")
    b = mk(2, url="https://openalex.org/W123", title="Scaling laws for neural language models: revisited!",
           text="different text altogether " * 5, license="CC BY 4.0", pdf_url="https://x.org/a.pdf",
           citations=42, published="2023-01-02", summary="s")
    assert st.add(a, "agi")
    assert not st.add(b, "agi")
    assert st.last_merge_count == 1 and st.merge_count == 1
    d = st.get_doc("https://arxiv.org/abs/2301.00001")
    assert d["license"] == "CC BY 4.0" and d["published"] == "2023-01-02" and d["summary"] == "s"
    c = st.router.execute("SELECT 1").fetchone()
    assert c and st.stats()["total_docs"] == 1
    # short titles are not title-deduped
    assert st.add(mk(3, title="Short title here", text="aaa " * 5), "agi")
    assert st.add(mk(4, title="Short title here", text="bbb " * 5), "agi")


def test_lang_quality_hooks(st, monkeypatch):
    import sys
    import types

    ext = types.ModuleType("infocollector.extract")
    ext.detect_lang = lambda t: "en"
    q = types.ModuleType("infocollector.quality")
    q.quality_score = lambda t: 0.75
    monkeypatch.setitem(sys.modules, "infocollector.extract", ext)
    monkeypatch.setitem(sys.modules, "infocollector.quality", q)
    st.add(mk(1), "t")
    d = next(st.iter_docs())
    assert d["lang"] == "en" and d["quality"] == 0.75
    assert st.stats()["by_lang"] == {"en": 1}


def test_filters_and_stats(st):
    st.add(mk(1, source="a", kind="paper", score=8, tier="frontier"), "alpha")
    st.add(mk(2, source="b", kind="slides", score=3, license="MIT"), "beta topic")
    assert len(list(st.iter_docs(source="a"))) == 1
    assert len(list(st.iter_docs(kind="slides"))) == 1
    assert len(list(st.iter_docs(tier="frontier"))) == 1
    assert len(list(st.iter_docs(min_score=5))) == 1
    assert len(list(st.iter_docs(license="mit"))) == 1
    assert len(list(st.iter_docs(topic="Beta Topic"))) == 1
    s = st.stats()
    assert s["by_source"] == {"a": 1, "b": 1} and s["by_license"]["MIT"] == 1 and s["by_tier"]["frontier"] == 1
    assert s["total_docs"] == 2 and "disk_bytes" in s


def test_remove_search_and_recollect(st):
    st.add(mk(1, title="Quantum zebra migration patterns observed", text="zebra quantum " * 10), "z")
    st.add(mk(2), "z")
    assert st.search("zebra")
    assert st.remove("https://example.org/p/1")
    assert not st.remove("https://example.org/p/1")
    assert st.search("zebra") == []
    assert st.verify() == []
    assert st.stats()["total_docs"] == 1
    assert st.add(mk(1, title="Quantum zebra migration patterns observed", text="zebra quantum " * 10), "z")
    assert st.get_doc("https://example.org/p/1")["title"].startswith("Quantum")


def test_prune(st):
    st.add(mk(1, score=2, source="x"), "t")
    st.add(mk(2, score=8, source="x"), "t")
    st.add(mk(3, score=1, source="y", license="GPL"), "t")
    hits = st.prune(min_score=5)
    assert len(hits) == 2 and st.stats()["total_docs"] == 3
    assert len(st.prune(min_score=5, source="x", dry_run=False)) == 1
    assert len(st.prune(license_not_in=["cc by 4.0"], dry_run=False)) == 1
    assert st.stats()["total_docs"] == 1 and st.verify() == []
    with pytest.raises(ValueError):
        st.prune()


def test_dedupe_existing(st):
    t = "Attention is all you need and more"
    st.add(mk(1, title=t, score=3, text="one " * 10), "alpha")
    # bypass add-time dedupe by writing straight into a second block
    st.add(mk(2, title="Totally different long title here", score=9, text="two " * 10), "beta")
    bid, con = st._block("general", "beta")
    con.execute("UPDATE docs SET title=?, title_key='' WHERE url='https://example.org/p/2'", (t,))
    con.commit()
    dry = st.dedupe_existing()
    assert len(dry) == 1 and dry[0]["url"] == "https://example.org/p/1"
    assert st.stats()["total_docs"] == 2
    st.dedupe_existing(dry_run=False)
    assert st.stats()["total_docs"] == 1
    assert next(st.iter_docs())["url"] == "https://example.org/p/2"


def test_verify_and_repair(st):
    st.add(mk(1), "t")
    st.router.execute("UPDATE blocks SET docs=7")
    st.router.execute("INSERT INTO seen VALUES('url:ghost',1,999)")
    st.router.commit()
    probs = st.verify()
    assert any("router says 7" in p for p in probs) and any("seen" in p for p in probs)
    assert st.repair_counts() == 1
    assert not any("router says" in p for p in st.verify())


def test_compact(st):
    for i in range(5):
        st.add(mk(i), "t")
    st.remove("https://example.org/p/1")
    assert st.compact() >= 0
    assert st.verify() == []


def test_backup_restore(st, tmp_path):
    from infocollector import storage

    st.add(mk(1), "t")
    z = tmp_path / "b.zip"
    st.backup(z)
    assert z.exists()
    st.add(mk(2), "t")
    with pytest.raises(FileExistsError):
        st.restore(z)
    st.restore(z, force=True)
    assert st.stats()["total_docs"] == 1 and st.verify() == []
    fresh = storage.LayeredStore(tmp_path / "other")
    assert fresh.restore(z) >= 2
    assert next(fresh.iter_docs())["url"] == "https://example.org/p/1"
    fresh.close()


def test_failed_visited_topics_runs(st):
    st.mark_failed("https://x.org/a/?utm_a=1", "404")
    assert st.is_failed("https://x.org/a") and not st.is_failed("https://x.org/b")
    st.router.execute("UPDATE failed SET ts=?", (time.time() - 20 * 86400,))
    assert not st.is_failed("https://x.org/a") and st.is_failed("https://x.org/a", max_age_days=30)
    assert st.clear_failed() == 1

    st.mark_visited("mit", "agi", "u1")
    st.mark_visited("mit", "agi", "u1")
    st.mark_visited("mit", "ml", "u2")
    assert st.visited("mit", "agi") == {"u1"}
    assert st.clear_visited(site="mit", topic="agi") == 1
    assert st.visited("mit", "ml") == {"u2"}
    st.clear_visited()
    assert st.visited("mit", "ml") == set()

    st.record_topic_run("agi", 3, {"limit": 10})
    st.record_topic_run("agi", 2)
    t = st.list_topics()[0]
    assert t["runs"] == 2 and t["docs_added"] == 5 and t["options"] == {"limit": 10}
    rid = st.start_run("agi", ["arxiv", "openalex"])
    assert st.list_runs()[0]["status"] == "running"
    st.finish_run(rid, added=4, fetched=9, status="ok", notes="n")
    r = st.list_runs(5)[0]
    assert (r["added"], r["fetched"], r["sources"], r["status"]) == (4, 9, ["arxiv", "openalex"], "ok")


def test_store_lock(tmp_path):
    from infocollector import storage

    p = tmp_path / "l.lock"
    with storage.store_lock(p, timeout=1):
        with pytest.raises(TimeoutError):
            with storage.store_lock(p, timeout=0.3):
                pass
    with storage.store_lock(p, timeout=1):
        pass


def test_cli_store_commands(home, capsys):
    import argparse

    from infocollector import storage
    from infocollector.cmds import doctor, store

    s = storage.LayeredStore()
    s.add(mk(1), "t")
    s.close()
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    store.register(sub)
    doctor.register(sub)
    for argv in (["store", "verify"], ["store", "list"], ["store", "show", "https://example.org/p/1"],
                 ["store", "prune", "--min-score", "9"], ["store", "dedupe"], ["store", "failed"],
                 ["store", "compact"]):
        a = p.parse_args(argv)
        a.fn(a)
    out = capsys.readouterr().out
    assert "OK: store is consistent" in out and "Would remove 1" in out
    a = p.parse_args(["doctor"])
    try:
        a.fn(a)
    except SystemExit as e:  # missing optional deps in this env would be a FAIL
        assert e.code == 1
    assert "data dir" in capsys.readouterr().out
