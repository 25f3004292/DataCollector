"""Research / reference sources. All use official, free, public APIs - no scraping, no login.

    arxiv            arXiv API (preprints: CS, math, physics, ...)
    openalex         OpenAlex (250M+ works across all institutes, with citation counts + licenses)
    semanticscholar  Semantic Scholar Graph API (AI-focused metadata, citation counts, OA PDFs)
    europepmc        Europe PMC (biomedical / life sciences, open-access full text)
    openreview       OpenReview (ICLR / NeurIPS / ICML / TMLR submissions + reviews)
    crossref         Crossref (DOI metadata for scholarly works, licenses; CROSSREF_MAILTO for polite pool)
    wikipedia        English Wikipedia (full article text, CC BY-SA 4.0)
    doaj             Directory of Open Access Journals (OA articles with journal license)
    zenodo           Zenodo (research outputs, datasets-adjacent publications, with licenses + PDFs)
    internetarchive  Internet Archive texts (only items with an open license / public domain)
    gutenberg        Project Gutenberg via Gutendex (public-domain books)
    biorxiv, medrxiv bioRxiv / medRxiv details API (date windows, client-side query filter)
    hal              HAL open archive search
    dblp             DBLP publication search (metadata only)

Helpers: resolve_oa_pdf (Unpaywall, needs UNPAYWALL_EMAIL), europepmc_fulltext (JATS -> text),
arxiv_license (OAI-PMH), enrich (fills license / pdf_url / text on a Document), SOURCE_INFO (metadata),
arxiv_html_text, resolve_fulltext (HTML > PDF > OA PDF > PMC), references / cited_by (OpenAlex),
s2_recommendations (Semantic Scholar).
"""

from __future__ import annotations

import html as _html
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import quote

from . import net
from .models import Document

Source = Callable[[str, int], Iterator[Document]]


@dataclass
class SourceInfo:
    description: str
    needs_key: str | None
    default_license: str
    commercial_safe: bool | None   # True/False if the source's data is known to be so; None = depends on item
    kind: str


def _strip_tags(s: str | None) -> str:
    if not s:
        return ""
    return " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", s)).split())


def _s(v) -> str:
    return v if isinstance(v, str) else ""


def _first(v):
    return v[0] if isinstance(v, list) and v else None


def arxiv(query: str, limit: int) -> Iterator[Document]:
    ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
    got = 0
    while got < limit:
        n = min(100, limit - got)
        r = net.get("https://export.arxiv.org/api/query", params={
            "search_query": f'all:"{query}"', "start": got, "max_results": n, "sortBy": "relevance"})
        entries = ET.fromstring(r.text).findall("a:entry", ns)
        if not entries:
            return
        for e in entries:
            url = e.findtext("a:id", "", ns).strip()
            pdf = next((l.get("href") for l in e.findall("a:link", ns) if l.get("title") == "pdf"), "")
            yield Document(
                url=url, title=" ".join(e.findtext("a:title", "", ns).split()), source="arxiv",
                summary=" ".join(e.findtext("a:summary", "", ns).split()),
                authors=[a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)],
                published=e.findtext("a:published", "", ns)[:10],
                categories=[c.get("term") for c in e.findall("a:category", ns)],
                pdf_url=pdf, kind="paper",
            )
        got += len(entries)


def _openalex_abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = {i: w for w, idxs in inv.items() for i in idxs}
    return " ".join(pos[i] for i in sorted(pos))


def _openalex_oa(w: dict) -> tuple[str, str]:
    """(pdf_url, license): best OA location, then primary, any other location, then open_access.oa_url."""
    best = w.get("best_oa_location") or {}
    primary = w.get("primary_location") or {}
    others = [x for x in (w.get("locations") or []) if isinstance(x, dict)]
    others.sort(key=lambda x: not x.get("is_oa"))
    cands = [best, primary, *others]
    pdf = next((_s(c.get("pdf_url")) for c in cands if _s(c.get("pdf_url"))), "")
    pdf = pdf or _s((w.get("open_access") or {}).get("oa_url"))
    lic = next((_s(c.get("license")) for c in cands if _s(c.get("license"))), "")
    return pdf, lic


