from __future__ import annotations

import httpx
import pytest

from infocollector import health, net, papers


@pytest.fixture(autouse=True)
def _env(home, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(health, "_clock", lambda: now[0])
    health.reset()
    return now


def test_record_and_stats(_env):
    health.record("a", True, 0.2)
    health.record("a", False, 0.4, "boom")
    s = health.stats("a")
    assert s["calls"] == 2 and s["failures"] == 1 and s["consecutive_failures"] == 1
    assert s["avg_latency"] == pytest.approx(0.3) and s["last_error"] == "boom" and s["last_ts"] == 1000.0
    assert "a" in health.stats()
    assert health.stats("nope")["calls"] == 0


def test_cooldown_state_machine(_env):
    for _ in range(2):
        health.record("s", False, error="x")
    assert health.is_healthy("s")                       # below threshold
    health.record("s", False, error="x")
    assert not health.is_healthy("s")                   # 3 consecutive, fresh
    _env[0] += 299
    assert not health.is_healthy("s")
    _env[0] += 2
    assert health.is_healthy("s")                       # cool-down elapsed
    assert not health.is_healthy("s", cooldown_s=1000)
    assert health.is_healthy("s", threshold=4)
    health.record("s", True)
    assert health.stats("s")["consecutive_failures"] == 0 and health.is_healthy("s", cooldown_s=1e9)
    assert health.is_healthy("unknown")


def test_reset(_env):
    health.record("a", False)
    health.record("b", False)
    health.reset("a")
    assert set(health.stats()) == {"b"}
    health.reset()
    assert health.stats() == {}


def test_db_location(home):
    health.record("a", True)
    assert (home / "cache" / "health.sqlite").is_file()


def test_ping_sources(mock_http, monkeypatch):
    def good(q, n):
        yield papers.Document(url="u", title="t", source="good")

    def bad(q, n):
        raise RuntimeError("down")
        yield

    monkeypatch.setitem(papers.SOURCES, "good", good)
    monkeypatch.setitem(papers.SOURCES, "bad", bad)
    res = health.ping_sources(["good", "bad", "missing"])
    assert res["good"][0] is True and res["good"][2] == ""
    assert res["bad"][0] is False and "down" in res["bad"][2]
    assert res["missing"][0] is False
    assert health.stats("good")["calls"] == 1 and health.stats("bad")["failures"] == 1


def test_ping_applies_timeout_and_restores_get(mock_http):
    seen = []
    mock_http(lambda r: (seen.append(r.extensions["timeout"]["read"]), httpx.Response(200, json={}))[1])
    real = net.get
    res = health.ping_sources(["hal"], timeout=4.0)
    assert res["hal"][0] is True and seen == [4.0]
    assert net.get is real
