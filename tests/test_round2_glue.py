"""Round-2 glue: bootstrap (.env, --home), logging redaction, notify, importers, collector discovery/quota/
health/adaptive, new store/ops/report commands, and an offline collect -> corpus -> HF export run."""

from __future__ import annotations

import importlib
import json
import logging
import zipfile

import pytest

from infocollector.models import Document

# ------------------------------------------------------------------ bootstrap


def test_parse_env_handles_quotes_comments_export():
    from infocollector.bootstrap import parse_env

    env = parse_env('# c\nA=1\nexport B="two words"\nC=x # trailing\nD=\'q#v\'\nbad line\n\nE=')
    assert env == {"A": "1", "B": "two words", "C": "x", "D": "q#v", "E": ""}


def test_load_dotenv_never_overrides(tmp_path, monkeypatch):
    from infocollector.bootstrap import load_dotenv

    f = tmp_path / ".env"
    f.write_text("IC_TEST_NEW=yes\nIC_TEST_OLD=file\n", encoding="utf-8")
    monkeypatch.setenv("IC_TEST_OLD", "env")
    monkeypatch.delenv("IC_TEST_NEW", raising=False)
    assert load_dotenv(f, tmp_path / "missing.env") == ["IC_TEST_NEW"]
    import os

    assert os.environ["IC_TEST_NEW"] == "yes" and os.environ["IC_TEST_OLD"] == "env"
    monkeypatch.delenv("IC_TEST_NEW")


def test_home_from_argv():
    from infocollector.bootstrap import home_from_argv

    assert home_from_argv(["-v", "--home", "D:/x", "stats"]) == "D:/x"
    assert home_from_argv(["--home=/tmp/y", "stats"]) == "/tmp/y"
    assert home_from_argv(["stats"]) is None


# ------------------------------------------------------------------ logging


def test_redact_patterns():
    from infocollector.log import redact

    s = redact("key sk-ant-api03-ABCDEFGHIJKL and Bearer abcdefghijklmnop x-api-key: zzz123456 "
               "https://h/p?api_key=SECRET&q=1 Cookie=sess=abc")
    assert "ABCDEFGHIJKL" not in s and "abcdefghijklmnop" not in s and "SECRET" not in s and "zzz123456" not in s
    assert "q=1" in s


def test_child_logger_records_are_redacted_in_file(tmp_path):
    from infocollector import log

    logf = tmp_path / "l.jsonl"
    log.setup(0, log_file=logf)
    logging.getLogger("infocollector.net").warning("calling with sk-ant-api03-SUPERSECRETVALUE")
    for h in logging.getLogger("infocollector").handlers:
        h.flush()
    line = json.loads(logf.read_text(encoding="utf-8").splitlines()[-1])
    assert "SUPERSECRET" not in line["msg"] and line["logger"] == "infocollector.net"
    log.setup(-1)


# ------------------------------------------------------------------ notify


def test_notify_file_target(tmp_path):
    from infocollector import notify

    p = tmp_path / "n" / "events.jsonl"
    assert notify.send("collect_finished", {"added": 3}, target=str(p))
    ev = json.loads(p.read_text(encoding="utf-8"))
    assert ev["event"] == "collect_finished" and ev["added"] == 3
    assert notify.send("x", {}, target="") is False


# ------------------------------------------------------------------ importers


def test_classify_seed_lines():
    from infocollector.importers import classify

    assert classify("10.1038/nature14539") == ("doi", "10.1038/nature14539")
    assert classify("https://doi.org/10.48550/arXiv.1706.03762.") == ("doi", "10.48550/arXiv.1706.03762")
    assert classify("arXiv:1706.03762v5") == ("arxiv", "1706.03762")
    assert classify("https://arxiv.org/abs/2401.01234") == ("arxiv", "2401.01234")
    assert classify("2401.01234") == ("arxiv", "2401.01234")
    assert classify("https://ocw.mit.edu/courses/x/") == ("url", "https://ocw.mit.edu/courses/x/")
    assert classify("# comment") is None and classify("   ") is None and classify("just words") is None


