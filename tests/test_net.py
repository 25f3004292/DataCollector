from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from infocollector import net


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("INFOCOLLECTOR_NO_CACHE", raising=False)
    net.reset_breakers()
    net._crawl_delay.clear()
    net._robots.clear()
    yield
    net.reset_breakers()
    net._crawl_delay.clear()
    net._robots.clear()


def test_cache_second_call_skips_transport(home, mock_http):
    calls = []

    def h(req):
        calls.append(req)
        return httpx.Response(200, json={"a": 1}, headers={"etag": '"x"'})

    mock_http(h)
    assert net.get("https://api.example.com/x", params={"q": "1"}).json() == {"a": 1}
    assert net.get("https://api.example.com/x", params={"q": "1"}).json() == {"a": 1}
    assert len(calls) == 1
    net.get("https://api.example.com/x", params={"q": "2"})
    assert len(calls) == 2
    net.get("https://api.example.com/x", params={"q": "1"}, cache=False)
    assert len(calls) == 3


def test_cache_disabled_by_env_and_clear(home, mock_http, monkeypatch):
    calls = []
    mock_http(lambda r: (calls.append(1), httpx.Response(200, text="hi"))[1])
    monkeypatch.setenv("INFOCOLLECTOR_NO_CACHE", "1")
    net.get("https://api.example.com/y")
    net.get("https://api.example.com/y")
    assert len(calls) == 2
    monkeypatch.delenv("INFOCOLLECTOR_NO_CACHE")
    net.get("https://api.example.com/y")
    net.get("https://api.example.com/y")
    assert len(calls) == 3
    assert net.clear_cache() == 2
    net.get("https://api.example.com/y")
    assert len(calls) == 4


def test_stale_cache_revalidates_with_304(home, mock_http, monkeypatch):
    seen = []

    def h(req):
        seen.append(dict(req.headers))
        if req.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, text="body", headers={"etag": '"v1"', "last-modified": "Wed, 01 Jan 2025 00:00:00 GMT"})

    mock_http(h)
    assert net.get("https://api.example.com/z").text == "body"
    monkeypatch.setattr(net, "_cfg", lambda k, d: 0 if k == "http_cache_ttl_hours" else d)
    r = net.get("https://api.example.com/z")
    assert r.text == "body" and r.status_code == 200
    assert len(seen) == 2
    assert seen[1]["if-none-match"] == '"v1"'
    assert seen[1]["if-modified-since"].startswith("Wed, 01 Jan 2025")


def test_large_responses_not_cached(home, mock_http, monkeypatch):
    calls = []
    monkeypatch.setattr(net, "MAX_CACHE_BYTES", 10)
    mock_http(lambda r: (calls.append(1), httpx.Response(200, content=b"x" * 50))[1])
    net.get("https://api.example.com/big")
    net.get("https://api.example.com/big")
    assert len(calls) == 2


def test_max_bytes(home, mock_http):
    mock_http(lambda r: httpx.Response(200, content=b"x" * 50))
    with pytest.raises(net.ResponseTooLarge):
        net.get("https://api.example.com/big", max_bytes=10)


def test_fetch_text_html_pdf_and_failure(home, mock_http):
    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.path == "/page":
            return httpx.Response(200, text="<html><title>T</title><body><main>hello world</main></body></html>",
                                  headers={"content-type": "text/html"})
        return httpx.Response(500)

    mock_http(h)
    assert "hello world" in net.fetch_text("https://site.example/page")
    assert net.fetch_text("https://site.example/missing") == ""


def test_parse_retry_after():
    assert net.parse_retry_after("7") == 7
    assert net.parse_retry_after(None) is None
    assert net.parse_retry_after("garbage") is None
    assert net.parse_retry_after("100000") == net.MAX_RETRY_AFTER
    future = datetime.now(UTC) + timedelta(seconds=30)
    v = net.parse_retry_after(format_datetime(future, usegmt=True))
    assert 25 <= v <= 31
    past = datetime.now(UTC) - timedelta(seconds=30)
    assert net.parse_retry_after(format_datetime(past, usegmt=True)) == 0


def test_retry_honours_retry_after(home, mock_http, monkeypatch):
    n = {"c": 0}

    def h(req):
        n["c"] += 1
        if n["c"] < 3:
            return httpx.Response(429, headers={"retry-after": "4"})
        return httpx.Response(200, text="ok")

    mock_http(h)
    # no per-host politeness pause here: with a mocked sleep and a coarse clock (Windows, Python < 3.13) it can
    # also come out as exactly 4 s and be mistaken for a Retry-After wait
    monkeypatch.setitem(net._delay_override, "api.example.com", 0.0)
    sleeps = []
    monkeypatch.setattr(net.time, "sleep", sleeps.append)
    assert net.get("https://api.example.com/r").text == "ok"
    assert n["c"] == 3
    assert [s for s in sleeps if s == 4] == [4, 4]


