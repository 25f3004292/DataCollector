from __future__ import annotations

import httpx
import pytest

from infocollector import papers
from infocollector.models import Document


@pytest.fixture(autouse=True)
def _reset_breakers():
    from infocollector import net

    net.reset_breakers()
    yield
    net.reset_breakers()


def run(name, n=5):
    return list(papers.SOURCES[name]("q", n))


def test_registry_and_info():
    assert set(papers.SOURCES) == set(papers.SOURCE_INFO)
    for k in ("crossref", "wikipedia", "doaj", "zenodo", "internetarchive", "gutenberg"):
        assert k in papers.SOURCES
    assert papers.SOURCE_INFO["gutenberg"].default_license == "public domain"
    assert papers.SOURCE_INFO["wikipedia"].kind == "page"


def test_crossref(home, mock_http, monkeypatch):
    monkeypatch.setenv("CROSSREF_MAILTO", "me@example.com")
    seen = []

    def h(req):
        seen.append(req.url.params)
        return httpx.Response(200, json={"message": {"next-cursor": "c2", "items": [
            {"DOI": "10.1/x", "URL": "http://dx.doi.org/10.1/x", "title": ["Hello"],
             "abstract": "<jats:p>Abstract text <jats:italic>here</jats:italic></jats:p>",
             "author": [{"given": "A", "family": "B"}], "issued": {"date-parts": [[2020, 3]]},
             "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/"}],
             "link": [{"URL": "https://x/p.pdf", "content-type": "application/pdf"}],
             "is-referenced-by-count": 4, "subject": ["Math"]},
            "garbage",
            {"title": None}]}})

    mock_http(h)
    docs = run("crossref", 1)
    assert seen[0]["mailto"] == "me@example.com" and seen[0]["filter"] == "has-abstract:true"
    d = docs[0]
    assert d.title == "Hello" and d.summary == "Abstract text here" and d.authors == ["A B"]
    assert d.published == "2020-03" and d.license.endswith("by/4.0/") and d.pdf_url == "https://x/p.pdf"
    assert d.citations == 4 and d.source == "crossref"


def test_wikipedia_requires_contact(home, mock_http, monkeypatch):
    for k in ("INFOCOLLECTOR_CONTACT", "UNPAYWALL_EMAIL", "CROSSREF_MAILTO"):
        monkeypatch.delenv(k, raising=False)
    mock_http(lambda req: httpx.Response(200, json={}))
    with pytest.raises(RuntimeError, match="INFOCOLLECTOR_CONTACT"):
        run("wikipedia")


def test_wikipedia(home, mock_http, monkeypatch):
    monkeypatch.setenv("INFOCOLLECTOR_CONTACT", "me@example.com")

    def h(req):
        assert "me@example.com" in req.headers["user-agent"]
        p = req.url.params
        if p.get("list") == "search":
            return httpx.Response(200, json={"query": {"search": [{"pageid": 7, "title": "Foo"}]}})
        return httpx.Response(200, json={"query": {"pages": [{
            "pageid": 7, "title": "Foo", "extract": "Intro para.\n\nSecond para.",
            "canonicalurl": "https://en.wikipedia.org/wiki/Foo"}]}})

    mock_http(h)
    (d,) = run("wikipedia")
    assert d.kind == "page" and d.license == "CC BY-SA 4.0" and d.url.endswith("/wiki/Foo")
    assert d.text.endswith("Second para.") and d.summary == "Intro para."


def test_doaj(home, mock_http):
    mock_http(lambda r: httpx.Response(200, json={"results": [
        {"id": "abc", "bibjson": {"title": "T", "abstract": "<p>Abs</p>", "year": "2021", "month": "5",
                                  "author": [{"name": "Z"}], "keywords": ["k"],
                                  "identifier": [{"type": "doi", "id": "10.2/y"}],
                                  "link": [{"type": "fulltext", "url": "https://f/x.pdf"}],
                                  "journal": {"license": [{"type": "CC BY", "url": "u"}]}}},
        {"bibjson": None}]}))
    (d,) = run("doaj")
    assert d.license == "CC BY" and d.url == "https://doi.org/10.2/y" and d.published == "2021-05"
    assert d.summary == "Abs" and d.pdf_url == "https://f/x.pdf"