def test_parse_bibtex_nested_braces_and_arxiv():
    from infocollector.importers import parse_bibtex

    bib = """@comment{ignore me}
@article{vaswani2017,
  title = {Attention Is {All} You Need},
  author = {Vaswani, Ashish and Shazeer, Noam},
  year = 2017, journal = "NeurIPS",
  eprint = {1706.03762}, archivePrefix = {arXiv}
}
@book{sutton, title={Reinforcement Learning: An Introduction}, author={Sutton, R. and Barto, A.},
  year={2018}, doi={10.5555/rl-book}}
@misc{notitle, author={X}}"""
    docs = parse_bibtex(bib)
    assert [d.title for d in docs] == ["Attention Is All You Need", "Reinforcement Learning: An Introduction"]
    assert docs[0].url == "https://arxiv.org/abs/1706.03762" and docs[0].authors == ["Vaswani, Ashish", "Shazeer, Noam"]
    assert docs[0].published == "2017" and docs[0].categories == ["NeurIPS"]
    assert docs[1].url == "https://doi.org/10.5555/rl-book" and docs[1].kind == "book"


def test_parse_ris():
    from infocollector.importers import parse_ris

    ris = "TY  - JOUR\nTI  - Deep learning\nAU  - LeCun, Y.\nAU  - Bengio, Y.\nPY  - 2015/05/27\n" \
          "DO  - 10.1038/nature14539\nAB  - Deep learning allows...\nER  - \nTY  - JOUR\nAU  - nobody\nER  - \n"
    docs = parse_ris(ris)
    assert len(docs) == 1 and docs[0].url == "https://doi.org/10.1038/nature14539"
    assert docs[0].authors == ["LeCun, Y.", "Bengio, Y."] and docs[0].published == "2015-05-27"


def test_read_any_dispatch(tmp_path):
    from infocollector.importers import read_any

    seeds = tmp_path / "list.txt"
    seeds.write_text("10.1234/abc\n10.1234/abc\n2401.01234\n", encoding="utf-8")
    assert [d.url for d in read_any(seeds)] == ["https://doi.org/10.1234/abc", "https://arxiv.org/abs/2401.01234"]
    bib = tmp_path / "x.bib"
    bib.write_text("@article{a, title={T one}}", encoding="utf-8")
    assert read_any(bib)[0].title == "T one"


# ------------------------------------------------------------------ collector


def _doc(i, title="Planning with world models agent", **kw):
    tag = kw.pop("tag", "a")
    words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet"]
    return Document(url=f"https://ex.org/{tag}/{i}", title=f"{title} {words[i % 10]} {tag} study",
                    source=kw.pop("source", "fa"), published="2023-01-01", citations=40,
                    summary=f"agent planning world model {tag} {words[i % 10]} variant {i}. " * 12, **kw)


@pytest.fixture
def col(home, monkeypatch):
    from infocollector import collector as c
    from infocollector import health

    importlib.reload(c)
    monkeypatch.setitem(c.SOURCES, "fa", lambda q, n: iter([_doc(i) for i in range(6)]))
    health.reset()
    return c


def test_quota_caps_new_docs(col):
    o = col.CollectOptions(papers=["fa"], min_score=0, quota=2, workers=1)
    res = col.run_collect("planning world models", o, say=lambda *a: None)
    assert res.added == 2


def test_snowball_and_recommend_add_discovered_docs(col, monkeypatch):
    monkeypatch.setattr(col, "references", lambda d, n: [_doc(1, tag="ref", source="openalex")])
    monkeypatch.setattr(col, "cited_by", lambda d, n: [_doc(2, tag="cite", source="openalex")])
    monkeypatch.setattr(col, "s2_recommendations", lambda d, n: [_doc(3, tag="rec", source="semanticscholar")])
    o = col.CollectOptions(papers=["fa"], min_score=0, snowball=1, recommend=1, workers=2)
    res = col.run_collect("planning world models", o, say=lambda *a: None)
    assert res.added == 9
    assert res.stats["openalex"].added == 2 and res.stats["semanticscholar"].added == 1


