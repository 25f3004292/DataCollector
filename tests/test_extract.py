import io
import json
import zipfile

from infocollector import extract as ex


def make_pdf(pages: list[str]) -> bytes:
    objs = []
    n = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs.append("<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>")
    font_id = 3 + 2 * n
    for i, txt in enumerate(pages):
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R "
                    f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>")
        stream = f"BT /F1 12 Tf 50 700 Td ({txt}) Tj ET" if txt else ""
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = b"%PDF-1.4\n"
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for o in offs:
        out += f"{o:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


LONG = "The quick brown fox jumps over the lazy dog and keeps running far away"


def test_pdf_text():
    t = ex.pdf_to_text(make_pdf([LONG, "Second page has some more words in it for sure"]))
    assert "quick brown fox" in t and "Second page" in t


def test_pdf_max_pages():
    t = ex.pdf_to_text(make_pdf([LONG, "Second page has some more words in it for sure"]), max_pages=1)
    assert "Second" not in t and "quick" in t


def test_pdf_scanned_and_garbage():
    assert ex.pdf_to_text(make_pdf(["", ""])) == ""
    assert ex.pdf_to_text(b"not a pdf") == ""
    assert ex.pdf_to_text(b"") == ""
    assert ex.looks_scanned("", 3) and ex.looks_scanned("abc", 1)
    assert not ex.looks_scanned("x" * 500, 2)


HTML = """<html><head><title> My  Page </title><style>.a{}</style></head><body>
<header><a href="/">Site</a></header>
<nav><a href="/a">A</a><a href="/b">B</a></nav>
<main><h1>Heading</h1><p>First   paragraph with <b>bold</b> text.</p>
<h2>Sub</h2><ul><li>one</li><li>two</li></ul>
<pre>x = 1
y = 2</pre><blockquote>Quoted words</blockquote>
<p>Euler <math><semantics><mi>e</mi><annotation encoding="application/x-tex">e^{i\\pi}</annotation></semantics></math> done.</p>
<p>Plain <math><mi>x</mi><mo>+</mo><mn>1</mn></math> mathml.</p>
<p><img class="latex" alt="a^2+b^2" src="eq.png"> end</p>
<table><tr><th>Name</th><th>Age</th></tr><tr><td>Bob</td><td>5</td></tr></table>
<script>alert(1)</script></main>
<footer>Copyright junk</footer></body></html>"""


def test_html_structure():
    title, text = ex.html_to_text(HTML)
    assert title == "My Page"
    assert "# Heading" in text and "## Sub" in text
    assert "First paragraph with bold text." in text
    assert "- one\n- two" in text
    assert "```\nx = 1\ny = 2\n```" in text
    assert "> Quoted words" in text
    assert "$e^{i\\pi}$" in text
    assert "x+1" in text
    assert "$a^2+b^2$" in text
    assert "Name | Age\nBob | 5" in text
    for junk in ("alert", "Copyright", "Site"):
        assert junk not in text


def test_html_density_selection():
    para = "This is a long informative sentence about the topic at hand, repeated for length. "
    html = (
        "<html><body><div id='side'>"
        + "".join(f"<p><a href='/{i}'>Link number {i} to elsewhere on site</a></p>" for i in range(8))
        + "</div><div id='content'><p>" + para * 3 + "</p><p>" + para * 2 + "</p></div>"
        "<div id='ads'><p>Buy now</p></div></body></html>"
    )
    _, text = ex.html_to_text(html)
    assert "informative sentence" in text
    assert "Link number" not in text and "Buy now" not in text


def test_html_garbage():
    assert ex.html_to_text("") == ("", "")
    assert ex.html_to_text("just text")[1] == "just text"


def test_docx():
    doc = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
           '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Title</w:t></w:r></w:p>'
           '<w:p><w:r><w:t>Hello </w:t></w:r><w:r><w:t>world</w:t></w:r></w:p></w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", doc)
    assert ex.docx_to_text(buf.getvalue()) == "# Title\n\nHello world"
    assert ex.docx_to_text(b"junk") == ""


