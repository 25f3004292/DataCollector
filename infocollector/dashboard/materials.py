"""Text from study material a learner brings to the Tutor: PDF, Word (.docx), PowerPoint (.pptx) or plain text.

Extraction is local (no upload anywhere). The result is cleaned of the usual extraction noise (page numbers, running
headers repeated on every page, words hyphenated across line breaks) so the intake step sees the chapter's own
headings, not the PDF's furniture.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections import Counter
from xml.etree import ElementTree as ET

MAX_CHARS = 60_000
TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".tex", ".rst"}
SUPPORTED = sorted(TEXT_EXT | {".pdf", ".docx", ".pptx"})
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


class UnsupportedFile(ValueError):
    pass


def _ext(name: str) -> str:
    m = re.search(r"\.[A-Za-z0-9]+$", name or "")
    return m.group(0).lower() if m else ""


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _docx(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    paras = ["".join(t.text or "" for t in p.iter(f"{_W}t")) for p in root.iter(f"{_W}p")]
    return "\n".join(paras)


def _pptx(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                        key=lambda n: int(re.search(r"\d+", n.rsplit("/", 1)[1]).group()))
        out = []
        for i, name in enumerate(slides, 1):
            root = ET.fromstring(z.read(name))
            lines = ["".join(t.text or "" for t in p.iter(f"{_A}t")) for p in root.iter(f"{_A}p")]
            out.append(f"Slide {i}\n" + "\n".join(x for x in lines if x.strip()))
    return "\n\n".join(out)


_PAGE_NO = re.compile(r"^\s*(page\s*)?\d{1,4}(\s*(of|/)\s*\d{1,4})?\s*$", re.I)


def clean(text: str) -> str:
    """Remove extraction noise while keeping headings and content in order."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("­", "")
    text = re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", text)          # con-\ntinuous -> continuous
    lines = [ln.rstrip() for ln in text.split("\n")]
    # running headers/footers: short lines repeated on many pages (e.g. "SCIENCE", "Chapter 12 | Electricity")
    counts = Counter(ln.strip().lower() for ln in lines if 0 < len(ln.strip()) <= 60)
    repeated = {k for k, n in counts.items() if n >= 3 and not re.search(r"[.:;?]$", k)}
    kept = []
    for ln in lines:
        s = ln.strip()
        if _PAGE_NO.match(s) or (s.lower() in repeated):
            continue
        s = re.sub(r"\s{3,}\d{1,4}\s*$", "", s)                      # "SCIENCE        201" -> "SCIENCE"
        kept.append(re.sub(r"[ \t]{2,}", " ", s))
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return out[:MAX_CHARS]


def extract_text(filename: str, data: bytes) -> str:
    """Plain, cleaned text from a supported study file. Raises UnsupportedFile with a friendly message."""
    ext = _ext(filename)
    if ext in {".png", ".jpg", ".jpeg", ".webp", ".heic", ".gif"}:
        raise UnsupportedFile("Photos need text recognition, which isn't supported yet. Paste the text instead.")
    try:
        if ext == ".pdf":
            raw = _pdf(data)
        elif ext == ".docx":
            raw = _docx(data)
        elif ext == ".pptx":
            raw = _pptx(data)
        elif ext in TEXT_EXT or not ext:
            raw = data.decode("utf-8", errors="replace")
        else:
            raise UnsupportedFile(f"{ext} files aren't supported. Use PDF, Word (.docx), PowerPoint (.pptx) or text.")
    except UnsupportedFile:
        raise
    except Exception as e:
        raise UnsupportedFile(f"Couldn't read {filename or 'that file'}: it may be damaged or password-protected.") from e
    text = clean(raw)
    if len(text) < 20:
        raise UnsupportedFile("No text found in that file. If it's a scanned PDF, paste the text instead.")
    return text
