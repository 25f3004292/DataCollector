from infocollector.models import Document
from infocollector.normalize import canonical_url, clean_title, normalize_date, normalize_doc


def test_canonical_url_strips_tracking_and_fragment():
    u = canonical_url("HTTP://ArXiv.org/abs/2301.01234/?utm_source=x&fbclid=1&gclid=2&ref=z&a=1#frag")
    assert u == "https://arxiv.org/abs/2301.01234?a=1"


def test_canonical_url_http_kept_for_unknown_hosts_and_path_case():
    assert canonical_url("http://Example.com/Path/") == "http://example.com/Path"


def test_canonical_url_edge():
    assert canonical_url("") == ""
    assert canonical_url("not a url") == "not a url"


def test_canonical_key_compat():
    from infocollector.storage import canonical_key

    a = Document(url="http://arxiv.org/abs/2301.01234?utm_medium=a", title="t", source="s")
    b = Document(url="https://arxiv.org/pdf/2301.01234", title="t", source="s")
    assert canonical_key(a) == canonical_key(b) == "arxiv:2301.01234"


def test_clean_title():
    assert clean_title("  A  <i>Great</i>\n Paper &amp; More ") == "A Great Paper & More"


def test_normalize_date():
    n = normalize_date
    assert n("2023-01-05T10:00:00Z") == "2023-01-05"
    assert n("2023/1/5") == "2023-01-05"
    assert n("20230105") == "2023-01-05"
    assert n("Jan 5, 2023") == "2023-01-05"
    assert n("5 January 2023") == "2023-01-05"
    assert n("2023") == "2023"
    assert n("2023-06") == "2023"
    assert n("2023-13-45") == ""
    assert n("garbage") == ""
    assert n("") == ""


def test_normalize_doc_in_place():
    d = Document(url="https://x.org/a/?utm_x=1", title=" Hello\n  World ", source="s",
                 authors=["A  B", "a b", " ", "C"], published="Mar 3 2020", summary="a\n\nb",
                 categories=[" cs.AI ", ""])
    out = normalize_doc(d)
    assert out is d
    assert d.url == "https://x.org/a" and d.title == "Hello World"
    assert d.authors == ["A B", "C"] and d.published == "2020-03-03"
    assert d.summary == "a b" and d.categories == ["cs.AI"]