def make_pptx(order_swapped=False) -> bytes:
    ns = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'

    def slide(t):
        return f"<p:sld xmlns:p='x' {ns}><a:p><a:r><a:t>{t}</a:t></a:r></a:p></p:sld>"

    pres = ("<p:presentation xmlns:p='http://schemas.openxmlformats.org/presentationml/2006/main' "
            "xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'><p:sldIdLst>"
            + ("<p:sldId id='1' r:id='rB'/><p:sldId id='2' r:id='rA'/>" if order_swapped
               else "<p:sldId id='1' r:id='rA'/><p:sldId id='2' r:id='rB'/>")
            + "</p:sldIdLst></p:presentation>")
    rels = ("<Relationships xmlns='r'><Relationship Id='rA' Target='slides/slide1.xml'/>"
            "<Relationship Id='rB' Target='slides/slide2.xml'/></Relationships>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ppt/presentation.xml", pres)
        z.writestr("ppt/_rels/presentation.xml.rels", rels)
        z.writestr("ppt/slides/slide2.xml", slide("Second"))
        z.writestr("ppt/slides/slide1.xml", slide("First"))
    return buf.getvalue()


def test_pptx_order():
    assert ex.pptx_to_text(make_pptx()) == "First\n\nSecond"
    assert ex.pptx_to_text(make_pptx(True)) == "Second\n\nFirst"


NB = {"metadata": {"language_info": {"name": "python"}}, "cells": [
    {"cell_type": "markdown", "source": ["# Hi\n", "text"]},
    {"cell_type": "code", "source": "print(1)", "outputs": [{"text": "SECRET1"}]},
]}


def test_ipynb():
    t = ex.ipynb_to_text(json.dumps(NB).encode())
    assert "# Hi\ntext" in t and "```python\nprint(1)\n```" in t and "SECRET1" not in t
    assert ex.ipynb_to_text(b"nope") == ""


def test_decode_fallback():
    assert ex.decode_text("héllo".encode()) == "héllo"
    assert ex.decode_text(b"\xef\xbb\xbfabc") == "abc"
    assert ex.decode_text("café".encode("cp1252")) == "café"
    assert ex.decode_text(b"a\x81b") == "a\x81b"


VTT = """WEBVTT
Kind: captions

NOTE this is a comment

1
00:00:00.000 --> 00:00:02.000
<c.colorE5E5E5>Hello</c> there.

2
00:00:02.000 --> 00:00:04.000
Hello there.
How are <00:00:03.000><c>you</c>?

00:00:04.000 --> 00:00:06.000
How are you?
I am fine &amp; well.
"""
SRT = """1
00:00:01,000 --> 00:00:02,000
First line

2
00:00:02,500 --> 00:00:03,000
second line.
"""


def test_subtitles():
    t = ex.subtitles_to_text(VTT)
    assert t == "Hello there. How are you? I am fine & well."
    assert ex.subtitles_to_text(SRT) == "First line second line."


def test_bytes_to_text_dispatch():
    assert "quick brown" in ex.bytes_to_text(make_pdf([LONG]))
    assert "quick brown" in ex.bytes_to_text(make_pdf([LONG]), "application/octet-stream", "http://x/y")
    assert ex.bytes_to_text(make_pptx()) == "First\n\nSecond"
    assert ex.bytes_to_text(json.dumps(NB).encode(), "", "a.ipynb").startswith("# Hi")
    assert ex.bytes_to_text(json.dumps(NB).encode()).startswith("# Hi")
    assert ex.bytes_to_text(VTT.encode()).startswith("Hello there.")
    assert "# Heading" in ex.bytes_to_text(HTML.encode(), "text/html; charset=utf-8")
    assert "# Heading" in ex.bytes_to_text(HTML.encode())
    assert ex.bytes_to_text("plain café".encode("cp1252"), "text/plain") == "plain café"
    assert ex.bytes_to_text(b"# md\n\nbody", url="http://x/a.md") == "# md\n\nbody"
    assert ex.bytes_to_text(b"") == ""
    assert ex.bytes_to_text(b"\x00\x01\x02\x03binary") == ""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("other.txt", "x")
    assert ex.bytes_to_text(buf.getvalue()) == ""


