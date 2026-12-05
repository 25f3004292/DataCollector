"""Turn reading lists into Documents (124, 125).

* Seed files: one DOI, arXiv id or URL per line (``#`` comments allowed).
* BibTeX (.bib) and RIS (.ris) files, as exported by Zotero / Mendeley / Google Scholar.

Parsing is offline; `resolve` optionally looks each item up in OpenAlex (or arXiv) to fill in the
abstract, license, open PDF and citation count.
"""

from __future__ import annotations

import re
from pathlib import Path

from .models import Document

_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.I)
_ARXIV = re.compile(r"(?:arxiv[:/ ]\s*|abs/|pdf/)?\b(\d{4}\.\d{4,5}(?:v\d+)?|[a-z\-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?)\b", re.I)


def classify(line: str) -> tuple[str, str] | None:
    """('doi'|'arxiv'|'url', value) for one seed line, or None if it is blank/a comment/unrecognised."""
    s = line.strip()
    if not s or s.startswith("#"):
        return None
    if "arxiv.org" in s.lower() or s.lower().startswith("arxiv"):
        m = _ARXIV.search(s)
        if m:
            return "arxiv", re.sub(r"v\d+$", "", m.group(1))
    m = _DOI.search(s)
    if m:
        return "doi", m.group(1).rstrip(".,;)")
    if re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", s):
        return "arxiv", re.sub(r"v\d+$", "", s)
    if s.startswith(("http://", "https://")):
        return "url", s
    return None


def seed_doc(kind: str, value: str) -> Document:
    url = {"doi": f"https://doi.org/{value}", "arxiv": f"https://arxiv.org/abs/{value}"}.get(kind, value)
    return Document(url=url, title="", source="seed", kind="paper" if kind != "url" else "page")


def read_seeds(path: str | Path) -> list[Document]:
    out, seen = [], set()
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        c = classify(line)
        if c and c not in seen:
            seen.add(c)
            out.append(seed_doc(*c))
    return out


# ------------------------------------------------------------------------- BibTeX

def _bib_fields(body: str) -> dict[str, str]:
    """Parse `key = {value}` / `key = "value"` / `key = 123` pairs, honouring nested braces."""
    fields: dict[str, str] = {}
    i, n = 0, len(body)
    while i < n:
        m = re.compile(r"\s*,?\s*([A-Za-z][\w\-]*)\s*=\s*").match(body, i)
        if not m:
            break
        key, i = m.group(1).lower(), m.end()
        if i < n and body[i] == "{":
            depth, j = 0, i
            while j < n:
                if body[j] == "{":
                    depth += 1
                elif body[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            val, i = body[i + 1:j], j + 1
        elif i < n and body[i] == '"':
            j = body.find('"', i + 1)
            j = n if j < 0 else j
            val, i = body[i + 1:j], j + 1
        else:
            m2 = re.compile(r"[^,}\s]+").match(body, i)
            val, i = (m2.group(0), m2.end()) if m2 else ("", i + 1)
        fields[key] = re.sub(r"\s+", " ", val.replace("{", "").replace("}", "")).strip()
    return fields


def parse_bibtex(text: str) -> list[Document]:
    docs = []
    pos = 0
    head = re.compile(r"@(\w+)\s*\{")
    while True:
        m = head.search(text, pos)
        if not m:
            break
        kind = m.group(1).lower()
        # the entry runs to its matching closing brace
        depth, j = 1, m.end()
        while j < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[j], 0)
            j += 1
        pos = j
        if kind in ("comment", "string", "preamble"):
            continue
        entry = text[m.end():j - 1]
        key, _, body = entry.partition(",")
        m_key = key.strip()
        f = _bib_fields(body)
        if not f.get("title"):
            continue
        doi = f.get("doi", "")
        eprint = f.get("eprint", "") if "arxiv" in (f.get("archiveprefix", "") + f.get("eprinttype", "")).lower() else ""
        url = (f"https://doi.org/{doi}" if doi else f"https://arxiv.org/abs/{eprint}" if eprint
               else f.get("url", "") or f"bibtex:{m_key}")
        docs.append(Document(
            url=url, title=f["title"], source="bibtex", summary=f.get("abstract", ""),
            authors=[a.strip() for a in f.get("author", "").split(" and ") if a.strip()],
            published=f.get("year", ""), categories=[f[k] for k in ("journal", "booktitle") if f.get(k)],
            kind="book" if kind == "book" else "paper"))
    return docs