def _openalex_doc(w: dict) -> Document:
    pdf, lic = _openalex_oa(w)
    return Document(
        url=w.get("doi") or w.get("id"), title=w.get("display_name") or "", source="openalex",
        summary=_openalex_abstract(w.get("abstract_inverted_index")),
        authors=[a["author"]["display_name"] for a in w.get("authorships", [])[:20]],
        published=w.get("publication_date") or "",
        categories=[c["display_name"] for c in (w.get("concepts") or w.get("topics") or [])[:6]],
        license=lic, pdf_url=pdf, citations=w.get("cited_by_count"), kind="paper",
    )


def openalex(query: str, limit: int) -> Iterator[Document]:
    cursor, got = "*", 0
    while got < limit and cursor:
        r = net.get("https://api.openalex.org/works", params={
            "search": query, "per-page": min(100, limit - got), "cursor": cursor,
            "filter": "has_abstract:true"}).json()
        for w in r.get("results", []):
            yield _openalex_doc(w)
            got += 1
        cursor = r.get("meta", {}).get("next_cursor")
        if not r.get("results"):
            return


_S2_FIELDS = "title,abstract,authors,year,publicationDate,citationCount,openAccessPdf,url,fieldsOfStudy,externalIds"


def _s2_doc(p: dict) -> Document:
    ext = p.get("externalIds") or {}
    url = f"https://arxiv.org/abs/{ext['ArXiv']}" if ext.get("ArXiv") else (
        f"https://doi.org/{ext['DOI']}" if ext.get("DOI") else p.get("url", ""))
    return Document(
        url=url, title=p.get("title") or "", source="semanticscholar", summary=p.get("abstract") or "",
        authors=[a["name"] for a in (p.get("authors") or [])[:20]],
        published=p.get("publicationDate") or str(p.get("year") or ""),
        categories=p.get("fieldsOfStudy") or [], citations=p.get("citationCount"),
        pdf_url=((p.get("openAccessPdf") or {}).get("url") or ""), kind="paper",
    )


def semanticscholar(query: str, limit: int) -> Iterator[Document]:
    headers = {"x-api-key": os.environ["S2_API_KEY"]} if os.environ.get("S2_API_KEY") else None
    got = 0
    while got < limit:
        r = net.get("https://api.semanticscholar.org/graph/v1/paper/search", headers=headers, params={
            "query": query, "offset": got, "limit": min(100, limit - got), "fields": _S2_FIELDS}).json()
        data = r.get("data") or []
        for p in data:
            yield _s2_doc(p)
        got += len(data)
        if not data or r.get("next") is None:
            return


def europepmc(query: str, limit: int) -> Iterator[Document]:
    cursor, got = "*", 0
    while got < limit:
        r = net.get("https://www.ebi.ac.uk/europepmc/webservices/rest/search", params={
            "query": query, "format": "json", "resultType": "core", "pageSize": min(100, limit - got),
            "cursorMark": cursor}).json()
        rows = r.get("resultList", {}).get("result", [])
        for p in rows:
            urls = (p.get("fullTextUrlList") or {}).get("fullTextUrl", [])
            pdf = next((u["url"] for u in urls if u.get("documentStyle") == "pdf" and u.get("availability") == "Open access"), "")
            if not pdf and p.get("pmcid") and p.get("isOpenAccess") == "Y":
                pdf = f"https://europepmc.org/articles/{p['pmcid']}?pdf=render"  # also keeps the PMC id on the doc
            yield Document(
                url=f"https://doi.org/{p['doi']}" if p.get("doi") else f"https://europepmc.org/article/{p.get('source')}/{p.get('id')}",
                title=p.get("title") or "", source="europepmc", summary=p.get("abstractText") or "",
                authors=[a.strip() for a in (p.get("authorString") or "").split(",")][:20],
                published=p.get("firstPublicationDate") or "", license=p.get("license") or "",
                categories=[k for k in ((p.get("keywordList") or {}).get("keyword") or [])][:6],
                citations=p.get("citedByCount"), pdf_url=pdf, kind="paper",
            )
        got += len(rows)
        nxt = r.get("nextCursorMark")
        if not rows or not nxt or nxt == cursor:
            return
        cursor = nxt


