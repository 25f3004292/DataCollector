"""Polite HTTP: per-host rate limiting (thread-safe, honours robots Crawl-delay), robots.txt, retries with
backoff + Retry-After, a per-host circuit breaker, an on-disk GET cache, and text extraction helpers."""

from __future__ import annotations

import email.utils
import hashlib
import io
import ipaddress
import json
import os
import random
import threading
import time
import tomllib
import urllib.robotparser
from pathlib import Path
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from .config import DEFAULT_DELAY, USER_AGENT

# `_last_hit[host]` holds the monotonic time of the most recently *reserved* request slot.
_last_hit: dict[str, float] = {}
_crawl_delay: dict[str, float] = {}
_robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}


def _cfg(key: str, default):
    try:
        from . import config

        return config.get(key, default)
    except Exception:
        return default


class UnsafeURL(ValueError):
    """Raised for non-http(s) URLs or hosts that resolve to private / local addresses (SSRF guard)."""


def is_safe_url(url: str) -> bool:
    """True for http(s) URLs whose host is not localhost / *.local / a private, loopback, link-local or
    reserved IP literal. INFOCOLLECTOR_ALLOW_PRIVATE=1 disables the host check (scheme is still checked)."""
    try:
        p = urlparse(url)
        if p.scheme not in ("http", "https"):
            return False
        host = (p.hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if not host:
        return False
    if os.environ.get("INFOCOLLECTOR_ALLOW_PRIVATE") == "1":
        return True
    if host == "localhost" or host.endswith((".localhost", ".local")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified)


def _guard_request(request: httpx.Request) -> None:
    if not is_safe_url(str(request.url)):
        raise UnsafeURL(f"blocked unsafe URL: {request.url}")


def build_client() -> httpx.Client:
    """Module HTTP client; honours config `proxy` and `ca_bundle` (empty = httpx defaults)."""
    kw: dict = {}
    proxy = str(_cfg("proxy", "") or "")
    if proxy:
        kw["proxy"] = proxy
    ca = str(_cfg("ca_bundle", "") or "")
    if ca:
        kw["verify"] = ca
    return httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True,
                        event_hooks={"request": [_guard_request]}, **kw)


_client = build_client()

_rate_lock = threading.Lock()
_robots_lock = threading.RLock()
_breaker_lock = threading.Lock()
_fail_count: dict[str, int] = {}
_open_until: dict[str, float] = {}

# Hosts whose API docs ask for a specific minimum interval.
HOST_DELAY = {"export.arxiv.org": 3.1, "arxiv.org": 3.1, "api.semanticscholar.org": 1.2}

MAX_CRAWL_DELAY = 30.0
RETRY_STATUS = (429, 500, 502, 503, 504)
BREAKER_THRESHOLD = 5
BREAKER_COOLDOWN = 60.0
MAX_RETRY_AFTER = 120.0
MAX_CACHE_BYTES = 20 * 1024 * 1024

# ---------------------------------------------------------------- metrics

_metrics_lock = threading.Lock()
_COUNTERS = ("requests", "cache_hits", "cache_misses", "revalidated", "bytes", "retries", "failures")
_metrics: dict = {k: 0 for k in _COUNTERS}
_per_host: dict[str, int] = {}


def _bump(name: str, n: int = 1) -> None:
    with _metrics_lock:
        _metrics[name] += n


def metrics() -> dict:
    """Snapshot of request counters. `requests` counts network attempts; `failures` counts get() calls that
    raised; `per_host` maps host -> network attempts."""
    with _metrics_lock:
        return {**_metrics, "per_host": dict(_per_host)}


def reset_metrics() -> None:
    with _metrics_lock:
        for k in _COUNTERS:
            _metrics[k] = 0
        _per_host.clear()


# ---------------------------------------------------------------- per-host rate policy

_rate_table: dict[str, float] | None = None
_delay_override: dict[str, float] = {}


def _load_rate_table() -> dict[str, float]:
    """`[rate]` table of config.toml (host -> min seconds between requests); loaded once."""
    global _rate_table
    if _rate_table is None:
        table: dict[str, float] = {}
        try:
            from . import config

            data = tomllib.loads(Path(config.CONFIG_FILE).read_text(encoding="utf-8"))
            for h, v in (data.get("rate") or {}).items():
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                    table[str(h)] = float(v)
        except Exception:
            pass
        _rate_table = table
    return _rate_table


def set_host_delay(host: str, seconds: float) -> None:
    """Override the minimum interval for a host (highest precedence)."""
    with _rate_lock:
        _delay_override[host] = max(0.0, float(seconds))


def _host_delay(host: str) -> float:
    if host in _delay_override:
        return _delay_override[host]
    table = _load_rate_table()
    if host in table:
        return table[host]
    return HOST_DELAY.get(host, DEFAULT_DELAY)


class HostUnavailable(RuntimeError):
    """Raised without touching the network while a host's circuit breaker is open."""


class ResponseTooLarge(ValueError):
    pass


# ---------------------------------------------------------------- rate limiting / robots