# ------------------------------------------------------------------------- RIS

def parse_ris(text: str) -> list[Document]:
    docs, rec = [], {}
    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])  - ?(.*)$", line.rstrip())
        if not m:
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "ER":
            if rec.get("TI") or rec.get("T1"):
                doi = (rec.get("DO") or [""])[0]
                url = f"https://doi.org/{doi}" if doi else (rec.get("UR") or [""])[0]
                title = (rec.get("TI") or rec.get("T1"))[0]
                docs.append(Document(
                    url=url or f"ris:{title[:60]}", title=title, source="ris",
                    summary=" ".join(rec.get("AB", []) + rec.get("N2", [])),
                    authors=rec.get("AU", []) + rec.get("A1", []),
                    published=((rec.get("PY") or rec.get("Y1") or rec.get("DA") or [""])[0])[:10].replace("/", "-"),
                    categories=rec.get("JO", []) + rec.get("T2", []) + rec.get("KW", [])[:4],
                    kind="book" if (rec.get("TY") or [""])[0] == "BOOK" else "paper"))
            rec = {}
        else:
            rec.setdefault(tag, []).append(val)
    return docs


def read_any(path: str | Path) -> list[Document]:
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig")
    if p.suffix.lower() == ".bib" or text.lstrip().startswith("@"):
        return parse_bibtex(text)
    if p.suffix.lower() == ".ris" or re.search(r"^TY  - ", text, re.M):
        return parse_ris(text)
    return read_seeds(p)


# ------------------------------------------------------------------------- online resolution

def arxiv_by_id(arxiv_id: str) -> Document | None:
    """One arXiv record by id via the arXiv API (id_list). None on any failure."""
    import xml.etree.ElementTree as ET

    from . import net

    ns = {"a": "http://www.w3.org/2005/Atom"}
    try:
        r = net.get("https://export.arxiv.org/api/query", params={"id_list": arxiv_id, "max_results": 1})
        e = ET.fromstring(r.text).find("a:entry", ns)
    except Exception:
        return None
    if e is None or not (e.findtext("a:title", "", ns) or "").strip():
        return None
    pdf = next((ln.get("href") for ln in e.findall("a:link", ns) if ln.get("title") == "pdf"), "")
    return Document(
        url=f"https://arxiv.org/abs/{arxiv_id}", title=" ".join(e.findtext("a:title", "", ns).split()),
        source="arxiv", summary=" ".join(e.findtext("a:summary", "", ns).split()),
        authors=[a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)],
        published=e.findtext("a:published", "", ns)[:10],
        categories=[c.get("term") for c in e.findall("a:category", ns)], pdf_url=pdf, kind="paper")


def resolve(doc: Document) -> Document:
    """Fill metadata from OpenAlex (DOI / arXiv), arXiv's API, or the page itself. Keeps what is known."""
    from . import net, papers

    try:
        w = papers._openalex_work(doc)
    except Exception:
        w = None
    if w:
        full = papers._openalex_doc(w)
        for k in ("title", "summary", "authors", "published", "categories", "license", "pdf_url", "citations"):
            if not getattr(doc, k):
                setattr(doc, k, getattr(full, k))
        if doc.source in ("seed",):
            doc.source = "openalex"
    m = re.search(r"arxiv\.org/abs/([^\s?#]+)", doc.url)
    if m and not (doc.title and doc.summary):
        got = arxiv_by_id(m.group(1))
        if got:
            return got
    if doc.kind == "page" and not doc.text:
        doc.text = net.fetch_text(doc.url)
        doc.summary = doc.summary or doc.text[:600]
        doc.title = doc.title or doc.url
    return doc