def test_zenodo(home, mock_http):
    mock_http(lambda r: httpx.Response(200, json={"hits": {"hits": [
        {"doi": "10.5281/z", "links": {"self_html": "https://zenodo.org/records/1"},
         "metadata": {"title": "Z", "description": "<p>Desc</p>", "creators": [{"name": "Q"}],
                      "publication_date": "2022-01-02", "license": {"id": "cc-by-4.0"}},
         "files": [{"key": "a.txt", "links": {"self": "https://z/a.txt"}},
                   {"key": "paper.PDF", "links": {"self": "https://z/paper.pdf"}}]}]}}))
    (d,) = run("zenodo")
    assert d.license == "cc-by-4.0" and d.pdf_url == "https://z/paper.pdf" and d.summary == "Desc"
    assert d.url == "https://zenodo.org/records/1"


def test_internetarchive_only_open(home, mock_http):
    mock_http(lambda r: httpx.Response(200, json={"response": {"docs": [
        {"identifier": "a", "title": "A", "licenseurl": "https://creativecommons.org/licenses/by/4.0/",
         "creator": "Me", "date": "1999-01-01T00:00:00Z"},
        {"identifier": "b", "title": "B", "rights": "Public domain in the USA"},
        {"identifier": "c", "title": "C", "rights": "All rights reserved"}]}}))
    docs = run("internetarchive", 100)
    assert [d.url.rsplit("/", 1)[1] for d in docs] == ["a", "b"]
    assert docs[0].license.startswith("https://creativecommons") and docs[1].license == "public domain"
    assert docs[0].authors == ["Me"] and docs[0].published == "1999-01-01"


def test_gutenberg(home, mock_http):
    mock_http(lambda r: httpx.Response(200, json={"next": None, "results": [
        {"id": 11, "title": "Alice", "authors": [{"name": "Carroll, Lewis"}], "subjects": ["Fantasy"],
         "bookshelves": ["Children"], "formats": {
             "text/html": "https://g/11.html", "text/plain; charset=us-ascii": "https://g/11.txt",
             "text/plain; charset=utf-8": "https://g/11-0.txt"}}]}))
    (d,) = run("gutenberg")
    assert d.kind == "book" and d.license == "public domain" and d.pdf_url == "https://g/11-0.txt"
    assert d.url == "https://www.gutenberg.org/ebooks/11" and "Fantasy" in d.summary


def test_resolve_oa_pdf(home, mock_http, monkeypatch):
    monkeypatch.delenv("UNPAYWALL_EMAIL", raising=False)
    mock_http(lambda r: pytest.fail("no network without email"))
    assert papers.resolve_oa_pdf("10.1/x") == ""
    monkeypatch.setenv("UNPAYWALL_EMAIL", "a@b.c")
    mock_http(lambda r: httpx.Response(200, json={"best_oa_location": {"url_for_pdf": "https://oa/p.pdf"}}))
    assert papers.resolve_oa_pdf("https://doi.org/10.1/x") == "https://oa/p.pdf"
    mock_http(lambda r: httpx.Response(404))
    assert papers.resolve_oa_pdf("10.1/none") == ""


JATS = """<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><abstract><p>skip</p></abstract></front>
<body><sec><title>Intro</title><p>First <italic>para</italic>.</p><fig><p>caption</p></fig>
<sec><title>Sub</title><p>Nested.</p></sec></sec></body></article>"""


def test_europepmc_fulltext(home, mock_http):
    urls = []
    mock_http(lambda r: (urls.append(str(r.url)), httpx.Response(200, text=JATS))[1])
    d = Document(url="https://europepmc.org/article/PMC/PMC123", title="t", source="europepmc")
    assert papers.europepmc_fulltext(d) == "Intro\n\nFirst para.\n\nSub\n\nNested."
    assert urls[0].endswith("/PMC123/fullTextXML")
    assert papers.europepmc_fulltext(Document(url="https://doi.org/10.1/x", title="t", source="europepmc")) == ""
    mock_http(lambda r: httpx.Response(404))
    d2 = Document(url="https://x", pdf_url="https://europepmc.org/articles/PMC9?pdf=render", title="t", source="europepmc")
    assert papers.europepmc_fulltext(d2) == ""


OAI = """<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><GetRecord><record><metadata>
<arXiv xmlns="http://arxiv.org/OAI/arXiv/"><id>2101.00001</id>
<license>http://creativecommons.org/licenses/by/4.0/</license></arXiv></metadata></record></GetRecord></OAI-PMH>"""


