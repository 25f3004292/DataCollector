"""Pure crawler helpers: URL hygiene, sitemap/feed parsing, priority frontier, decision cache.

Nothing here touches a browser or the network, so it is all unit-testable offline.
"""

from __future__ import annotations

import hashlib
import heapq
import ipaddress
import json
import posixpath
import re
import sqlite3
import unicodedata
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote_plus, urlencode, urljoin, urlparse, urlunparse

# ------------------------------------------------------------------------- URLs

_TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|mc_cid|mc_eid|igshid|yclid|msclkid)$", re.I)


def normalize_url(url: str) -> str:
    """Local fallback canonicalizer: lowercase host, drop fragment/tracking params, sort the query."""
    try:
        p = urlparse(url.strip())
    except ValueError:
        return url
    q = sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.match(k))
    path = p.path or ("/" if p.netloc else "")
    return urlunparse((p.scheme.lower(), p.netloc.lower(), path, p.params, urlencode(q), ""))


def canon(url: str) -> str:
    """Use normalize.canonical_url when another module provides it, else normalize_url."""
    try:
        from .normalize import canonical_url
    except ImportError:
        return normalize_url(url)
    try:
        return canonical_url(url) or normalize_url(url)
    except Exception:
        return normalize_url(url)


_BAD_SCHEMES = ("mailto:", "javascript:", "tel:", "data:", "ftp:", "file:", "sms:")
_TRAP_RX = re.compile(r"log(out|off)|sign.?out|/calendar|[?&](date|month|year|ical|outlook-ical)=|/events?/\d{4}[-/]\d{2}"
                      r"|/\d{4}/\d{2}/\d{2}/?$|action=(login|logout)", re.I)


def _private_host(host: str) -> bool:
    host = (host or "").rstrip(".").lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved \
        or ip.is_multicast or ip.is_unspecified


def is_crawlable(url: str) -> bool:
    u = (url or "").strip()
    if not u or len(u) > 300 or u.lower().startswith(_BAD_SCHEMES):
        return False
    try:
        p = urlparse(u)
        host = p.hostname or ""
    except ValueError:
        return False
    if p.scheme not in ("http", "https") or not p.netloc or _private_host(host):
        return False
    if _TRAP_RX.search(u):
        return False
    segs = [s for s in p.path.split("/") if s]
    # the same segment 3+ times (/a/b/a/b/a/...) is a relative-link loop
    if any(segs.count(s) >= 3 for s in set(segs)):
        return False
    return True


# ------------------------------------------------------------------------- resources / hashing

_BLOCKED_TYPES = {"image", "font", "media"}


def should_block(resource_type: str, url: str = "") -> bool:
    """Abort heavy resources we never read. Stylesheets stay (layout visibility checks need them)."""
    return resource_type in _BLOCKED_TYPES


def content_hash(text: str) -> str:
    norm = " ".join((text or "").split()).lower()
    return hashlib.sha1(norm.encode("utf-8", "ignore")).hexdigest()


# ------------------------------------------------------------------------- sitemap / feeds

def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _parse_xml(text: str):
    try:
        return ET.fromstring((text or "").lstrip("\ufeff").strip())
    except ET.ParseError:
        return None


def parse_sitemap(xml_text: str) -> tuple[list[str], list[str]]:
    """Return (page urls, child sitemap urls) for a urlset or sitemapindex."""
    root = _parse_xml(xml_text)
    if root is None:
        return [], []
    urls, children = [], []
    kind = _local(root.tag)
    for node in root:
        if _local(node.tag) not in ("url", "sitemap"):
            continue
        loc = next((c.text.strip() for c in node if _local(c.tag) == "loc" and c.text), "")
        if loc:
            (children if kind == "sitemapindex" or _local(node.tag) == "sitemap" else urls).append(loc)
    return urls, children


def sitemap_candidates(site_start_url: str, robots_text: str = "") -> list[str]:
    p = urlparse(site_start_url)
    out = [m.group(1).strip() for m in re.finditer(r"(?im)^\s*sitemap\s*:\s*(\S+)", robots_text or "")]
    default = f"{p.scheme}://{p.netloc}/sitemap.xml"
    if default not in out:
        out.append(default)
    return out


def _text(el, *names) -> str:
    for c in el:
        if _local(c.tag) in names:
            return "".join(c.itertext()).strip()
    return ""