def openreview(query: str, limit: int) -> Iterator[Document]:
    r = net.get("https://api2.openreview.net/notes/search", params={
        "term": query, "type": "terms", "content": "all", "source": "forum", "limit": min(limit, 1000)}).json()
    for n in r.get("notes", [])[:limit]:
        c = {k: (v.get("value") if isinstance(v, dict) else v) for k, v in (n.get("content") or {}).items()}
        pdf = c.get("pdf") or ""
        yield Document(
            url=f"https://openreview.net/forum?id={n['forum']}", title=c.get("title") or "", source="openreview",
            summary=c.get("abstract") or "", authors=[a.get("fullname") or a.get("name") or "" if isinstance(a, dict) else str(a) for a in (c.get("authors") or [])],
            categories=(c.get("keywords") or [])[:6] + ([c["venue"]] if c.get("venue") else []),
            pdf_url=("https://openreview.net" + pdf) if pdf.startswith("/") else pdf, kind="paper",
        )


# ---------------------------------------------------------------- new sources

def _date_parts(item: dict) -> str:
    for k in ("issued", "published", "published-online", "published-print", "created"):
        parts = _first(((item.get(k) or {}).get("date-parts")) or [])
        if parts and parts[0]:
            return "-".join(f"{int(x):02d}" if i else str(x) for i, x in enumerate(parts[:3]))
    return ""


def _crossref_doc(it: dict) -> Document:
    doi = _s(it.get("DOI"))
    authors = [" ".join(x for x in (a.get("given"), a.get("family")) if x) or _s(a.get("name"))
               for a in (it.get("author") or [])[:20] if isinstance(a, dict)]
    pdf = next((l.get("URL", "") for l in (it.get("link") or [])
                if isinstance(l, dict) and "pdf" in _s(l.get("content-type"))), "")
    raw = re.sub(r"^\s*<jats:title>\s*abstract\s*</jats:title>", "", _s(it.get("abstract")), flags=re.I)
    abstract = _strip_tags(raw)
    return Document(
        url=_s(it.get("URL")) or (f"https://doi.org/{doi}" if doi else ""),
        title=_strip_tags(_first(it.get("title"))), source="crossref", summary=abstract,
        authors=[a for a in authors if a], published=_date_parts(it),
        categories=[c for c in (it.get("subject") or []) if isinstance(c, str)][:6],
        license=_s((_first(it.get("license")) or {}).get("URL")), pdf_url=pdf,
        citations=it.get("is-referenced-by-count") if isinstance(it.get("is-referenced-by-count"), int) else None,
        kind="paper")


def crossref(query: str, limit: int) -> Iterator[Document]:
    cursor, got = "*", 0
    while got < limit and cursor:
        params = {"query.bibliographic": query, "rows": min(100, limit - got), "cursor": cursor,
                  "filter": "has-abstract:true"}
        if os.environ.get("CROSSREF_MAILTO"):
            params["mailto"] = os.environ["CROSSREF_MAILTO"]
        msg = net.get("https://api.crossref.org/works", params=params).json().get("message") or {}
        items = msg.get("items") or []
        for it in items:
            try:
                doc = _crossref_doc(it)
            except Exception:
                continue
            yield doc
        got += len(items)
        nxt = msg.get("next-cursor")
        if not items or not nxt or nxt == cursor:
            return
        cursor = nxt


def _wiki_headers() -> dict:
    """Wikimedia rejects User-Agents without contact info, so one is required (INFOCOLLECTOR_CONTACT)."""
    contact = (os.environ.get("INFOCOLLECTOR_CONTACT") or os.environ.get("UNPAYWALL_EMAIL")
               or os.environ.get("CROSSREF_MAILTO") or "")
    if not contact:
        raise RuntimeError("Wikipedia requires a contact in the User-Agent: set INFOCOLLECTOR_CONTACT to your email or URL")
    return {"User-Agent": f"infocollector/0.1 ({contact}; research data collector)"}


def wikipedia(query: str, limit: int) -> Iterator[Document]:
    api = "https://en.wikipedia.org/w/api.php"
    wh = _wiki_headers()
    hits = net.get(api, headers=wh, params={
        "action": "query", "list": "search", "srsearch": query, "srlimit": min(limit, 50),
        "format": "json", "formatversion": 2}).json()
    for h in ((hits.get("query") or {}).get("search") or [])[:limit]:
        try:
            r = net.get(api, headers=wh, params={
                "action": "query", "prop": "extracts|info", "pageids": h["pageid"], "explaintext": 1,
                "inprop": "url", "format": "json", "formatversion": 2}).json()
            pages = (r.get("query") or {}).get("pages") or []
            page = next(iter(pages.values()), {}) if isinstance(pages, dict) else (pages[0] if pages else {})
            text = _s(page.get("extract")).strip()
            title = _s(page.get("title")) or _s(h.get("title"))
            url = _s(page.get("canonicalurl")) or _s(page.get("fullurl")) or \
                "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"))
            if not text:
                continue
            doc = Document(url=url, title=title, source="wikipedia", text=text,
                           summary=text.split("\n\n")[0][:600], license="CC BY-SA 4.0", kind="page")
        except Exception:
            continue
        yield doc