def test_arxiv_license(home, mock_http):
    seen = []
    mock_http(lambda r: (seen.append(r.url.params["identifier"]), httpx.Response(200, text=OAI))[1])
    assert papers.arxiv_license("2101.00001v2") == "http://creativecommons.org/licenses/by/4.0/"
    assert seen == ["oai:arXiv.org:2101.00001"]
    mock_http(lambda r: httpx.Response(500))
    assert papers.arxiv_license("9999.9999") == ""


def test_enrich(home, mock_http, monkeypatch):
    monkeypatch.setenv("UNPAYWALL_EMAIL", "a@b.c")

    def h(req):
        host = req.url.host
        if host == "export.arxiv.org":
            return httpx.Response(200, text=OAI)
        if host == "api.unpaywall.org":
            return httpx.Response(200, json={"best_oa_location": {"url_for_pdf": "https://oa/p.pdf"}})
        if "fullTextXML" in req.url.path:
            return httpx.Response(200, text=JATS)
        return httpx.Response(404)

    mock_http(h)
    a = papers.enrich(Document(url="https://arxiv.org/abs/2101.00001v1", title="t", source="arxiv"))
    assert a.license.startswith("http://creativecommons")
    b = papers.enrich(Document(url="https://doi.org/10.1/x", title="t", source="crossref"))
    assert b.pdf_url == "https://oa/p.pdf"
    c = papers.enrich(Document(url="https://europepmc.org/article/PMC/PMC5", title="t", source="europepmc"))
    assert "Nested." in c.text
    # never raises
    mock_http(lambda r: httpx.Response(500))
    d = Document(url="https://arxiv.org/abs/1", title="t", source="arxiv")
    assert papers.enrich(d) is d and d.license == ""


# ---------------------------------------------------------------- round 2

def test_new_sources_registered():
    for k in ("biorxiv", "medrxiv", "hal", "dblp"):
        assert k in papers.SOURCES and k in papers.SOURCE_INFO
    assert set(papers.SOURCES) == set(papers.SOURCE_INFO)


LONG = "word " * 400


def test_arxiv_html_text(home, mock_http):
    seen = []

    def h(req):
        seen.append(str(req.url))
        return httpx.Response(200, text=f"<html><body><main><p>{LONG}</p></main></body></html>")

    mock_http(h)
    assert "word word" in papers.arxiv_html_text("2101.00001")
    assert seen == ["https://arxiv.org/html/2101.00001"]


def test_arxiv_html_text_fallback_and_short(home, mock_http):
    seen = []

    def h(req):
        seen.append(req.url.host)
        if req.url.host == "arxiv.org":
            return httpx.Response(404)
        return httpx.Response(200, text=f"<html><body><p>{LONG}</p></body></html>")

    mock_http(h)
    assert papers.arxiv_html_text("2101.00002")
    assert seen == ["arxiv.org", "ar5iv.labs.arxiv.org"]
    mock_http(lambda r: httpx.Response(200, text="<html><body><p>tiny</p></body></html>"))
    assert papers.arxiv_html_text("2101.00003") == ""
    mock_http(lambda r: httpx.Response(404))
    assert papers.arxiv_html_text("2101.00004") == ""
    assert papers.arxiv_html_text("") == ""


def test_resolve_fulltext_chain_order(monkeypatch):
    calls = []
    big = "x" * 2000
    d = Document(url="https://doi.org/10.1/x", title="t", source="crossref", pdf_url="https://p/a.pdf")
    monkeypatch.setattr(papers, "_arxiv_id", lambda u: "2101.1")
    monkeypatch.setattr(papers, "arxiv_html_text", lambda i: (calls.append("html"), "short")[1])
    monkeypatch.setattr(papers.net, "fetch_text", lambda u: (calls.append("pdf:" + u), "tiny")[1])
    monkeypatch.setattr(papers, "resolve_oa_pdf", lambda doi: (calls.append("oa"), "https://oa/p.pdf")[1])
    monkeypatch.setattr(papers, "europepmc_fulltext", lambda doc: (calls.append("pmc"), big)[1])
    assert papers.resolve_fulltext(d) == big
    assert calls == ["html", "pdf:https://p/a.pdf", "oa", "pdf:https://oa/p.pdf", "pmc"]