def parse_feed(xml_text: str) -> list[dict]:
    """RSS 2.0 / Atom -> [{url,title,published,summary}]."""
    root = _parse_xml(xml_text)
    if root is None:
        return []
    out = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        url = ""
        if _local(el.tag) == "entry":
            links = [c for c in el if _local(c.tag) == "link"]
            pick = next((c for c in links if c.get("rel", "alternate") == "alternate"), links[0] if links else None)
            url = (pick.get("href") or "").strip() if pick is not None else ""
        else:
            url = _text(el, "link")
        url = url or _text(el, "guid", "id")
        if not url.startswith("http"):
            continue
        summary = re.sub(r"<[^>]+>", " ", _text(el, "summary", "description", "content", "encoded"))
        out.append({"url": url, "title": _text(el, "title"),
                    "published": _text(el, "published", "updated", "pubdate", "date"),
                    "summary": " ".join(summary.split())[:600]})
    return out


class _FeedLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "link" and "alternate" in (a.get("rel") or "").lower() and a.get("href") \
                and (a.get("type") or "").lower() in ("application/rss+xml", "application/atom+xml"):
            self.hrefs.append(a["href"])


def find_feed_links(html: str, base_url: str) -> list[str]:
    p = _FeedLinks()
    try:
        p.feed(html or "")
    except Exception:
        pass
    return list(dict.fromkeys(urljoin(base_url, h) for h in p.hrefs))


# ------------------------------------------------------------------------- priority frontier

_MATERIAL_HINT = re.compile(r"\.pdf($|\?)|notes|slides|lecture|handout|transcript|syllabus|reading|paper", re.I)


def link_priority(url: str, text: str, topic_terms, depth: int = 0, boost: float = 0.0) -> float:
    """Higher is better: topic overlap, material-looking URL, shallow depth, optional boost."""
    words = set(re.findall(r"[a-z0-9]{3,}", (unquote_plus(url) + " " + (text or "")).lower()))
    overlap = len(words & {t.lower() for t in topic_terms})
    score = 3.0 * overlap + (2.0 if _MATERIAL_HINT.search(url) else 0.0) - 0.5 * depth + boost
    return score


class Frontier:
    """Max-priority queue with URL dedupe (by normalized URL) and a size cap."""

    def __init__(self, max_size: int = 2000, normalizer=canon):
        self.max_size, self._norm = max_size, normalizer
        self._heap: list[tuple[float, int, str, int]] = []
        self._seen: set[str] = set()
        self._n = 0

    def __len__(self) -> int:
        return len(self._heap)

    def __bool__(self) -> bool:
        return bool(self._heap)

    def __contains__(self, url: str) -> bool:
        return self._norm(url) in self._seen

    def push(self, url: str, priority: float = 0.0, depth: int = 0) -> bool:
        key = self._norm(url)
        if key in self._seen or len(self._heap) >= self.max_size:
            return False
        self._seen.add(key)
        self._n += 1
        heapq.heappush(self._heap, (-priority, self._n, url, depth))  # counter keeps FIFO among ties
        return True

    def pop(self) -> tuple[str, int]:
        """Return (url, depth) of the best item."""
        _, _, url, depth = heapq.heappop(self._heap)
        return url, depth

    def mark_seen(self, url: str) -> None:
        self._seen.add(self._norm(url))


# ------------------------------------------------------------------------- decision cache

def _db_path():
    from . import config

    return config.HOME / "cache" / "decisions.sqlite"


def decision_key(topic: str, site_name: str, url: str, compact: str) -> str:
    h = hashlib.sha1(compact.encode("utf-8", "ignore")).hexdigest()
    return hashlib.sha1(f"{topic}\x00{site_name}\x00{url}\x00{h}".encode("utf-8", "ignore")).hexdigest()