def test_detect_lang():
    samples = {
        "en": "The quick brown fox jumps over the lazy dog and it was a very good day for all of the people.",
        "es": "El perro y el gato están en la casa y no quieren salir porque llueve mucho en la ciudad.",
        "fr": "Le chat est dans la maison et il ne veut pas sortir parce que la pluie est très forte.",
        "de": "Der Hund und die Katze sind in dem Haus und sie wollen nicht hinaus, weil es regnet.",
        "pt": "O cachorro e o gato estão em casa e não querem sair porque está chovendo muito na cidade.",
        "it": "Il cane e il gatto sono in casa e non vogliono uscire perché piove molto nella città.",
        "nl": "De hond en de kat zijn in het huis en ze willen niet naar buiten omdat het regent.",
        "ru": "Собака и кошка сидят дома и не хотят выходить на улицу потому что идёт сильный дождь.",
        "zh": "今天天气很好，我们一起去公园玩，然后回家吃饭，大家都很开心。",
        "ja": "今日はとても天気がいいので、みんなで公園に行って遊びました。",
        "ko": "오늘은 날씨가 매우 좋아서 우리는 함께 공원에 가서 놀았습니다.",
        "ar": "الطقس جميل جدا اليوم لذلك ذهبنا جميعا إلى الحديقة للعب معا.",
        "hi": "आज मौसम बहुत अच्छा है इसलिए हम सब पार्क में खेलने गए और बहुत मज़ा किया।",
    }
    for lang, s in samples.items():
        assert ex.detect_lang(s) == lang, lang
    assert ex.detect_lang("") == ""
    assert ex.detect_lang("hi there") == ""
    assert ex.detect_lang("xqz wvk plm trb ghd fsk jwq zzk lmn bvc xyz qqq") == ""


def test_strip_boilerplate():
    letters = "abcd"
    docs = [f"Subscribe to our newsletter 2024\n\nUnique body {letters[i]} number with content.\n\nPage {i}" for i in range(4)]
    out = ex.strip_boilerplate(docs)
    assert all("Subscribe" not in d for d in out)
    assert all(f"Unique body {letters[i]} number" in d for i, d in enumerate(out))
    assert all("Page" not in d for d in out)  # digits normalised
    # tiny batch no-op
    assert ex.strip_boilerplate(docs[:2]) == docs[:2]
    # long repeated lines are kept
    long = "x" * 250
    same = [f"{long}\nbody {'abcd'[i]} text" for i in range(4)]
    assert ex.strip_boilerplate(same) == same
    # below threshold: appears in only 2 of 10 docs
    mixed = ["shared line\nbody a", "shared line\nbody b"] + [f"other {'abcdefgh'[i]}" for i in range(8)]
    assert ex.strip_boilerplate(mixed) == mixed


def _refs():
    return "\n".join(
        f"[{i}] Author {i}, Some Title, Journal of Things, {1990 + i}. doi:10.1000/abc{i}" for i in range(1, 8))


def test_strip_references():
    body = "Intro text here.\n" * 80
    text = body + "Acknowledgements\nThanks to all.\nReferences\n" + _refs()
    out = ex.strip_references(text)
    assert out.strip() == body.strip()
    assert "Acknowledgements" not in out and "Author" not in out
    # heading early in doc: untouched
    early = "References\n" + _refs() + "\n" + body * 5
    assert ex.strip_references(early) == early
    # inline mention is not a heading
    inline = body + "See the References section for details.\n" + _refs()
    assert ex.strip_references(inline) == inline
    # heading without citation-like tail
    nocite = body + "References\nthis is just a short remark here\nnothing else"
    assert ex.strip_references(nocite) == nocite
    # ack not directly before refs stays
    t2 = body + "Acknowledgements\nThanks.\n" + "More discussion.\n" * 80 + "Bibliography\n" + _refs()
    o2 = ex.strip_references(t2)
    assert "Acknowledgements" in o2 and "Bibliography" not in o2


# ----------------------------------------------------------------------------- round 2: guards

def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in members.items():
            z.writestr(k, v)
    return buf.getvalue()


def _declare_size(data: bytes, size: int) -> bytes:
    """Patch every central-directory entry to claim an uncompressed size (without inflating anything)."""
    b = bytearray(data)
    i = b.find(b"PK\x01\x02")
    while i != -1:
        b[i + 24:i + 28] = size.to_bytes(4, "little")
        i = b.find(b"PK\x01\x02", i + 4)
    return bytes(b)


DOCX_XML = (b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
            b"<w:p><w:r><w:t>Hello docx</w:t></w:r></w:p></w:body></w:document>")