def wait_turn(url: str) -> None:
    """Block until this caller's slot for the host. Slots are reserved under a lock, so threads queue up."""
    host = urlparse(url).netloc
    with _rate_lock:
        delay = max(_host_delay(host), _crawl_delay.get(host, 0.0))
        now = time.monotonic()
        slot = max(now, _last_hit.get(host, float("-inf")) + delay)
        _last_hit[host] = slot
    if slot > now:
        time.sleep(slot - now)


def robots_allows(url: str) -> bool:
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    with _robots_lock:
        if base not in _robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = _client.get(base + "/robots.txt", timeout=15)
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
                _robots[base] = rp
                try:
                    cd = rp.crawl_delay(USER_AGENT)
                    if cd:
                        with _rate_lock:
                            _crawl_delay[p.netloc] = min(float(cd), MAX_CRAWL_DELAY)
                except Exception:
                    pass
            except httpx.HTTPError:
                _robots[base] = None  # unreachable robots.txt -> allow
        rp = _robots[base]
    return True if rp is None else rp.can_fetch(USER_AGENT, url)


# ---------------------------------------------------------------- retries / breaker

def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    """Retry-After as delta-seconds or HTTP-date -> seconds to wait (>=0, capped), else None."""
    if not value:
        return None
    value = value.strip()
    try:
        secs = float(value)
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(value)
            secs = dt.timestamp() - (time.time() if now is None else now)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
    return max(0.0, min(secs, MAX_RETRY_AFTER))


def _backoff(attempt: int) -> float:
    base = 2 ** (attempt + 1)
    return base + random.uniform(0, base / 4)


def _check_breaker(host: str) -> None:
    with _breaker_lock:
        until = _open_until.get(host)
        if until is not None and time.monotonic() < until:
            raise HostUnavailable(f"{host} unavailable: {_fail_count.get(host, 0)} consecutive failures, "
                                  f"retrying in {until - time.monotonic():.0f}s")


def _record_failure(host: str) -> None:
    with _breaker_lock:
        n = _fail_count.get(host, 0) + 1
        _fail_count[host] = n
        if n >= BREAKER_THRESHOLD:
            _open_until[host] = time.monotonic() + BREAKER_COOLDOWN


def _record_success(host: str) -> None:
    with _breaker_lock:
        _fail_count.pop(host, None)
        _open_until.pop(host, None)


def reset_breakers() -> None:
    with _breaker_lock:
        _fail_count.clear()
        _open_until.clear()


# ---------------------------------------------------------------- disk cache

def _cache_dir() -> Path:
    try:
        from . import config

        base = Path(config.CACHE_DIR)
    except Exception:
        from . import config

        base = Path(config.HOME) / "cache"
    return base / "http"


def cache_enabled() -> bool:
    if os.environ.get("INFOCOLLECTOR_NO_CACHE"):
        return False
    # Don't let tests that never set a home dir write into the working directory.
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("INFOCOLLECTOR_HOME"):
        return False
    return True


def _cache_key(url: str, params: dict | None) -> str:
    raw = url + "?" + json.dumps(sorted((str(k), str(v)) for k, v in (params or {}).items()))
    return hashlib.sha256(raw.encode()).hexdigest()


def _cache_load(key: str) -> tuple[dict, bytes] | None:
    d = _cache_dir()
    try:
        meta = json.loads((d / f"{key}.json").read_text("utf-8"))
        return meta, (d / f"{key}.body").read_bytes()
    except (OSError, ValueError):
        return None


def _cache_store(key: str, meta: dict, body: bytes) -> None:
    d = _cache_dir()
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{key}.body").write_bytes(body)
        (d / f"{key}.json").write_text(json.dumps(meta), "utf-8")
    except OSError:
        pass


def clear_cache() -> int:
    """Delete the HTTP cache; returns number of files removed."""
    n = 0
    d = _cache_dir()
    if d.is_dir():
        for f in d.iterdir():
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
    return n


def _cached_response(url: str, meta: dict, body: bytes) -> httpx.Response:
    return httpx.Response(200, content=body, headers={"content-type": meta.get("content_type") or ""},
                          request=httpx.Request("GET", url))


def _send(url: str, params: dict | None, headers: dict | None, max_bytes: int | None,
          timeout: float | None = None) -> httpx.Response:
    if timeout is None:
        timeout = float(_cfg("source_timeout", 30))
    req = _client.build_request("GET", url, params=params, headers=headers, timeout=timeout)
    resp = _client.send(req, stream=True)
    try:
        if not is_safe_url(str(resp.url)):
            raise UnsafeURL(f"redirected to unsafe URL: {resp.url}")
        cl = resp.headers.get("content-length")
        if max_bytes and cl and cl.isdigit() and int(cl) > max_bytes:
            raise ResponseTooLarge(f"{url}: {cl} bytes > {max_bytes}")
        buf = bytearray()
        for chunk in resp.iter_bytes():
            buf += chunk
            if max_bytes and len(buf) > max_bytes:
                raise ResponseTooLarge(f"{url}: body exceeds {max_bytes} bytes")
    finally:
        resp.close()
    hdrs = [(k, v) for k, v in resp.headers.multi_items() if k.lower() not in ("content-encoding", "content-length")]
    return httpx.Response(resp.status_code, headers=hdrs, content=bytes(buf), request=req)


