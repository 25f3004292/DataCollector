"""Source health tracking (sqlite at CACHE_DIR/health.sqlite): call/failure counts, latency, cool-down.

`is_healthy` is False only while a source has >= `threshold` consecutive failures AND the latest failure is
younger than `cooldown_s`; afterwards it is tried again. `ping_sources` is a live probe (limit=1).
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import closing

_lock = threading.Lock()
_clock = time.time  # monkeypatchable in tests

_SCHEMA = """CREATE TABLE IF NOT EXISTS health(
    source TEXT PRIMARY KEY, calls INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0,
    consecutive INTEGER NOT NULL DEFAULT 0, total_latency REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '', last_ts REAL NOT NULL DEFAULT 0,
    last_fail_ts REAL NOT NULL DEFAULT 0)"""


def _path():
    from . import config

    return config.CACHE_DIR / "health.sqlite"


def _connect() -> sqlite3.Connection:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p, timeout=10)
    con.execute(_SCHEMA)
    return con


def record(source: str, ok: bool, latency: float = 0.0, error: str = "") -> None:
    now = _clock()
    try:
        with _lock, closing(_connect()) as con, con:
            con.execute("INSERT OR IGNORE INTO health(source) VALUES(?)", (source,))
            if ok:
                con.execute("UPDATE health SET calls=calls+1, consecutive=0, total_latency=total_latency+?, "
                            "last_ts=? WHERE source=?", (latency, now, source))
            else:
                con.execute("UPDATE health SET calls=calls+1, failures=failures+1, consecutive=consecutive+1, "
                            "total_latency=total_latency+?, last_error=?, last_ts=?, last_fail_ts=? "
                            "WHERE source=?", (latency, str(error)[:500], now, now, source))
    except sqlite3.Error:
        pass  # health tracking must never break a collection run


def _row(r) -> dict:
    calls = r[1]
    return {"calls": calls, "failures": r[2], "consecutive_failures": r[3],
            "avg_latency": (r[4] / calls) if calls else 0.0, "last_error": r[5], "last_ts": r[6]}


def stats(source: str | None = None) -> dict:
    """{source: {...}} for all sources, or the single dict for `source` (zeros if unknown)."""
    q = "SELECT source, calls, failures, consecutive, total_latency, last_error, last_ts, last_fail_ts FROM health"
    try:
        with _lock, closing(_connect()) as con:
            if source is not None:
                r = con.execute(q + " WHERE source=?", (source,)).fetchone()
                return _row(r) if r else _row((source, 0, 0, 0, 0.0, "", 0.0, 0.0))
            return {r[0]: _row(r) for r in con.execute(q + " ORDER BY source")}
    except sqlite3.Error:
        return {} if source is None else _row((source, 0, 0, 0, 0.0, "", 0.0, 0.0))


def is_healthy(source: str, cooldown_s: float = 300, threshold: int = 3) -> bool:
    try:
        with _lock, closing(_connect()) as con:
            r = con.execute("SELECT consecutive, last_fail_ts FROM health WHERE source=?", (source,)).fetchone()
    except sqlite3.Error:
        return True
    if not r:
        return True
    return not (r[0] >= threshold and _clock() - r[1] < cooldown_s)


def reset(source: str | None = None) -> None:
    try:
        with _lock, closing(_connect()) as con, con:
            if source is None:
                con.execute("DELETE FROM health")
            else:
                con.execute("DELETE FROM health WHERE source=?", (source,))
    except sqlite3.Error:
        pass


def ping_sources(names=None, timeout: float = 10.0) -> dict[str, tuple[bool, float, str]]:
    """Live-probe sources with limit=1. Returns {name: (ok, latency_ms, error)} and records into health."""
    from . import net, papers

    out: dict[str, tuple[bool, float, str]] = {}
    for name in (names if names is not None else list(papers.SOURCES)):
        fn = papers.SOURCES.get(name)
        if fn is None:
            out[name] = (False, 0.0, "unknown source")
            continue
        t0 = time.perf_counter()
        ok, err = True, ""
        # bound every request of the probe by `timeout`
        real_get = net.get

        def bounded(url, _real=real_get, **kw):
            kw.setdefault("timeout", timeout)
            kw["retries"] = min(kw.get("retries", 1), 1)
            return _real(url, **kw)

        net.get = bounded
        try:
            for _ in fn("test", 1):
                pass
        except Exception as e:
            ok, err = False, f"{type(e).__name__}: {e}"[:300]
        finally:
            net.get = real_get
        ms = (time.perf_counter() - t0) * 1000
        record(name, ok, ms / 1000, err)
        out[name] = (ok, ms, err)
    return out
