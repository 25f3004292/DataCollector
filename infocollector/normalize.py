"""Normalisation of URLs, titles, dates and whole Documents (pure functions, stdlib only)."""

from __future__ import annotations

import html
import re
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TRACK_EXACT = {"fbclid", "gclid", "ref", "ref_src", "mc_cid", "mc_eid", "igshid"}
_HTTPS_HOSTS = {
    "arxiv.org", "www.arxiv.org", "export.arxiv.org", "doi.org", "dx.doi.org", "openreview.net",
    "api.openalex.org", "openalex.org", "europepmc.org", "www.semanticscholar.org", "api.semanticscholar.org",
    "ocw.mit.edu", "www.biorxiv.org", "www.medrxiv.org", "aclanthology.org",
}


def _is_tracking(name: str) -> bool:
    n = name.lower()
    return n.startswith("utm_") or n in _TRACK_EXACT


def canonical_url(url: str) -> str:
    """Strip tracking params, fragment and trailing slash; lowercase scheme+host.
    http->https only for well-known hosts (arxiv.org, doi.org, ...). Paths keep their case."""
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return url
    scheme = parts.scheme.lower()
    host = parts.netloc.lower()
    if scheme == "http" and host.split(":")[0] in _HTTPS_HOSTS:
        scheme = "https"
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _is_tracking(k)])
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, host, path, query, ""))


_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def collapse_ws(s: str) -> str:
    return _WS.sub(" ", s or "").strip()


def clean_title(title: str) -> str:
    """Unescape HTML entities, drop tags, collapse whitespace."""
    t = html.unescape(_TAG.sub(" ", title or ""))
    return collapse_ws(t)


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _valid(y: int, m: int, d: int) -> bool:
    try:
        datetime(y, m, d)
        return 1000 <= y <= 2999
    except ValueError:
        return False


def normalize_date(s: str) -> str:
    """Return 'YYYY-MM-DD', or 'YYYY' when only the year/month is known, or '' if unparseable."""
    s = collapse_ws(str(s or ""))
    if not s:
        return ""
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", s) or re.match(r"^(\d{4})(\d{2})(\d{2})(?!\d)", s)
    if m:
        y, mo, d = map(int, m.groups())
        return f"{y:04d}-{mo:02d}-{d:02d}" if _valid(y, mo, d) else ""
    m = re.match(r"^(\d{4})(?:[-/.](\d{1,2}))?$", s)
    if m:
        y = int(m.group(1))
        return f"{y:04d}" if 1000 <= y <= 2999 else ""
    # "Jan 5, 2023", "5 January 2023", "January 2023"
    m = re.match(r"^(?:[A-Za-z]+,\s*)?([A-Za-z]{3,})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", s)
    if m and m.group(1)[:3].lower() in _MONTHS:
        mo, d, y = _MONTHS[m.group(1)[:3].lower()], int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}" if _valid(y, mo, d) else ""
    m = re.match(r"^(?:[A-Za-z]+,\s*)?(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,})\.?,?\s+(\d{4})", s)
    if m and m.group(2)[:3].lower() in _MONTHS:
        d, mo, y = int(m.group(1)), _MONTHS[m.group(2)[:3].lower()], int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}" if _valid(y, mo, d) else ""
    m = re.match(r"^([A-Za-z]{3,})\.?\s+(\d{4})$", s)
    if m and m.group(1)[:3].lower() in _MONTHS:
        return m.group(2)
    return ""


def as_text(v) -> str:
    """Coerce API values to text: some sources return authors/tags as {"name": ...} objects or nested lists."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        for k in ("name", "display_name", "full_name", "fullname", "text", "value", "label", "title"):
            if isinstance(v.get(k), str):
                return v[k]
        given, family = v.get("given") or v.get("first"), v.get("family") or v.get("last")
        if isinstance(given, str) or isinstance(family, str):
            return " ".join(x for x in (given, family) if isinstance(x, str))
        return ""
    if isinstance(v, (list, tuple)):
        return " ".join(as_text(x) for x in v)
    return str(v)


def normalize_doc(doc):
    """Normalise a Document in place (and return it): whitespace, title, date, authors, URLs."""
    doc.url = canonical_url(as_text(doc.url))
    doc.pdf_url = canonical_url(as_text(doc.pdf_url)) if doc.pdf_url else ""
    doc.title = clean_title(as_text(doc.title))
    doc.summary = collapse_ws(as_text(doc.summary))
    doc.text = as_text(doc.text).strip()
    doc.published = normalize_date(as_text(doc.published)) if doc.published else ""
    seen, authors = set(), []
    for a in doc.authors if isinstance(doc.authors, (list, tuple)) else [doc.authors]:
        a = collapse_ws(as_text(a))
        if a and a.lower() not in seen:
            seen.add(a.lower())
            authors.append(a)
    doc.authors = authors
    cats = doc.categories if isinstance(doc.categories, (list, tuple)) else [doc.categories]
    doc.categories = [c for c in (collapse_ws(as_text(c)) for c in cats) if c]
    doc.license = collapse_ws(as_text(doc.license))
    return doc