def test_zip_guards_refuse_declared_bombs(monkeypatch):
    good = _zip_bytes({"word/document.xml": DOCX_XML})
    assert "Hello docx" in ex.docx_to_text(good)
    calls = []
    real = zipfile.ZipFile.open
    def counting_open(self, name, mode="r", *a, **k):
        if mode == "r":  # only reads count; building the fixtures below opens members for writing
            calls.append(1)
        return real(self, name, mode, *a, **k)

    monkeypatch.setattr(zipfile.ZipFile, "open", counting_open)
    big_member = _declare_size(good, 60 * 1024 * 1024)
    assert ex.docx_to_text(big_member) == ""
    assert ex.bytes_to_text(big_member) == ""
    many = _zip_bytes({"word/document.xml": DOCX_XML, **{f"f{i}.txt": b"x" for i in range(5001)}})
    assert ex.docx_to_text(many) == ""
    total = _zip_bytes({f"ppt/slides/slide{i}.xml": b"<a/>" for i in range(1, 6)})
    assert ex.pptx_to_text(_declare_size(total, 45 * 1024 * 1024)) == ""
    assert calls == []


def test_size_caps():
    assert ex.pdf_to_text(b"%PDF-" + b"0" * (ex.MAX_PDF_BYTES + 1)) == ""
    assert ex.decode_text(b"a" * (ex.MAX_TEXT_BYTES + 1)) == ""
    html = "<html><body><p>" + "word " * 4_000_000 + "</p></body></html>"
    assert len(html) > ex.MAX_HTML_CHARS
    assert isinstance(ex.html_to_text(html)[1], str)


# ----------------------------------------------------------------------------- columns

def _frags(rows):
    out = []
    for i, (left, right) in enumerate(rows):
        y = 700 - 14 * i
        out += [(50.0, y, left), (320.0, y, right)]
    return out


def test_order_columns_two_column():
    rows = [(f"left line {i} of the left column", f"right line {i} of the right column") for i in range(8)]
    t = ex.order_columns(_frags(rows), 612)
    lines = t.split("\n")
    assert lines[:8] == [r[0] for r in rows]
    assert lines[8:] == [r[1] for r in rows]


def test_order_columns_title_separates():
    rows = [(f"left {i} aaaaaaaaaaaaaaaa", f"right {i} bbbbbbbbbbbbbbbb") for i in range(6)]
    fr = _frags(rows) + [(100.0, 750.0, "A Very Long Full Width Title That Crosses The Gutter Of The Page")]
    lines = ex.order_columns(fr, 612).split("\n")
    assert lines[0].startswith("A Very Long")
    assert lines[1] == "left 0 aaaaaaaaaaaaaaaa" and lines[7] == "right 0 bbbbbbbbbbbbbbbb"


def test_order_columns_single_column_and_junk():
    fr = [(50.0, 700.0 - 14 * i, f"a single wide line number {i} " + "x" * 80) for i in range(8)]
    t = ex.order_columns(fr, 612).split("\n")
    assert t[0].startswith("a single wide line number 0") and t[-1].startswith("a single wide line number 7")
    assert ex.order_columns([], 612) == ""
    assert ex.order_columns([(1, 2, "x")], 0) == "x"
    assert isinstance(ex.order_columns([("a", None, 3)], 612), str)


def test_pdf_two_column_reading_order():
    ops = []
    for i in range(7):
        y = 700 - 16 * i
        ops.append(f"BT /F1 12 Tf 50 {y} Td (left column row {i} text) Tj ET")
        ops.append(f"BT /F1 12 Tf 320 {y} Td (right column row {i} text) Tj ET")
    page = ") Tj ET " + " ".join(ops[1:]) + " BT /F1 12 Tf 0 0 Td ("
    pdf = make_pdf([f"left column row 0 text{page}x" * 1])
    t = ex.pdf_to_text(pdf)
    assert t.index("left column row 6") < t.index("right column row 0")


# ----------------------------------------------------------------------------- figure noise

def test_strip_figure_noise():
    body = "Figure 3 shows that the model converges quickly on every dataset we tried in this study."
    text = "\n".join([
        "Intro paragraph that is long enough to be a real body paragraph of text.", "",
        "Figure 3: Accuracy over time.", "Fig. 2.", "Table 4 Summary of results", "*", "\u2020", "7", "10", "0.5",
        body, "Table 2 lists the parameters used in the experiments.", "",
        "The value was 42 units.",
    ])
    out = ex.strip_figure_noise(text)
    for gone in ("Figure 3:", "Fig. 2.", "Table 4", "\n*\n", "\u2020", "\n7\n", "\n10\n", "0.5"):
        assert gone not in out
    assert body in out and "Table 2 lists" in out and "42 units" in out
    assert ex.strip_figure_noise(out) == out
    assert ex.strip_figure_noise("") == ""