def test_resolve_fulltext_stops_early_and_never_raises(monkeypatch):
    big = "y" * 1600
    d = Document(url="https://example.org/p", title="t", source="x", pdf_url="https://p/a.pdf")
    calls = []
    monkeypatch.setattr(papers.net, "fetch_text", lambda u: (calls.append(u), big)[1])
    monkeypatch.setattr(papers, "europepmc_fulltext", lambda doc: pytest.fail("not reached"))
    assert papers.resolve_fulltext(d) == big and calls == ["https://p/a.pdf"]

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(papers.net, "fetch_text", boom)
    monkeypatch.setattr(papers, "europepmc_fulltext", boom)
    assert papers.resolve_fulltext(d) == ""


def test_biorxiv(home, mock_http):
    calls = []

    def h(req):
        calls.append(str(req.url))
        return httpx.Response(200, json={"messages": [{"status": "ok"}], "collection": [
            {"doi": "10.1101/2024.01.01.1", "title": "CRISPR base editing", "abstract": "We edit genes.",
             "authors": "Doe, J.; Roe, R.", "date": "2024-01-02", "category": "genomics", "version": "2",
             "license": "cc_by"},
            {"doi": "10.1101/2024.01.01.2", "title": "Unrelated", "abstract": "nothing", "version": "1"}]})

    mock_http(h)
    docs = list(papers.SOURCES["biorxiv"]("crispr editing", 2))
    assert len(docs) == 2 and all(d.title == "CRISPR base editing" for d in docs)
    d = docs[0]
    assert d.source == "biorxiv" and d.license == "cc_by" and d.authors == ["Doe, J.", "Roe, R."]
    assert d.url == "https://www.biorxiv.org/content/10.1101/2024.01.01.1v2" and d.pdf_url.endswith(".full.pdf")
    assert len(calls) == 2 and "/details/biorxiv/" in calls[0]


def test_medrxiv_bounded_calls(home, mock_http):
    calls = []
    mock_http(lambda r: (calls.append(1), httpx.Response(200, json={"collection": []}))[1])
    assert list(papers.SOURCES["medrxiv"]("anything", 5)) == []
    assert len(calls) == papers.RXIV_MAX_CALLS <= 12


def test_hal(home, mock_http):
    seen = []

    def h(req):
        seen.append(req.url.params)
        return httpx.Response(200, json={"response": {"docs": [
            {"title_s": ["Titre"], "abstract_s": ["Resume"], "authFullName_s": ["A B"],
             "uri_s": "https://hal.science/hal-1", "producedDate_s": "2020-05-01",
             "licence_s": "http://creativecommons.org/licenses/by/4.0/", "fileMain_s": "https://hal/f.pdf"}]}})

    mock_http(h)
    (d,) = run("hal")
    assert d.source == "hal" and d.title == "Titre" and d.summary == "Resume" and d.pdf_url == "https://hal/f.pdf"
    assert d.license.endswith("by/4.0/") and d.url == "https://hal.science/hal-1"
    assert seen[0]["wt"] == "json" and "title_s" in seen[0]["fl"]


def test_dblp(home, mock_http):
    mock_http(lambda r: httpx.Response(200, json={"result": {"hits": {"hit": [
        {"info": {"title": "Attention.", "authors": {"author": [{"text": "A"}, {"text": "B"}]},
                  "venue": "NeurIPS", "year": "2017", "ee": "https://doi.org/10.1/att", "url": "https://dblp.org/rec/x"}},
        {"info": {"title": "Solo", "authors": {"author": {"text": "C"}}, "venue": ["V1", "V2"],
                  "year": "2020", "url": "https://dblp.org/rec/y"}}]}}}))
    a, b = run("dblp")
    assert a.title == "Attention" and a.url == "https://doi.org/10.1/att" and a.authors == ["A", "B"]
    assert a.categories == ["NeurIPS"] and a.published == "2017" and a.source == "dblp"
    assert b.url == "https://dblp.org/rec/y" and b.authors == ["C"] and b.categories == ["V1, V2"]