def _connect(path=None):
    path = path or _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=5)
    con.execute("CREATE TABLE IF NOT EXISTS decisions (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return con


def cache_get(key: str, path=None) -> dict | None:
    try:
        con = _connect(path)
        try:
            row = con.execute("SELECT value FROM decisions WHERE key=?", (key,)).fetchone()
        finally:
            con.close()
        return json.loads(row[0]) if row else None
    except Exception:
        return None


def cache_put(key: str, value: dict, path=None) -> None:
    try:
        con = _connect(path)
        try:
            with con:
                con.execute("INSERT OR REPLACE INTO decisions VALUES (?,?)", (key, json.dumps(value)))
        finally:
            con.close()
    except Exception:
        pass


# ------------------------------------------------------------------------- text sanitising (untrusted pages)

_DROP_CATS = {"Cc", "Cf", "Co", "Cs", "Cn"}  # control, format (zero-width, bidi), private, surrogate, unassigned
_TAGLIKE = re.compile(r"<(?=\s*[/!?]?\s*[A-Za-z_])")
_FENCE = re.compile(r"`{3,}|~{3,}|={4,}|-{4,}|#{3,}")


def sanitize_text(s: str, max_len: int = 200) -> str:
    """Make page-derived text safe to show to a model or a log.

    Removes control / zero-width / bidi characters, applies NFKC (so full-width look-alikes of `<` collapse
    to the real one), collapses whitespace, neutralises tag-like and fence-like delimiter tokens, truncates.
    """
    if not isinstance(s, str):
        s = "" if s is None else str(s)
    s = unicodedata.normalize("NFKC", s[: max(max_len, 0) * 4 + 64])
    s = "".join(" " if ch.isspace() else ("" if unicodedata.category(ch) in _DROP_CATS else ch) for ch in s)
    s = " ".join(s.split())
    s = _TAGLIKE.sub("\u2039", s).replace(">", "\u203a")
    s = _FENCE.sub(lambda m: m.group(0)[0] + "\u00b7" * (len(m.group(0)) - 1), s)
    return s[: max(max_len, 0)].strip()


def sanitize_snapshot(snap: dict) -> dict:
    """Copy of a page snapshot with title, headings and element text sanitised (hrefs/ids untouched)."""
    out = dict(snap)
    out["title"] = sanitize_text(snap.get("title", ""), 200)
    out["headings"] = [h for h in (sanitize_text(h, 200) for h in (snap.get("headings") or [])[:25]) if h]
    els = []
    for e in snap.get("elements") or []:
        e2 = dict(e)
        e2["text"] = sanitize_text(e.get("text", ""), 200)
        els.append(e2)
    out["elements"] = els
    return out


# ------------------------------------------------------------------------- material type / size policy

MAX_MATERIAL_BYTES = 60 * 1024 * 1024
_MATERIAL_EXTS = {".pdf", ".html", ".htm", ".docx", ".pptx", ".ipynb", ".vtt", ".srt", ".txt", ".md"}
_MATERIAL_CTYPES = {
    "application/pdf", "text/html", "application/xhtml+xml", "text/plain", "text/markdown", "text/vtt",
    "application/x-subrip", "application/x-ipynb+json",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
_GENERIC_CTYPES = {"", "application/octet-stream", "binary/octet-stream", "application/x-download",
                   "application/download", "application/json"}


def material_type_ok(content_type: str, url: str = "") -> bool:
    """Allowlist by content-type, falling back to the URL extension for generic types."""
    ct = (content_type or "").lower().split(";")[0].strip()
    try:
        ext = posixpath.splitext(urlparse(url or "").path.lower())[1]
    except ValueError:
        ext = ""
    if ct in _MATERIAL_CTYPES:
        return True
    return ct in _GENERIC_CTYPES and ext in _MATERIAL_EXTS


def material_size_ok(content_length, limit: int = MAX_MATERIAL_BYTES) -> bool:
    """False when a declared Content-Length exceeds the limit. Missing/garbage values pass (body is capped later)."""
    try:
        return int(content_length) <= limit
    except (TypeError, ValueError):
        return True


# ------------------------------------------------------------------------- wall detection

_LOGIN_RX = re.compile(r"\b(sign|log)[ -]?in\b|\blog ?in to\b|\bplease (sign|log)", re.I)
_ENROLL_BTN_RX = re.compile(r"^(enroll|audit|join|start (learning|course)|register for free)", re.I)


def detect_wall(snap: dict) -> str | None:
    """Cheap pure guess: 'login-wall', 'enroll-wall' or None, from title/headings and the element mix."""
    els = snap.get("elements") or []
    links = [e for e in els if e.get("href")]
    heads = " ".join([snap.get("title", "")] + list(snap.get("headings") or []))
    if _LOGIN_RX.search(heads) and len(links) <= 25:
        return "login-wall"
    if len(links) <= 25 and any(not e.get("href") and not e.get("input") and _ENROLL_BTN_RX.search(e.get("text", ""))
                                for e in els):
        return "enroll-wall"
    return None
