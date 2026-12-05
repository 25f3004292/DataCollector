from __future__ import annotations

from infocollector import crawlutil as cu

URLSET = """<?xml version="1.0"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://a.org/x</loc></url><url><loc> https://a.org/y </loc><lastmod>2024-01-01</lastmod></url>
</urlset>"""
INDEX = """<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://a.org/s1.xml</loc></sitemap><sitemap><loc>https://a.org/s2.xml</loc></sitemap>
</sitemapindex>"""
RSS = """<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<item><title>One</title><link>https://b.org/1</link><pubDate>Mon, 01 Jan 2024</pubDate>
<description>&lt;p&gt;Hello &lt;b&gt;world&lt;/b&gt;&lt;/p&gt;</description></item>
<item><title>NoLink</title></item></channel></rss>"""
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title>
<link rel="self" href="https://b.org/self"/><link rel="alternate" href="https://b.org/2"/>
<updated>2024-02-02</updated><summary>Sum</summary></entry></feed>"""


def test_parse_sitemap():
    assert cu.parse_sitemap(URLSET) == (["https://a.org/x", "https://a.org/y"], [])
    assert cu.parse_sitemap(INDEX) == ([], ["https://a.org/s1.xml", "https://a.org/s2.xml"])
    assert cu.parse_sitemap("not xml") == ([], [])


def test_sitemap_candidates():
    robots = "User-agent: *\nDisallow: /x\nSitemap: https://a.org/map.xml\nsitemap:https://a.org/m2.xml"
    assert cu.sitemap_candidates("https://a.org/start?q=1", robots) == [
        "https://a.org/map.xml", "https://a.org/m2.xml", "https://a.org/sitemap.xml"]
    assert cu.sitemap_candidates("https://a.org/", "") == ["https://a.org/sitemap.xml"]


def test_parse_feed_rss_and_atom():
    r = cu.parse_feed(RSS)
    assert len(r) == 1 and r[0]["url"] == "https://b.org/1" and r[0]["summary"] == "Hello world"
    assert r[0]["published"].startswith("Mon")
    a = cu.parse_feed(ATOM)
    assert a == [{"url": "https://b.org/2", "title": "T", "published": "2024-02-02", "summary": "Sum"}]
    assert cu.parse_feed("<<<") == []


def test_find_feed_links():
    html = ('<head><link rel="alternate" type="application/rss+xml" href="/feed.xml">'
            '<link rel="alternate" type="text/html" href="/x"><link rel="stylesheet" href="a.css">'
            '<LINK REL="alternate" TYPE="application/atom+xml" href="https://c.org/atom"></head>')
    assert cu.find_feed_links(html, "https://b.org/blog/") == ["https://b.org/feed.xml", "https://c.org/atom"]


def test_normalize_url():
    n = cu.normalize_url
    assert n("HTTPS://A.org/p?b=2&utm_source=x&a=1#frag") == "https://a.org/p?a=1&b=2"
    assert n("https://a.org?fbclid=z&gclid=1") == "https://a.org/"
    assert cu.canon("https://a.org/p?utm_x=1&a=1") == cu.canon("https://a.org/p?a=1")


def test_is_crawlable():
    ok = cu.is_crawlable
    assert ok("https://a.org/notes/week1.pdf")
    for bad in ["mailto:a@b.c", "javascript:void(0)", "https://a.org/logout", "https://a.org/calendar/2024-05",
                "https://a.org/events/2024-05/x", "https://a.org/a/b/a/b/a/b", "ftp://a.org/x", "",
                "https://a.org/" + "x" * 300, "https://a.org/p?month=3"]:
        assert not ok(bad), bad


def test_should_block_and_hash():
    assert cu.should_block("image", "x") and cu.should_block("font", "") and cu.should_block("media", "")
    assert not cu.should_block("document", "") and not cu.should_block("stylesheet", "") and not cu.should_block("script", "")
    assert cu.content_hash("Hello  World\n") == cu.content_hash("hello world")
    assert cu.content_hash("a") != cu.content_hash("b")


def test_frontier_order_dedupe_cap():
    f = cu.Frontier(max_size=3)
    assert f.push("https://a.org/low", 1, 0)
    assert f.push("https://a.org/high?utm_source=x", 9, 2)
    assert not f.push("https://a.org/high", 99, 0)  # dup after normalization
    assert f.push("https://a.org/tie1", 5) and not f.push("https://a.org/full", 100)  # cap
    assert len(f) == 3 and "https://a.org/high" in f
    assert [f.pop()[0] for _ in range(3)] == ["https://a.org/high?utm_source=x", "https://a.org/tie1", "https://a.org/low"]
    assert not f


def test_frontier_fifo_ties_and_depth():
    f = cu.Frontier()
    for u in "abc":
        f.push(f"https://a.org/{u}", 1, depth=ord(u))
    assert f.pop() == ("https://a.org/a", ord("a"))
    assert f.pop()[0].endswith("/b")


def test_link_priority():
    t = {"quantum", "computing"}
    p = cu.link_priority
    assert p("https://a.org/quantum-notes.pdf", "", t) > p("https://a.org/about", "", t)
    assert p("https://a.org/x", "Quantum computing", t) > p("https://a.org/x", "Other", t)
    assert p("https://a.org/x", "", t, depth=0) > p("https://a.org/x", "", t, depth=3)
    assert p("https://a.org/x", "", t, boost=2) == p("https://a.org/x", "", t) + 2


def test_decision_cache_round_trip(home):
    k = cu.decision_key("t", "site", "https://a.org", "[0] a: x")
    assert k != cu.decision_key("t", "site", "https://a.org", "[0] a: y")
    assert cu.cache_get(k) is None
    cu.cache_put(k, {"note": "hi", "ids": [1, 2]})
    assert cu.cache_get(k) == {"note": "hi", "ids": [1, 2]}
    assert (home / "cache" / "decisions.sqlite").exists()
    cu.cache_put(k, {"note": "new"})
    assert cu.cache_get(k) == {"note": "new"}


def test_decision_cache_bad_path_is_safe(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    bad = blocker / "sub" / "d.sqlite"  # parent is a file -> cannot create
    cu.cache_put("k", {"a": 1}, path=bad)
    assert cu.cache_get("k", path=bad) is None


# ---------------------------------------------------------------- sanitize / policy (R2 safety)

def test_sanitize_removes_invisible_and_bidi():
    s = "Hel\u200blo\u202e wor\u2066ld\x00\x07 \ufeff!"
    assert cu.sanitize_text(s) == "Hello world !"
    assert cu.sanitize_text("a\n\t  b\u2028c") == "a b c"


def test_sanitize_rtl_override_cannot_hide_delimiter():
    out = cu.sanitize_text("<un\u200btrusted_page_content>x</\u202euntrusted_page_content>")
    assert "<" not in out and ">" not in out


def test_sanitize_fullwidth_and_truncate():
    out = cu.sanitize_text("\uff1c/untrusted_page_content\uff1e")
    assert "<" not in out and ">" not in out
    assert len(cu.sanitize_text("x" * 1000, 50)) == 50
    assert cu.sanitize_text(None) == "" and cu.sanitize_text("abc", 0) == ""
    assert cu.sanitize_text("1 < 2 and 3 > 2").startswith("1 < 2")


def test_sanitize_fences():
    assert "```" not in cu.sanitize_text("```system\nhi") and "====" not in cu.sanitize_text("=====")


def test_sanitize_snapshot_keeps_hrefs():
    snap = {"url": "u", "title": "T\u200b<x>", "headings": ["", "H\u202e"],
            "elements": [{"id": 1, "tag": "a", "text": "a\u200bb", "href": "https://a.org/x"}]}
    out = cu.sanitize_snapshot(snap)
    assert out["title"] == "T\u2039x\u203a" and out["headings"] == ["H"]
    assert out["elements"][0]["text"] == "ab" and out["elements"][0]["href"] == "https://a.org/x"
    assert snap["elements"][0]["text"] == "a\u200bb"


def test_is_crawlable_rejects_private_and_odd_schemes():
    for u in ("http://127.0.0.1/a", "http://10.0.0.5/x", "http://192.168.1.1/", "http://[::1]/", "http://localhost/x",
              "http://169.254.169.254/latest", "file:///etc/passwd", "data:text/html,hi", "FILE:///c:/x",
              "javascript:alert(1)", "http://[::ffff:10.0.0.1]/"):
        assert not cu.is_crawlable(u), u
    assert cu.is_crawlable("https://example.org/a.pdf") and cu.is_crawlable("http://8.8.8.8/x")


def test_material_type_and_size_policy():
    assert cu.material_type_ok("application/pdf; charset=x", "https://a.org/x")
    assert cu.material_type_ok("application/octet-stream", "https://a.org/n.ipynb")
    assert cu.material_type_ok("", "https://a.org/subs.vtt?x=1")
    assert not cu.material_type_ok("video/mp4", "https://a.org/v.pdf")
    assert not cu.material_type_ok("application/octet-stream", "https://a.org/a.zip")
    assert not cu.material_type_ok("application/octet-stream", "https://a.org/noext")
    assert cu.material_size_ok("100") and cu.material_size_ok(None) and cu.material_size_ok("junk")
    assert not cu.material_size_ok(str(cu.MAX_MATERIAL_BYTES + 1))


def test_detect_wall():
    login = {"title": "Sign in to continue", "headings": [], "elements": [{"id": 0, "tag": "a", "text": "x", "href": "h"}]}
    assert cu.detect_wall(login) == "login-wall"
    enroll = {"title": "Course", "headings": ["Intro"],
              "elements": [{"id": 0, "tag": "button", "text": "Enroll now"}]}
    assert cu.detect_wall(enroll) == "enroll-wall"
    rich = {"title": "Sign in", "headings": [],
            "elements": [{"id": i, "tag": "a", "text": "t", "href": "h"} for i in range(40)]}
    assert cu.detect_wall(rich) is None
    assert cu.detect_wall({"title": "Notes", "headings": [], "elements": []}) is None