def test_openalex_oa_locations(home, mock_http):
    mock_http(lambda r: httpx.Response(200, json={"meta": {"next_cursor": None}, "results": [
        {"id": "https://openalex.org/W1", "display_name": "A", "best_oa_location": {"pdf_url": None, "license": "cc-by"},
         "locations": [{"is_oa": False, "pdf_url": "https://x/closed.pdf"}, {"is_oa": True, "pdf_url": "https://x/oa.pdf"}]},
        {"id": "https://openalex.org/W2", "display_name": "B", "open_access": {"oa_url": "https://x/landing"}},
        {"id": "https://openalex.org/W3", "display_name": "C", "best_oa_location": {"pdf_url": "https://x/best.pdf"},
         "locations": [{"is_oa": True, "pdf_url": "https://x/other.pdf"}]}]}))
    a, b, c = run("openalex", 10)
    assert a.pdf_url == "https://x/oa.pdf" and a.license == "cc-by"
    assert b.pdf_url == "https://x/landing"
    assert c.pdf_url == "https://x/best.pdf"


def _oa_work(i, title="T"):
    return {"id": f"https://openalex.org/W{i}", "display_name": title, "cited_by_count": i,
            "abstract_inverted_index": {"hello": [0], "world": [1]}, "doi": f"https://doi.org/10.1/{i}"}


def test_references_and_cited_by(home, mock_http):
    seen = []

    def h(req):
        seen.append((req.url.path, dict(req.url.params)))
        p = req.url.params
        if req.url.path.startswith("/works/"):
            return httpx.Response(200, json={"id": "https://openalex.org/W99", "referenced_works": [
                "https://openalex.org/W1", "https://openalex.org/W2"]})
        if p.get("filter", "").startswith("openalex_id:"):
            return httpx.Response(200, json={"results": [_oa_work(1), _oa_work(2)]})
        if p.get("filter") == "cites:W99":
            return httpx.Response(200, json={"results": [_oa_work(5), _oa_work(4)]})
        return httpx.Response(404)

    mock_http(h)
    d = Document(url="https://arxiv.org/abs/2101.00001v2", title="t", source="arxiv")
    refs = papers.references(d, limit=5)
    assert [r.citations for r in refs] == [1, 2] and refs[0].summary == "hello world"
    assert seen[0][0] == "/works/doi:10.48550/arXiv.2101.00001"
    assert seen[1][1]["filter"] == "openalex_id:W1|W2"
    cites = papers.cited_by(d)
    assert [c.citations for c in cites] == [5, 4]
    assert seen[-1][1]["sort"] == "cited_by_count:desc"


def test_citation_graph_resolves_ids_and_fails_soft(home, mock_http):
    seen = []
    mock_http(lambda r: (seen.append(r.url.path), httpx.Response(200, json={"results": [_oa_work(3)]}))[1])
    d = Document(url="https://openalex.org/W77", title="t", source="openalex")
    assert papers.cited_by(d) == []  # canned work payload has no id
    assert seen[0] == "/works/W77"
    d2 = Document(url="https://doi.org/10.5/abc", title="t", source="crossref")
    papers.references(d2)
    assert seen[-1] == "/works/doi:10.5/abc"
    mock_http(lambda r: httpx.Response(500))
    assert papers.references(d, 3) == [] and papers.cited_by(d, 3) == []
    assert papers.references(Document(url="https://example.org/x", title="t", source="x")) == []


def test_s2_recommendations(home, mock_http):
    seen = []

    def h(req):
        seen.append((req.url.path, dict(req.url.params)))
        return httpx.Response(200, json={"recommendedPapers": [
            {"title": "R1", "abstract": "a", "externalIds": {"ArXiv": "2002.00001"}, "citationCount": 3,
             "authors": [{"name": "Z"}], "year": 2020}]})

    mock_http(h)
    d = Document(url="https://arxiv.org/abs/2101.00001v1", title="t", source="arxiv")
    (r,) = papers.s2_recommendations(d, limit=7)
    assert r.url == "https://arxiv.org/abs/2002.00001" and r.citations == 3 and r.source == "semanticscholar"
    assert seen[0][0].endswith("/papers/forpaper/ARXIV:2101.00001") and seen[0][1]["limit"] == "7"
    papers.s2_recommendations(Document(url="https://doi.org/10.1/z", title="t", source="x"))
    assert seen[1][0].endswith("/forpaper/DOI:10.1/z")
    assert papers.s2_recommendations(Document(url="https://example.org", title="t", source="x")) == []
    mock_http(lambda r: httpx.Response(500))
    assert papers.s2_recommendations(d) == []