def doaj(query: str, limit: int) -> Iterator[Document]:
    page, got = 1, 0
    while got < limit:
        size = min(100, limit - got)
        r = net.get(f"https://doaj.org/api/search/articles/{quote(query, safe='')}",
                    params={"page": page, "pageSize": size}).json()
        rows = r.get("results") or []
        for row in rows:
            try:
                b = row.get("bibjson") or {}
                if not b.get("title"):
                    continue
                lic = _first((b.get("journal") or {}).get("license")) or {}
                doi = next((i.get("id") for i in (b.get("identifier") or [])
                            if isinstance(i, dict) and _s(i.get("type")).lower() == "doi"), "")
                link = next((l.get("url") for l in (b.get("link") or []) if isinstance(l, dict)
                             and _s(l.get("type")) == "fulltext"), "")
                year = _s(str(b.get("year") or ""))
                pub = "-".join(x for x in (year, _s(str(b.get("month") or "")).zfill(2) if b.get("month") else "") if x)
                doc = Document(
                    url=f"https://doi.org/{doi}" if doi else (link or f"https://doaj.org/article/{row.get('id', '')}"),
                    title=_s(b.get("title")), source="doaj", summary=_strip_tags(b.get("abstract")),
                    authors=[a.get("name") for a in (b.get("author") or [])[:20] if isinstance(a, dict) and a.get("name")],
                    published=pub, categories=[k for k in (b.get("keywords") or []) if isinstance(k, str)][:6],
                    license=_s(lic.get("type")) or _s(lic.get("url")), pdf_url=_s(link), kind="paper")
            except Exception:
                continue
            yield doc
        got += len(rows)
        if not rows or len(rows) < size:
            return
        page += 1


def zenodo(query: str, limit: int, type: str = "publication") -> Iterator[Document]:  # noqa: A002
    page, got = 1, 0
    while got < limit:
        size = min(100, limit - got)
        r = net.get("https://zenodo.org/api/records", params={
            "q": query, "type": type, "size": size, "page": page, "sort": "bestmatch"}).json()
        hits = (r.get("hits") or {}).get("hits") or []
        for h in hits:
            try:
                m = h.get("metadata") or {}
                pdf = next((((f.get("links") or {}).get("self") or "") for f in (h.get("files") or [])
                            if isinstance(f, dict) and _s(f.get("key")).lower().endswith(".pdf")), "")
                lic = m.get("license")
                lic = lic.get("id", "") if isinstance(lic, dict) else _s(lic)
                doi = _s(h.get("doi") or m.get("doi"))
                kw = m.get("keywords") or []
                doc = Document(
                    url=_s((h.get("links") or {}).get("self_html") or (h.get("links") or {}).get("html"))
                    or (f"https://doi.org/{doi}" if doi else ""),
                    title=_s(m.get("title")), source="zenodo", summary=_strip_tags(m.get("description")),
                    authors=[c.get("name") for c in (m.get("creators") or [])[:20] if isinstance(c, dict) and c.get("name")],
                    published=_s(m.get("publication_date")), categories=[k for k in kw if isinstance(k, str)][:6],
                    license=lic, pdf_url=pdf, kind="paper")
            except Exception:
                continue
            yield doc
        got += len(hits)
        if not hits or len(hits) < size:
            return
        page += 1


def _open_license(lic: str, rights: str) -> str:
    low = f"{lic} {rights}".lower()
    if "creativecommons.org" in low or "publicdomain" in low or "public domain" in low:
        return lic or "public domain"
    return ""