def test_unhealthy_source_is_skipped_until_ignored(col, monkeypatch):
    from infocollector import health

    def boom(q, n):
        raise RuntimeError("down")

    monkeypatch.setitem(col.SOURCES, "boom", boom)
    o = col.CollectOptions(papers=["boom"], min_score=0, workers=1)
    for _ in range(3):
        col.run_collect("t", o, say=lambda *a: None)
    assert not health.is_healthy("boom")
    res = col.run_collect("t", o, say=lambda *a: None)
    assert "cooling down" in res.stats["boom"].error
    o.respect_health = False
    res = col.run_collect("t", o, say=lambda *a: None)
    assert res.stats["boom"].error.startswith("RuntimeError")


def test_adaptive_stops_when_variants_dry_up(col, monkeypatch):
    calls = []

    def src(q, n):
        calls.append(q)
        return iter([_doc(i) for i in range(6)])  # every variant returns the same docs

    monkeypatch.setitem(col.SOURCES, "fa", src)
    monkeypatch.setattr(col, "expand_topic", lambda t, n: [t, t + " survey", t + " tutorial", t + " lecture"])
    o = col.CollectOptions(papers=["fa"], min_score=0, expand=3, adaptive=True, workers=1, dry_run=True)
    col.run_collect("planning world models", o, say=lambda *a: None)
    assert len(calls) == 2  # first query, one repeat variant, then stop


def test_notify_called_after_run(col, home, monkeypatch):
    from infocollector import notify

    got = []
    monkeypatch.setattr(notify, "send", lambda ev, payload, target=None: got.append((ev, payload)))
    col.run_collect("planning world models", col.CollectOptions(papers=["fa"], min_score=0, workers=1),
                    say=lambda *a: None)
    assert got and got[0][0] == "collect_finished" and got[0][1]["added"] == 6


# ------------------------------------------------------------------ CLI commands


@pytest.fixture
def cli(home):
    from infocollector import cli as c
    from infocollector import collector

    importlib.reload(collector)
    importlib.reload(c)
    return c


def _fill(n=5):
    from infocollector import storage

    st = storage.LayeredStore()
    body = "Reinforcement learning agents optimise reward with policy gradients and value functions. " * 40
    for i in range(n):
        st.add(Document(url=f"https://ex.org/p{i}", title=f"Policy gradient methods part {i}", source="arxiv",
                        summary="policy gradient reinforcement learning " * 10, text=body + str(i),
                        license="CC BY 4.0", published=f"202{i}-01-01", score=6 + i * 0.5, tier="fundamental"),
               "reinforcement learning")
    return st


def test_store_snapshot_reindex_evict_cli(cli, capsys):
    _fill()
    assert cli.main(["store", "snapshot", "create", "s1"]) == 0
    from infocollector import storage

    storage.LayeredStore().add(Document(url="https://ex.org/new", title="Another policy gradient paper",
                                        source="arxiv", summary="policy gradient " * 20), "reinforcement learning")
    assert cli.main(["store", "snapshot", "create", "s2"]) == 0
    assert cli.main(["store", "snapshot", "diff", "s1", "s2"]) == 0
    out = capsys.readouterr().out
    assert "+1 added" in out and "https://ex.org/new" in out
    assert cli.main(["store", "reindex"]) == 0
    assert "reindexed 6" in capsys.readouterr().out
    assert cli.main(["store", "evict", "0.001"]) == 0
    assert "would remove" in capsys.readouterr().out
    assert len(list(storage.LayeredStore().iter_docs())) == 6  # dry run deleted nothing


def test_import_command_offline(cli, tmp_path, capsys):
    bib = tmp_path / "r.bib"
    bib.write_text("@article{a, title={Policy gradient theorem}, abstract={policy gradient reinforcement learning}, "
                   "doi={10.1/pg}}\n@article{b, title={Actor critic methods}, doi={10.1/ac}}", encoding="utf-8")
    assert cli.main(["import", str(bib), "--offline", "--topic", "reinforcement learning"]) == 0
    assert "Added 2 new" in capsys.readouterr().out
    assert cli.main(["import", str(bib), "--offline", "--topic", "reinforcement learning"]) == 0
    assert "Added 0 new" in capsys.readouterr().out


