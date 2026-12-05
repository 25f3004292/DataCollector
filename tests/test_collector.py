import csv
import json

import pytest

from infocollector.models import Document


def text(seed, n=300):
    import random

    rng = random.Random(seed)
    stop = "the of and to in a is that for it as with was on are by this".split()
    words = "agent planning reward model world latent policy search value entropy".split()
    w = [rng.choice(stop) if rng.random() < 0.45 else rng.choice(words) for _ in range(n)]
    return " ".join(" ".join(w[i:i + 12]).capitalize() + "." for i in range(0, n, 12))


def fake_source(name, years):
    def fn(query, limit):
        for i, y in enumerate(years):
            yield Document(url=f"https://{name}.example/{i}", title=f"Planning with world models {name} {i} agent",
                           source=name, summary="agent planning world model " * 20, published=f"{y}-03-01",
                           license="CC BY 4.0", citations=50, text=text(hash((name, i)) % 1000))
    return fn


@pytest.fixture
def collector(home, monkeypatch):
    import importlib

    from infocollector import collector as c

    importlib.reload(c)
    monkeypatch.setitem(c.SOURCES, "fakea", fake_source("fakea", [2020, 2022, 2024]))
    monkeypatch.setitem(c.SOURCES, "fakeb", fake_source("fakeb", [2023]))

    def boom(q, n):
        raise RuntimeError("api down")
        yield

    monkeypatch.setitem(c.SOURCES, "boom", boom)
    return c


def test_in_date_range(collector):
    f = collector.in_date_range
    assert f("2023-05-01", "2023-01-01", "2023-12-31")
    assert not f("2022-12-31", "2023-01-01", "")
    assert not f("2024-01-01", "", "2023-12-31")
    assert f("2023", "2023-06-01", "")       # year only: can't exclude
    assert f("", "2023", "2024")             # unknown date kept


def test_collect_stores_and_records_runs(collector):
    from infocollector import storage

    o = collector.CollectOptions(papers=["fakea", "fakeb", "boom"], min_score=0, workers=3)
    res = collector.run_collect("planning world models", o, say=lambda *a: None)
    assert res.added == 4 and res.stats["boom"].error.startswith("RuntimeError")
    assert res.stats["fakea"].fetched == 3
    st = storage.LayeredStore()
    assert st.stats()["total_docs"] == 4
    assert st.list_runs()[0]["added"] == 4
    assert st.list_topics()[0]["topic"] == "planning world models"
    assert "TOTAL" in collector.summary_table(res)


def test_dry_run_and_date_filter(collector):
    from infocollector import storage

    o = collector.CollectOptions(papers=["fakea"], min_score=0, dry_run=True, since="2022-01-01")
    res = collector.run_collect("planning world models", o, say=lambda *a: None)
    assert res.added == 0
    st = storage.LayeredStore()
    assert st.stats()["total_docs"] == 0 and st.list_runs() == []
    o.dry_run = False
    res = collector.run_collect("planning world models", o, say=lambda *a: None)
    assert res.added == 2  # 2020 paper filtered out


def test_options_roundtrip(collector):
    o = collector.CollectOptions(papers=["a"], limit=7, since="2020")
    assert collector.CollectOptions.from_json(o.to_json()) == o


def test_cli_commands(collector, capsys, monkeypatch):
    from infocollector import cli

    c = collector
    monkeypatch.setitem(c.SOURCES, "fakea", fake_source("fakea", [2024, 2023]))
    import infocollector.cli as climod

    monkeypatch.setitem(climod.SOURCES, "fakea", fake_source("fakea", [2024, 2023]))
    assert cli.main(["collect", "planning world models", "--papers", "fakea", "--min-score", "0"]) == 0
    assert "Done." in capsys.readouterr().out

    assert cli.main(["stats", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["total_docs"] == 2

    assert cli.main(["search", "planning", "--json", "--source", "fakea"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2
    assert cli.main(["search", "planning", "--json", "--source", "nobody"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert cli.main(["search", "planning", "--json", "--license", "cc-by"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2

    assert cli.main(["runs"]) == 0 and "planning world models" in capsys.readouterr().out
    assert cli.main(["update", "--dry-run"]) == 0
    assert cli.main(["report", "--json"]) == 0
    assert json.loads(capsys.readouterr().out.split("Dry run complete.")[-1])["stats"]["total_docs"] == 2

    assert cli.main(["licenses"]) == 0 and "cc" in capsys.readouterr().out.lower()
    assert cli.main(["config", "show"]) == 0


def test_export_formats(collector, tmp_path, capsys):
    from infocollector import cli, storage

    st = storage.LayeredStore()
    for i in range(3):
        st.add(Document(url=f"https://x.example/{i}", title=f"Doc number {i} about agents", source="s",
                        text=text(i), score=8.0, license="cc-by"), "agents")
    assert cli.main(["export", str(tmp_path / "a.jsonl")]) == 0
    assert len((tmp_path / "a.jsonl").read_text(encoding="utf-8").splitlines()) == 3
    assert cli.main(["export", str(tmp_path / "a.csv"), "--format", "csv"]) == 0
    with (tmp_path / "a.csv").open(encoding="utf-8", newline="") as f:
        assert len(list(csv.DictReader(f))) == 3
    assert cli.main(["export", str(tmp_path / "md"), "--format", "markdown"]) == 0
    files = sorted((tmp_path / "md").glob("*.md"))
    assert len(files) == 3 and files[0].read_text(encoding="utf-8").startswith("---\ntitle:")


def test_cli_errors_return_codes(home, capsys):
    from infocollector import cli

    with pytest.raises(SystemExit):
        cli.main(["store", "show", "https://nope.example/x"])
    with pytest.raises(SystemExit):
        cli.main(["collect"])  # no topic


def test_report_suggests_queries(collector):
    from infocollector import storage
    from infocollector.cmds import report

    st = storage.LayeredStore()
    st.add(Document(url="https://x.example/1", title="Reinforcement learning basics and policy gradients",
                    source="s", summary="policy gradient reward agent environment " * 5, text=text(1),
                    score=8.0), "reinforcement learning")
    r = report.analyze(st)
    assert r["thin_blocks"] and r["suggested_queries"]
    assert any("lecture notes" in q for q in r["suggested_queries"])