def internetarchive(query: str, limit: int) -> Iterator[Document]:
    page, got = 1, 0
    while got < limit:
        rows_n = min(100, limit - got)
        r = net.get("https://archive.org/advancedsearch.php", params={
            "q": f"({query}) AND mediatype:texts AND (licenseurl:* OR rights:*)",
            "fl[]": ["identifier", "title", "creator", "date", "description", "licenseurl", "rights", "subject"],
            "rows": rows_n, "page": page, "output": "json"}).json()
        docs = (r.get("response") or {}).get("docs") or []
        for d in docs:
            try:
                def one(v):
                    return _s(v[0] if isinstance(v, list) and v else v)
                lic = _open_license(one(d.get("licenseurl")), one(d.get("rights")))
                if not lic or not d.get("identifier"):
                    continue
                creators = d.get("creator") or []
                creators = [creators] if isinstance(creators, str) else creators
                subj = d.get("subject") or []
                subj = [subj] if isinstance(subj, str) else subj
                desc = d.get("description")
                doc = Document(
                    url=f"https://archive.org/details/{d['identifier']}", title=one(d.get("title")),
                    source="internetarchive",
                    summary=_strip_tags(" ".join(desc) if isinstance(desc, list) else _s(desc)),
                    authors=[c for c in creators if isinstance(c, str)][:20], published=one(d.get("date"))[:10],
                    categories=[s for s in subj if isinstance(s, str)][:6], license=lic, kind="book")
            except Exception:
                continue
            yield doc
        got += len(docs)
        if len(docs) < rows_n:
            return
        page += 1


def gutenberg(query: str, limit: int) -> Iterator[Document]:
    url, params, got = "https://gutendex.com/books", {"search": query}, 0
    while url and got < limit:
        r = net.get(url, params=params).json()
        books = r.get("results") or []
        for b in books[: limit - got]:
            try:
                fmts = b.get("formats") or {}
                txt = [(k, v) for k, v in fmts.items() if k.startswith("text/plain") and not v.endswith(".zip")]
                txt.sort(key=lambda kv: "utf-8" not in kv[0])
                subjects = [s for s in (b.get("subjects") or []) if isinstance(s, str)]
                shelves = [s for s in (b.get("bookshelves") or []) if isinstance(s, str)]
                doc = Document(
                    url=f"https://www.gutenberg.org/ebooks/{b['id']}", title=_s(b.get("title")),
                    source="gutenberg", summary="; ".join(subjects + shelves),
                    authors=[a.get("name") for a in (b.get("authors") or []) if isinstance(a, dict) and a.get("name")],
                    categories=(shelves + subjects)[:6], license="public domain",
                    pdf_url=txt[0][1] if txt else "", kind="book")
            except Exception:
                continue
            got += 1
            yield doc
        url, params = r.get("next"), None
        if not books:
            return


# ---------------------------------------------------------------- enrichment helpers

def resolve_oa_pdf(doi: str) -> str:
    """Best open-access PDF (or landing) URL for a DOI via Unpaywall. '' without UNPAYWALL_EMAIL."""
    email = os.environ.get("UNPAYWALL_EMAIL")
    if not email or not doi:
        return ""
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi.strip())
    try:
        r = net.get(f"https://api.unpaywall.org/v2/{quote(doi, safe='/')}", params={"email": email}).json()
        loc = r.get("best_oa_location") or {}
        return _s(loc.get("url_for_pdf")) or _s(loc.get("url"))
    except Exception:
        return ""


_PMC_RE = re.compile(r"PMC\d+", re.I)


def _pmcid(doc: Document) -> str:
    for field in (doc.url, doc.pdf_url):
        m = _PMC_RE.search(field or "")
        if m:
            return m.group(0).upper()
    return ""


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _jats_body_text(root: ET.Element) -> str:
    out: list[str] = []
    skip = {"table-wrap", "fig", "graphic", "supplementary-material", "label"}

    def walk(el: ET.Element) -> None:
        for ch in el:
            t = _local(ch.tag)
            if t in skip:
                continue
            if t in ("title", "p"):
                txt = " ".join("".join(ch.itertext()).split())
                if txt:
                    out.append(txt)
            else:
                walk(ch)

    body = next((e for e in root.iter() if _local(e.tag) == "body"), None)
    if body is not None:
        walk(body)
    return "\n\n".join(out)


def europepmc_fulltext(doc: Document) -> str:
    pmc = _pmcid(doc)
    if not pmc:
        return ""
    try:
        r = net.get(f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmc}/fullTextXML")
        return _jats_body_text(ET.fromstring(r.content))
    except Exception:
        return ""


_ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf)/([^?#]+?)(?:\.pdf)?(?:[?#].*)?$", re.I)


def _arxiv_id(url: str) -> str:
    m = _ARXIV_RE.search(url or "")
    return re.sub(r"v\d+$", "", m.group(1)) if m else ""


def arxiv_license(arxiv_id: str) -> str:
    arxiv_id = re.sub(r"v\d+$", "", arxiv_id.strip())
    if not arxiv_id:
        return ""
    try:
        r = net.get("https://export.arxiv.org/oai2", params={
            "verb": "GetRecord", "identifier": f"oai:arXiv.org:{arxiv_id}", "metadataPrefix": "arXiv"})
        for e in ET.fromstring(r.content).iter():
            if _local(e.tag) == "license" and (e.text or "").strip():
                return e.text.strip()
    except Exception:
        pass
    return ""


def enrich(doc: Document) -> Document:
    """Fill in a missing license / PDF URL / full text where possible. Never raises."""
    try:
        aid = _arxiv_id(doc.url)
        if aid and not doc.license:
            doc.license = arxiv_license(aid)
    except Exception:
        pass
    try:
        if not doc.pdf_url:
            doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doc.url or "") if "doi.org/" in (doc.url or "") else ""
            if doi:
                doc.pdf_url = resolve_oa_pdf(doi)
    except Exception:
        pass
    try:
        if doc.source == "europepmc" and not doc.text and _pmcid(doc):
            doc.text = europepmc_fulltext(doc)
    except Exception:
        pass
    return doc


# ---------------------------------------------------------------- preprint / metadata sources

def _make_rxiv(server: str) -> Source:
    """bioRxiv / medRxiv. The details API is date-range based, so scan 30-day windows (newest first) over the
    last 3 years, filter client-side, and make at most RXIV_MAX_CALLS requests."""

    def fn(query: str, limit: int) -> Iterator[Document]:
        terms = [t for t in re.findall(r"\w+", query.lower()) if t]
        end = date.today()
        floor = end - timedelta(days=3 * 365)
        got = calls = 0
        while got < limit and calls < RXIV_MAX_CALLS and end >= floor:
            start = max(floor, end - timedelta(days=29))
            r = net.get(f"https://api.biorxiv.org/details/{server}/{start}/{end}/0/json").json()
            calls += 1
            end = start - timedelta(days=1)
            for p in r.get("collection") or []:
                hay = f"{_s(p.get('title'))} {_s(p.get('abstract'))}".lower()
                if not all(t in hay for t in terms):
                    continue
                doi = _s(p.get("doi"))
                if not doi:
                    continue
                base = f"https://www.{server}.org/content/{doi}v{_s(p.get('version')) or '1'}"
                yield Document(
                    url=base, title=" ".join(_s(p.get("title")).split()), source=server,
                    summary=" ".join(_s(p.get("abstract")).split()),
                    authors=[a.strip() for a in _s(p.get("authors")).split(";") if a.strip()][:20],
                    published=_s(p.get("date")), categories=[_s(p.get("category"))] if p.get("category") else [],
                    license=_s(p.get("license")), pdf_url=base + ".full.pdf", kind="paper")
                got += 1
                if got >= limit:
                    return

    fn.__name__ = server
    return fn


RXIV_MAX_CALLS = 12
biorxiv = _make_rxiv("biorxiv")
medrxiv = _make_rxiv("medrxiv")


def _hal_s(v) -> str:
    return _s(_first(v) if isinstance(v, list) else v)


def hal(query: str, limit: int) -> Iterator[Document]:
    got = 0
    while got < limit:
        n = min(100, limit - got)
        r = net.get("https://api.archives-ouvertes.fr/search/", params={
            "q": query, "wt": "json", "rows": n, "start": got,
            "fl": "title_s,abstract_s,authFullName_s,uri_s,producedDate_s,licence_s,fileMain_s,keyword_s,label_s"}).json()
        docs = (r.get("response") or {}).get("docs") or []
        for d in docs:
            yield Document(
                url=_hal_s(d.get("uri_s")), title=_hal_s(d.get("title_s")), source="hal",
                summary=_hal_s(d.get("abstract_s")), authors=[a for a in (d.get("authFullName_s") or []) if isinstance(a, str)][:20],
                published=_hal_s(d.get("producedDate_s")), categories=[k for k in (d.get("keyword_s") or []) if isinstance(k, str)][:6],
                license=_hal_s(d.get("licence_s")), pdf_url=_hal_s(d.get("fileMain_s")), kind="paper")
        got += len(docs)
        if len(docs) < n:
            return


def dblp(query: str, limit: int) -> Iterator[Document]:
    """DBLP computer-science bibliography: metadata only (no abstract)."""
    got = 0
    while got < limit:
        n = min(1000, limit - got)
        resp = net.get("https://dblp.org/search/publ/api", params={"q": query, "format": "json", "h": n, "f": got})
        if "json" not in resp.headers.get("content-type", ""):
            # DBLP sometimes answers with an anti-bot challenge page; we never try to get around those
            raise RuntimeError(f"DBLP returned an HTML page (HTTP {resp.status_code}, likely its bot check) "
                               "instead of JSON; try again later")
        r = resp.json()
        hits = ((r.get("result") or {}).get("hits") or {}).get("hit") or []
        for h in hits:
            i = h.get("info") or {}
            au = (i.get("authors") or {}).get("author") or []
            au = [au] if isinstance(au, dict) else au
            ee = i.get("ee")
            ee = _first(ee) if isinstance(ee, list) else ee
            venue = i.get("venue")
            venue = ", ".join(venue) if isinstance(venue, list) else _s(venue)
            yield Document(
                url=_s(ee) or _s(i.get("url")), title=_s(i.get("title")).rstrip("."), source="dblp",
                authors=[a.get("text", "") for a in au if isinstance(a, dict)][:20],
                published=_s(i.get("year")), categories=[venue] if venue else [], kind="paper")
        got += len(hits)
        if len(hits) < n:
            return


# ---------------------------------------------------------------- full-text chain

def arxiv_html_text(arxiv_id: str) -> str:
    """Full text from arXiv's HTML rendering (ar5iv fallback). '' if unavailable or too short (<500 chars)."""
    arxiv_id = (arxiv_id or "").strip()
    if not arxiv_id:
        return ""
    for base in ("https://arxiv.org/html/", "https://ar5iv.labs.arxiv.org/html/"):
        try:
            r = net.get(base + arxiv_id, max_bytes=20 * 1024 * 1024)
            try:
                from . import extract

                text = extract.html_to_text(r.text)[1]
            except (ImportError, AttributeError):
                text = net.html_to_text(r.text)[1]
        except Exception:
            continue
        if len(text or "") >= 500:
            return text
    return ""


def _doi_of(doc: Document) -> str:
    m = re.search(r"doi\.org/(10\..+)$", doc.url or "", re.I)
    return m.group(1) if m else ""


FULLTEXT_MIN = 1500


def resolve_fulltext(doc: Document) -> str:
    """First full text (>= 1500 chars) from: arXiv HTML > doc.pdf_url > Unpaywall OA PDF > Europe PMC. Never raises."""
    seen: set[str] = set()

    def pdf(url: str) -> str:
        if not url or url in seen:
            return ""
        seen.add(url)
        return net.fetch_text(url)

    steps = [
        lambda: arxiv_html_text(_arxiv_id(doc.url) or _arxiv_id(doc.pdf_url)),
        lambda: pdf(doc.pdf_url),
        lambda: pdf(resolve_oa_pdf(_doi_of(doc))) if _doi_of(doc) else "",
        lambda: europepmc_fulltext(doc),
    ]
    for step in steps:
        try:
            text = step()
        except Exception:
            continue
        if isinstance(text, str) and len(text) >= FULLTEXT_MIN:
            return text
    return ""


# ---------------------------------------------------------------- citation graph / recommendations

def _openalex_work(doc: Document) -> dict | None:
    """The OpenAlex work for a doc (by openalex id, DOI or arXiv DOI), or None."""
    url = doc.url or ""
    m = re.search(r"openalex\.org/(?:works/)?(W\d+)", url, re.I) or re.fullmatch(r"(W\d+)", url.strip())
    if m:
        key = m.group(1)
    else:
        doi = _doi_of(doc)
        aid = _arxiv_id(url) or _arxiv_id(doc.pdf_url)
        if not doi and aid:
            doi = f"10.48550/arXiv.{aid}"
        if not doi:
            return None
        key = "doi:" + doi
    return net.get(f"https://api.openalex.org/works/{quote(key, safe=':/.')}").json()


def references(doc: Document, limit: int = 25) -> list[Document]:
    """Works cited by `doc` (OpenAlex referenced_works). [] on any failure."""
    try:
        w = _openalex_work(doc) or {}
        ids = [i.rsplit("/", 1)[-1] for i in (w.get("referenced_works") or []) if isinstance(i, str)][:limit]
        out: list[Document] = []
        for k in range(0, len(ids), 50):
            chunk = ids[k:k + 50]
            r = net.get("https://api.openalex.org/works", params={
                "filter": "openalex_id:" + "|".join(chunk), "per-page": len(chunk)}).json()
            out += [_openalex_doc(x) for x in r.get("results") or []]
        return out[:limit]
    except Exception:
        return []


def cited_by(doc: Document, limit: int = 25) -> list[Document]:
    """Works citing `doc`, most cited first (OpenAlex filter=cites). [] on any failure."""
    try:
        w = _openalex_work(doc) or {}
        wid = _s(w.get("id")).rsplit("/", 1)[-1]
        if not wid:
            return []
        r = net.get("https://api.openalex.org/works", params={
            "filter": f"cites:{wid}", "sort": "cited_by_count:desc", "per-page": min(100, max(1, limit))}).json()
        return [_openalex_doc(x) for x in (r.get("results") or [])][:limit]
    except Exception:
        return []


def s2_recommendations(doc: Document, limit: int = 20) -> list[Document]:
    """Semantic Scholar recommended papers for `doc`. [] on any failure."""
    try:
        aid = _arxiv_id(doc.url) or _arxiv_id(doc.pdf_url)
        doi = _doi_of(doc)
        pid = f"ARXIV:{aid}" if aid else (f"DOI:{doi}" if doi else "")
        if not pid:
            return []
        headers = {"x-api-key": os.environ["S2_API_KEY"]} if os.environ.get("S2_API_KEY") else None
        r = net.get(f"https://api.semanticscholar.org/recommendations/v1/papers/forpaper/{quote(pid, safe=':/.')}",
                    headers=headers, params={"limit": limit, "fields": _S2_FIELDS}).json()
        return [_s2_doc(p) for p in (r.get("recommendedPapers") or [])][:limit]
    except Exception:
        return []


SOURCES: dict[str, Source] = {
    "arxiv": arxiv,
    "openalex": openalex,
    "semanticscholar": semanticscholar,
    "europepmc": europepmc,
    "openreview": openreview,
    "crossref": crossref,
    "wikipedia": wikipedia,
    "doaj": doaj,
    "zenodo": zenodo,
    "internetarchive": internetarchive,
    "gutenberg": gutenberg,
    "biorxiv": biorxiv,
    "medrxiv": medrxiv,
    "hal": hal,
    "dblp": dblp,
}

SOURCE_INFO: dict[str, SourceInfo] = {
    "arxiv": SourceInfo("arXiv preprints (CS, math, physics...)", None, "", None, "paper"),
    "openalex": SourceInfo("OpenAlex works with citations and licenses", None, "", None, "paper"),
    "semanticscholar": SourceInfo("Semantic Scholar paper search (key optional)", None, "", None, "paper"),
    "europepmc": SourceInfo("Europe PMC biomedical literature", None, "", None, "paper"),
    "openreview": SourceInfo("OpenReview ML conference submissions", None, "", None, "paper"),
    "crossref": SourceInfo("Crossref DOI metadata (CROSSREF_MAILTO optional)", None, "", None, "paper"),
    "wikipedia": SourceInfo("English Wikipedia full articles", None, "CC BY-SA 4.0", True, "page"),
    "doaj": SourceInfo("Directory of Open Access Journals", None, "", None, "paper"),
    "zenodo": SourceInfo("Zenodo research outputs", None, "", None, "paper"),
    "internetarchive": SourceInfo("Internet Archive open-license texts", None, "", True, "book"),
    "gutenberg": SourceInfo("Project Gutenberg public-domain books", None, "public domain", True, "book"),
    "biorxiv": SourceInfo("bioRxiv preprints (recent ~12 windows, client-side filter)", None, "", None, "paper"),
    "medrxiv": SourceInfo("medRxiv preprints (recent ~12 windows, client-side filter)", None, "", None, "paper"),
    "hal": SourceInfo("HAL open archive (French research output)", None, "", None, "paper"),
    "dblp": SourceInfo("DBLP computer-science bibliography (metadata only)", None, "", None, "paper"),
}