def test_retry_exhausted_raises_and_transport_error(home, mock_http):
    mock_http(lambda r: httpx.Response(503))
    with pytest.raises(httpx.HTTPStatusError):
        net.get("https://a.example/x", retries=2)

    def boom(req):
        raise httpx.ConnectError("down")

    mock_http(boom)
    with pytest.raises(httpx.ConnectError):
        net.get("https://b.example/x", retries=1)


def test_circuit_breaker_opens_and_resets(home, mock_http, monkeypatch):
    calls = []
    state = {"ok": False}

    def h(req):
        calls.append(1)
        return httpx.Response(200, text="ok") if state["ok"] else httpx.Response(500)

    mock_http(h)
    for _ in range(5):
        with pytest.raises(httpx.HTTPStatusError):
            net.get("https://flaky.example/x", retries=0)
    before = len(calls)
    with pytest.raises(net.HostUnavailable):
        net.get("https://flaky.example/x", retries=0)
    assert len(calls) == before
    assert isinstance(net.HostUnavailable("x"), RuntimeError)
    # other hosts unaffected
    state["ok"] = True
    assert net.get("https://fine.example/x").text == "ok"
    # after the cooldown it is tried again and success resets the counter
    real = time.monotonic
    monkeypatch.setattr(net.time, "monotonic", lambda: real() + 61)
    assert net.get("https://flaky.example/x", cache=False).text == "ok"
    assert "flaky.example" not in net._fail_count


