"""Seeded fuzz tests: extractors must never raise and always return the documented type."""

import io
import json
import random
import zipfile

import pytest

from infocollector import extract as ex

SEED = 20240607
N = 40


def _blobs(rng: random.Random):
    for _ in range(N):
        yield bytes(rng.randrange(256) for _ in range(rng.randrange(0, 600)))
    yield b""
    yield b"%PDF-1.4\n" + bytes(rng.randrange(256) for _ in range(300))
    yield b"PK\x03\x04" + bytes(rng.randrange(256) for _ in range(300))
    yield b"\xff\xfe" + bytes(rng.randrange(256) for _ in range(101))
    yield b"\x00" * 50


def _strings(rng: random.Random):
    alphabet = list("ab <>/=\"'&;{}[]\n\r\t-0123456789.\u00e2\u20ac\u2122\u00c3\u00a9\u00c2\u4e2d")
    alphabet += ["-->", "WEBVTT", "<p>", "</div>", "Figure 1:", "\U0001f600"]
    for _ in range(N):
        yield "".join(rng.choice(alphabet) for _ in range(rng.randrange(0, 400)))
    yield ""
    yield "<" * 500
    yield "&" * 500


def test_bytes_inputs_never_raise():
    rng = random.Random(SEED)
    fns = (ex.pdf_to_text, ex.docx_to_text, ex.pptx_to_text, ex.ipynb_to_text, ex.bytes_to_text, ex.decode_text)
    for b in _blobs(rng):
        for fn in fns:
            assert isinstance(fn(b), str)
        for ct, url in (("application/pdf", ""), ("text/html", "x.html"), ("", "a.vtt"), ("", "n.ipynb")):
            assert isinstance(ex.bytes_to_text(b, ct, url), str)


def test_truncated_real_files_never_raise():
    rng = random.Random(SEED + 1)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<w:document/>")
        z.writestr("ppt/presentation.xml", "<p/>")
    nb = json.dumps({"cells": [{"cell_type": "code", "source": ["x=1"]}]}).encode()
    for s in (buf.getvalue(), nb):
        for _ in range(20):
            cut = s[: rng.randrange(len(s) + 1)]
            mutated = bytearray(s)
            mutated[rng.randrange(len(mutated))] = rng.randrange(256)
            for data in (cut, bytes(mutated)):
                assert isinstance(ex.bytes_to_text(data), str)
                assert isinstance(ex.docx_to_text(data), str)
                assert isinstance(ex.pptx_to_text(data), str)
                assert isinstance(ex.ipynb_to_text(data), str)


def test_string_inputs_never_raise():
    rng = random.Random(SEED + 2)
    for s in _strings(rng):
        title, body = ex.html_to_text(s)
        assert isinstance(title, str) and isinstance(body, str)
        assert isinstance(ex.subtitles_to_text(s), str)
        assert isinstance(ex.ipynb_to_text(s), str)
        assert isinstance(ex.detect_lang(s), str)
        assert isinstance(ex.strip_references(s), str)
        fixed = ex.fix_mojibake(s)
        assert isinstance(fixed, str) and ex.fix_mojibake(fixed) == fixed
        out = ex.strip_figure_noise(s)
        assert isinstance(out, str) and ex.strip_figure_noise(out) == out
        assert isinstance(ex.detect_license_in_text(s), str)
        assert isinstance(ex.has_rights_reserved(s), bool)
        assert isinstance(ex.looks_web_boilerplate(s), bool)
        assert isinstance(ex.looks_scanned(s, 1), bool)


def test_strip_boilerplate_fuzz():
    rng = random.Random(SEED + 3)
    docs = list(_strings(rng))[:12]
    out = ex.strip_boilerplate(docs, min_docs=2, min_frac=0.2)
    assert isinstance(out, list) and len(out) == len(docs) and all(isinstance(x, str) for x in out)
    assert ex.strip_boilerplate([]) == []
    assert ex.strip_boilerplate(["", "", ""]) == ["", "", ""]


def test_order_columns_fuzz():
    rng = random.Random(SEED + 4)
    for _ in range(N):
        frags = []
        for _ in range(rng.randrange(0, 80)):
            txt = "".join(rng.choice("abc d") for _ in range(rng.randrange(0, 60)))
            frags.append((rng.uniform(0, 700), rng.uniform(0, 800), txt))
        assert isinstance(ex.order_columns(frags, rng.choice([612, 0, -5, 300.5])), str)


@pytest.mark.parametrize("size", [60 * 1024 * 1024, 4_000_000_000])
def test_zip_bomb_declared_size_not_inflated(size, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"A" * 100)
        z.writestr("ppt/presentation.xml", b"A" * 100)
    data = bytearray(buf.getvalue())
    i = data.find(b"PK\x01\x02")
    while i != -1:
        data[i + 24:i + 28] = size.to_bytes(4, "little")
        i = data.find(b"PK\x01\x02", i + 4)
    data = bytes(data)
    assert len(data) < 2000

    def boom(*a, **k):
        raise AssertionError("archive member was read")

    monkeypatch.setattr(zipfile.ZipFile, "open", boom)
    monkeypatch.setattr(zipfile.ZipFile, "read", boom)
    assert ex.docx_to_text(data) == ""
    assert ex.pptx_to_text(data) == ""
    assert ex.bytes_to_text(data) == ""