def test_strip_figure_noise_keeps_midsentence():
    t = "as we can see in the large plot that spans the whole\nFigure 3: continues here and goes on"
    assert ex.strip_figure_noise(t) == t


# ----------------------------------------------------------------------------- license

def test_detect_license():
    d = ex.detect_license_in_text
    assert d("This article is licensed under a Creative Commons Attribution 4.0 International License.") == "CC BY 4.0"
    assert d("Distributed under CC BY-NC-SA 4.0") == "CC BY-NC-SA 4.0"
    assert d("Licensed under a CC BY license") == "CC BY"
    assert d("see https://creativecommons.org/licenses/by-nc/3.0/ for terms") == "CC BY-NC 3.0"
    assert d("Creative Commons Attribution-NonCommercial-NoDerivatives 4.0 licensed under") == ""
    assert d("This work is licensed under the Creative Commons Attribution-NonCommercial-ShareAlike 4.0 License") \
        == "CC BY-NC-SA 4.0"
    assert d("The data are released under CC0 1.0") == "CC0"
    assert d("This work is dedicated to the public domain.") == "public domain"
    assert d("") == ""


def test_detect_license_conservative():
    body = "x" * 4000 + " we compare CC BY 4.0 with other schemes and discuss public domain " + "y" * 4000
    assert ex.detect_license_in_text(body) == ""
    assert ex.detect_license_in_text("Here we compare CC BY 4.0 against CC0 in short text.") == ""
    assert ex.detect_license_in_text("z" * 4000 + "\nlicensed under CC BY 4.0") == "CC BY 4.0"


def test_has_rights_reserved():
    assert ex.has_rights_reserved("\u00a9 2020 Elsevier Ltd. All rights reserved.")
    assert ex.has_rights_reserved("No part of this publication may be reproduced without permission.")
    assert not ex.has_rights_reserved("All rights reserved. Licensed under CC BY 4.0")
    assert not ex.has_rights_reserved("A normal paragraph about rights and reserves.")
    assert not ex.has_rights_reserved("")


# ----------------------------------------------------------------------------- mojibake

def test_fix_mojibake():
    assert ex.fix_mojibake("donâ€™t") == "don\u2019t"
    assert ex.fix_mojibake("cafÃ©") == "caf\u00e9"
    assert ex.fix_mojibake("a\u00c2\u00a0b") == "a\u00a0b"
    assert ex.fix_mojibake("itâ€\u009d") == "it\u201d"
    for clean in ("caf\u00e9 na\u00efve \u00c0 la carte", "plain", "emoji \U0001f600 ok", "\u00e9\u00e8", "Stra\u00dfe \u00dc"):
        assert ex.fix_mojibake(clean) == clean
    once = ex.fix_mojibake("Ã¢â‚¬â„¢ and cafÃ©")
    assert ex.fix_mojibake(once) == once


def test_decode_and_bytes_apply_mojibake():
    raw = "donâ€™t stop".encode()
    assert ex.decode_text(raw) == "don\u2019t stop"
    assert ex.bytes_to_text(raw) == "don\u2019t stop"


# ----------------------------------------------------------------------------- web boilerplate

def test_web_boilerplate_true():
    cookie = ("We use cookies to improve your experience. Accept all cookies or manage cookies in settings.\n"
              "Subscribe to our newsletter for updates.\nPrivacy policy\nTerms of use\nSkip to main content")
    assert ex.looks_web_boilerplate(cookie)
    assert ex.looks_web_boilerplate("Please enable JavaScript to view this page.")
    assert ex.looks_web_boilerplate("404\nPage not found\nThe page you are looking for does not exist.")
    assert ex.looks_web_boilerplate("Sign in to continue reading this article")
    nav = ["Home", "About", "News", "Blog", "Jobs", "Press", "Help", "FAQ", "Login", "Contact", "Shop", "Team"]
    assert ex.looks_web_boilerplate("\n".join(nav))


def test_web_boilerplate_false():
    article = ("We study how neural networks generalise. " * 40) + "\nOur site may set cookies, as discussed in prior work.\n"
    assert not ex.looks_web_boilerplate(article)
    assert not ex.looks_web_boilerplate("")
    assert not ex.looks_web_boilerplate("A short ordinary sentence about gardening and soil.")