def test_wait_turn_reserves_slots_across_threads(monkeypatch):
    now = [100.0]
    sleeps = []
    monkeypatch.setattr(net.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(net.time, "sleep", sleeps.append)
    net._last_hit.clear()
    monkeypatch.setitem(net.HOST_DELAY, "t.example", 2.0)
    ts = [threading.Thread(target=net.wait_turn, args=("https://t.example/a",)) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    # first caller goes immediately; the other 5 get distinct 2s-spaced slots
    assert sorted(sleeps) == [2.0, 4.0, 6.0, 8.0, 10.0]


def test_robots_crawl_delay_and_allows(home, mock_http):
    robots = "User-agent: *\nCrawl-delay: 100\nDisallow: /private\n"
    mock_http(lambda r: httpx.Response(200, text=robots) if r.url.path == "/robots.txt" else httpx.Response(200))
    assert net.robots_allows("https://cd.example/ok")
    assert not net.robots_allows("https://cd.example/private/x")
    assert net._crawl_delay["cd.example"] == net.MAX_CRAWL_DELAY
    with pytest.raises(PermissionError):
        net.get("https://cd.example/private/x", check_robots=True)


# ---------------------------------------------------------------- round 2: timeout, metrics, SSRF, rate, client

def test_timeout_passthrough_and_default(home, mock_http, monkeypatch):
    seen = []
    mock_http(lambda r: (seen.append(r.extensions["timeout"]), httpx.Response(200, text="ok"))[1])
    net.get("https://example.org/a", cache=False, timeout=7)
    net.get("https://example.org/b", cache=False)
    assert seen[0]["read"] == 7
    assert seen[1]["read"] == 30
    monkeypatch.setattr(net, "_cfg", lambda k, d: 12 if k == "source_timeout" else d)
    net.get("https://example.org/c", cache=False)
    assert seen[2]["read"] == 12


def test_metrics_counts(home, mock_http, monkeypatch):
    net.reset_metrics()
    n = {"c": 0}

    def h(req):
        n["c"] += 1
        return httpx.Response(503) if n["c"] == 1 else httpx.Response(200, content=b"abcd")

    mock_http(h)
    net.get("https://example.org/m")          # 1 retry then success
    net.get("https://example.org/m")          # cache hit
    m = net.metrics()
    assert m["requests"] == 2 and m["retries"] == 1 and m["cache_hits"] == 1 and m["cache_misses"] == 1
    assert m["bytes"] >= 4 and m["failures"] == 0 and m["per_host"] == {"example.org": 2}
    mock_http(lambda r: httpx.Response(404))
    with pytest.raises(httpx.HTTPStatusError):
        net.get("https://example.org/missing")
    assert net.metrics()["failures"] == 1
    net.reset_metrics()
    assert net.metrics()["requests"] == 0 and net.metrics()["per_host"] == {}


def test_metrics_revalidated(home, mock_http, monkeypatch):
    net.reset_metrics()
    mock_http(lambda r: httpx.Response(304) if r.headers.get("if-none-match") else
              httpx.Response(200, text="b", headers={"etag": '"e"'}))
    net.get("https://example.org/r")
    monkeypatch.setattr(net, "_cfg", lambda k, d: 0 if k == "http_cache_ttl_hours" else d)
    assert net.get("https://example.org/r").text == "b"
    assert net.metrics()["revalidated"] == 1


@pytest.mark.parametrize("url", [
    "ftp://example.org/x", "file:///etc/passwd", "javascript:alert(1)", "http://localhost/x",
    "http://app.localhost/x", "http://printer.local/", "http://127.0.0.1/", "http://10.0.0.5/",
    "http://192.168.1.1:8080/", "http://169.254.169.254/latest", "http://[::1]/", "http://0.0.0.0/",
    "http://[::ffff:127.0.0.1]/", "http:///nohost"])
def test_is_safe_url_rejects(url, monkeypatch):
    monkeypatch.delenv("INFOCOLLECTOR_ALLOW_PRIVATE", raising=False)
    assert not net.is_safe_url(url)


def test_is_safe_url_accepts_and_override(monkeypatch):
    monkeypatch.delenv("INFOCOLLECTOR_ALLOW_PRIVATE", raising=False)
    for u in ("https://example.org/x", "http://api.example.com:8000/a", "https://8.8.8.8/"):
        assert net.is_safe_url(u)
    monkeypatch.setenv("INFOCOLLECTOR_ALLOW_PRIVATE", "1")
    assert net.is_safe_url("http://127.0.0.1:9/")
    assert not net.is_safe_url("ftp://127.0.0.1/")


def test_get_blocks_unsafe_without_network(home, mock_http, monkeypatch):
    monkeypatch.delenv("INFOCOLLECTOR_ALLOW_PRIVATE", raising=False)
    mock_http(lambda r: pytest.fail("must not reach transport"))
    with pytest.raises(net.UnsafeURL):
        net.get("http://127.0.0.1/admin")
    assert issubclass(net.UnsafeURL, ValueError)


def test_get_blocks_redirect_to_private(home, mock_http, monkeypatch):
    monkeypatch.delenv("INFOCOLLECTOR_ALLOW_PRIVATE", raising=False)

    def h(req):
        if req.url.host == "example.org":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/meta"})
        return httpx.Response(200, text="secret")

    mock_http(h)
    with pytest.raises(net.UnsafeURL):
        net.get("https://example.org/r", cache=False)


def test_rate_table_and_set_host_delay(home, monkeypatch):
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text('[rate]\n"slow.example" = 9.5\n"bad.example" = "x"\n', "utf-8")
    monkeypatch.setattr(net, "_rate_table", None)
    monkeypatch.setattr(net, "_delay_override", {})
    assert net._host_delay("slow.example") == 9.5
    assert net._host_delay("bad.example") == net.DEFAULT_DELAY
    assert net._host_delay("export.arxiv.org") == net.HOST_DELAY["export.arxiv.org"]
    net.set_host_delay("slow.example", 0.5)
    assert net._host_delay("slow.example") == 0.5


def test_rate_table_used_by_wait_turn(monkeypatch):
    now = [100.0]
    sleeps = []
    monkeypatch.setattr(net.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(net.time, "sleep", sleeps.append)
    monkeypatch.setattr(net, "_rate_table", {"r.example": 4.0})
    monkeypatch.setattr(net, "_delay_override", {})
    net._last_hit.clear()
    net.wait_turn("https://r.example/a")
    net.wait_turn("https://r.example/b")
    assert sleeps == [4.0]


def test_build_client_proxy_and_ca(monkeypatch):
    got = {}
    monkeypatch.setattr(net.httpx, "Client", lambda **kw: got.update(kw))
    monkeypatch.setattr(net, "_cfg", lambda k, d: {"proxy": "http://proxy:3128", "ca_bundle": "/x/ca.pem"}.get(k, d))
    net.build_client()
    assert got["proxy"] == "http://proxy:3128" and got["verify"] == "/x/ca.pem"
    got.clear()
    monkeypatch.setattr(net, "_cfg", lambda k, d: d)
    net.build_client()
    assert "proxy" not in got and "verify" not in got