def get(url: str, *, params: dict | None = None, headers: dict | None = None, check_robots: bool = False,
        retries: int = 4, cache: bool = True, max_bytes: int | None = None,
        timeout: float | None = None) -> httpx.Response:
    """GET with cache, retries, breaker, SSRF guard. `timeout` (seconds) defaults to config `source_timeout`."""
    if not is_safe_url(url):
        _bump("failures")
        raise UnsafeURL(f"blocked unsafe URL: {url}")
    try:
        return _get(url, params, headers, check_robots, retries, cache, max_bytes, timeout)
    except Exception:
        _bump("failures")
        raise


def _get(url, params, headers, check_robots, retries, cache, max_bytes, timeout) -> httpx.Response:
    if check_robots and not robots_allows(url):
        raise PermissionError(f"robots.txt disallows {url}")
    host = urlparse(url).netloc
    use_cache = cache and cache_enabled()
    key = _cache_key(url, params) if use_cache else ""
    cached = _cache_load(key) if use_cache else None
    hdrs = dict(headers or {})
    if cached:
        meta, body = cached
        ttl = float(_cfg("http_cache_ttl_hours", 24)) * 3600
        if time.time() - meta.get("fetched", 0) < ttl:
            _bump("cache_hits")
            return _cached_response(url, meta, body)
        if meta.get("etag"):
            hdrs["If-None-Match"] = meta["etag"]
        if meta.get("last_modified"):
            hdrs["If-Modified-Since"] = meta["last_modified"]
    _bump("cache_misses")
    for attempt in range(retries + 1):
        _check_breaker(host)
        wait_turn(url)
        _bump("requests")
        with _metrics_lock:
            _per_host[host] = _per_host.get(host, 0) + 1
        try:
            r = _send(url, params, hdrs or None, max_bytes, timeout)
        except httpx.TransportError:
            _record_failure(host)
            if attempt == retries:
                raise
            _bump("retries")
            time.sleep(_backoff(attempt))
            continue
        _bump("bytes", len(r.content))
        if r.status_code in RETRY_STATUS:
            _record_failure(host)
            if attempt < retries:
                _bump("retries")
                ra = parse_retry_after(r.headers.get("retry-after"))
                time.sleep(ra if ra is not None else _backoff(attempt))
                continue
            r.raise_for_status()
        _record_success(host)
        if r.status_code == 304 and cached:
            _bump("revalidated")
            meta, body = cached
            meta["fetched"] = time.time()
            _cache_store(key, meta, body)
            return _cached_response(url, meta, body)
        r.raise_for_status()
        if use_cache and r.status_code == 200 and len(r.content) <= MAX_CACHE_BYTES:
            _cache_store(key, {
                "url": url, "fetched": time.time(), "etag": r.headers.get("etag", ""),
                "last_modified": r.headers.get("last-modified", ""),
                "content_type": r.headers.get("content-type", "")}, r.content)
        return r
    raise RuntimeError("unreachable")


# ---------------------------------------------------------------- text extraction

def _local_pdf_to_text(data: bytes, max_pages: int = 80) -> str:
    import logging

    from pypdf import PdfReader

    logging.getLogger("pypdf").setLevel(logging.ERROR)

    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in reader.pages[:max_pages]).strip()
    except Exception:
        return ""


def _local_html_to_text(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    title = (soup.title.string or "").strip() if soup.title else ""
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg"]):
        tag.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    lines = [ln.strip() for ln in main.get_text("\n").splitlines()]
    return title, "\n".join(ln for ln in lines if ln)


def pdf_to_text(data: bytes, max_pages: int = 80) -> str:
    try:
        from . import extract

        fn = extract.pdf_to_text
    except (ImportError, AttributeError):
        return _local_pdf_to_text(data, max_pages)
    return fn(data, max_pages)


def html_to_text(html: str) -> tuple[str, str]:
    """Return (title, main text) with nav/footer/script noise removed."""
    try:
        from . import extract

        fn = extract.html_to_text
    except (ImportError, AttributeError):
        return _local_html_to_text(html)
    return fn(html)


def fetch_text(url: str) -> str:
    """Download a URL (PDF or HTML) and return plain text. Empty string on failure."""
    max_bytes = int(float(_cfg("max_download_mb", 60)) * 1024 * 1024)
    try:
        r = get(url, check_robots=True, cache=True, max_bytes=max_bytes)
    except Exception:
        return ""
    ctype = r.headers.get("content-type", "")
    try:
        from . import extract

        if hasattr(extract, "bytes_to_text"):
            return extract.bytes_to_text(r.content, ctype, url)
    except ImportError:
        pass
    except Exception:
        return ""
    if "pdf" in ctype or url.lower().endswith(".pdf"):
        return pdf_to_text(r.content)
    return html_to_text(r.text)[1]