def test_fetch_fulltext_upgrades_abstract_docs(cli, monkeypatch, capsys):
    from infocollector import papers, storage

    st = storage.LayeredStore()
    st.add(Document(url="https://arxiv.org/abs/2401.00001", title="Short abstract only", source="arxiv",
                    summary="policy gradient " * 10), "rl")
    monkeypatch.setattr(papers, "resolve_fulltext", lambda d: "Full body text about policy gradients. " * 200)
    assert cli.main(["fetch-fulltext"]) == 0
    assert "Upgraded 1/1" in capsys.readouterr().out
    assert len(storage.LayeredStore().get_doc("https://arxiv.org/abs/2401.00001")["text"]) > 5000


def test_report_html(cli, tmp_path):
    _fill()
    out = tmp_path / "r.html"
    assert cli.main(["report", "--html", str(out)]) == 0
    html = out.read_text(encoding="utf-8")
    assert html.startswith("<!doctype html>") and "Knowledge store report" in html and "arxiv" in html


def test_schedule_prints_without_installing(cli, capsys, monkeypatch):
    import subprocess

    real_run = subprocess.run

    def guard(args, *a, **k):
        # only scheduler commands are forbidden; Python itself may run others (e.g. `ver` on Windows 3.11)
        prog = (args[0] if isinstance(args, (list, tuple)) else str(args).split()[0]).lower()
        if any(x in prog for x in ("schtasks", "crontab")):
            pytest.fail("must not run without --install")
        return real_run(args, *a, **k)

    monkeypatch.setattr(subprocess, "run", guard)
    assert cli.main(["schedule", "--at", "04:30"]) == 0
    out = capsys.readouterr().out
    assert "update" in out and ("04:30" in out or "30 4" in out)


def test_cron_and_schtasks_shapes():
    from infocollector.cmds.ops import cron_line, schtasks_args

    cmd = ["python", "-m", "infocollector.cli", "update"]
    assert cron_line(cmd, "03:15", "weekly").startswith("15 3 * * 1 python")
    a = schtasks_args(cmd, "03:00", "daily")
    assert a[:4] == ["schtasks", "/Create", "/F", "/TN"] and "/SC" in a and "DAILY" in a


def test_debug_bundle_has_no_secrets_or_documents(cli, home, tmp_path, monkeypatch):
    _fill(2)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-DONOTLEAKTHISKEY")
    logs = home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "infocollector.log").write_text('{"msg": "used sk-ant-api03-DONOTLEAKTHISKEY"}\n', encoding="utf-8")
    dest = tmp_path / "dbg.zip"
    assert cli.main(["debug-bundle", str(dest)]) == 0
    with zipfile.ZipFile(dest) as z:
        blob = "".join(z.read(n).decode("utf-8") for n in z.namelist())
        assert "store_stats.json" in z.namelist()
    assert "DONOTLEAK" not in blob and "Reinforcement learning agents optimise" not in blob


def test_collect_to_corpus_to_hf_offline(cli, tmp_path, monkeypatch):
    """Recorded end-to-end (200): fake source -> collect -> build-corpus -> export-hf, no network."""
    from infocollector import collector

    def src(q, n):
        body = "Policy gradient methods estimate the gradient of expected return with respect to parameters. "
        for i in range(12):
            yield Document(url=f"https://ex.org/e2e/{i}", title=f"Policy gradients lecture {i}", source="arxiv",
                           summary="policy gradient reinforcement learning " * 8, published="2022-05-01",
                           license="CC BY 4.0", citations=30,
                           text=(body + f"Unique section {i} with its own content number {i * 7}. ") * 60)

    monkeypatch.setitem(collector.SOURCES, "fake", src)
    monkeypatch.setitem(cli.SOURCES, "fake", src)
    assert cli.main(["collect", "policy gradients reinforcement learning", "--papers", "fake", "--min-score", "0"]) == 0
    out = tmp_path / "corpus"
    assert cli.main(["build-corpus", str(out), "--min-score", "0", "--val-fraction", "0.2"]) == 0
    assert (out / "dataset_card.md").exists()
    hf = tmp_path / "hf"
    assert cli.main(["export-hf", str(out), str(hf)]) == 0
    readme = (hf / "README.md").read_text(encoding="utf-8")
    assert readme.startswith("---") and "data_files" in readme
    rows = sum(len(p.read_text(encoding="utf-8").splitlines()) for p in (hf / "data").glob("*.jsonl"))
    assert rows > 0
