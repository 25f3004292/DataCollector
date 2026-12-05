"""Text extraction: PDF, HTML, DOCX/PPTX/IPYNB, subtitles, plus language/boilerplate/reference helpers.

Stdlib + pypdf + beautifulsoup4 only. Every extractor is best-effort and never raises.
"""

from __future__ import annotations

import html as _html
import io
import json
import logging
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from urllib.parse import urlparse

from bs4 import BeautifulSoup, NavigableString
from bs4.element import PreformattedString

_WS = re.compile(r"\s+")

# size guards (all refusals are silent: '' and never raise)
MAX_PDF_BYTES = 100 * 1024 * 1024
MAX_HTML_CHARS = 15_000_000
MAX_TEXT_BYTES = 50 * 1024 * 1024
MAX_ZIP_TOTAL = 200 * 1024 * 1024
MAX_ZIP_MEMBER = 50 * 1024 * 1024
MAX_ZIP_MEMBERS = 5000


def _collapse(s: str) -> str:
    return _WS.sub(" ", s).strip()


def _open_zip(data: bytes) -> zipfile.ZipFile | None:
    """Open a zip in memory, or None if corrupt or over the member/size limits (declared sizes checked)."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        return None
    try:
        infos = z.infolist()
        if len(infos) > MAX_ZIP_MEMBERS:
            raise ValueError("too many members")
        total = 0
        for zi in infos:
            if zi.file_size > MAX_ZIP_MEMBER:
                raise ValueError("member too large")
            total += zi.file_size
            if total > MAX_ZIP_TOTAL:
                raise ValueError("archive too large")
    except Exception:
        z.close()
        return None
    return z


# ----------------------------------------------------------------------------- PDF

MIN_CHARS_PER_PAGE = 40


def looks_scanned(text: str, pages: int) -> bool:
    """True when extracted text is too sparse per page (image-only / scanned PDF)."""
    if pages <= 0:
        return True
    return len(_WS.sub("", text or "")) / pages < MIN_CHARS_PER_PAGE


_CHAR_W = 5.0  # rough glyph width (pt) used to estimate fragment extents


def _group_lines(fragments) -> list[list[tuple[float, float, str]]]:
    items = []
    for f in fragments:
        x, y, t = f
        t = _collapse(str(t))
        if t:
            items.append((float(x), float(y), t))
    items.sort(key=lambda f: (-f[1], f[0]))
    lines: list[list[tuple[float, float, str]]] = []
    for it in items:
        if lines and abs(lines[-1][0][1] - it[1]) <= 3.0:
            lines[-1].append(it)
        else:
            lines.append([it])
    for ln in lines:
        ln.sort(key=lambda f: f[0])
    return lines


def _line_kind(items, mid: float, width: float) -> str:
    for x, _, t in items:
        if x < mid and x + len(t) * _CHAR_W > mid + 0.03 * width:
            return "full"
    left = [i for i in items if i[0] < mid]
    right = [i for i in items if i[0] >= mid]
    if left and right:
        end = max(x + len(t) * _CHAR_W for x, _, t in left)
        return "both" if right[0][0] - end >= 0.02 * width else "full"
    return "left" if left else "right"


def _two_column_kinds(kinds: list[str]) -> bool:
    total = len(kinds)
    if total < 6:
        return False
    has_left = sum(1 for k in kinds if k in ("left", "both"))
    has_right = sum(1 for k in kinds if k in ("right", "both"))
    return has_left >= 3 and has_right >= 3 and kinds.count("full") <= 0.35 * total


def _join(items) -> str:
    return " ".join(t for _, _, t in items)


def _is_two_column(fragments, page_width: float) -> bool:
    try:
        lines = _group_lines(fragments)
        w = float(page_width)
        if w <= 0:
            return False
        return _two_column_kinds([_line_kind(ln, w / 2, w) for ln in lines])
    except Exception:
        return False


def order_columns(fragments, page_width: float) -> str:
    """Reading-order text from (x, y, text) fragments (PDF coords, y up).

    Two-column pages give the left column then the right column (full-width lines such as titles act as
    separators); anything else is plain top-to-bottom, left-to-right. '' on bad input.
    """
    try:
        lines = _group_lines(fragments)
        if not lines:
            return ""
        w = float(page_width)
        kinds = [_line_kind(ln, w / 2, w) for ln in lines] if w > 0 else []
        if not _two_column_kinds(kinds):
            return "\n".join(_join(ln) for ln in lines)
        mid = w / 2
        out: list[str] = []
        left: list[str] = []
        right: list[str] = []

        def flush() -> None:
            out.extend(left)
            out.extend(right)
            left.clear()
            right.clear()

        for ln, k in zip(lines, kinds):
            if k == "full":
                flush()
                out.append(_join(ln))
                continue
            lp = [i for i in ln if i[0] < mid]
            rp = [i for i in ln if i[0] >= mid]
            if lp:
                left.append(_join(lp))
            if rp:
                right.append(_join(rp))
        flush()
        return "\n".join(out)
    except Exception:
        return ""


def _columns_page_text(page) -> str:
    """Column-ordered text for a two-column page; '' for anything else or on any failure."""
    try:
        frags: list[tuple[float, float, str]] = []

        def visit(text, cm, tm, font_dict, font_size):
            if not text or not text.strip():
                return
            try:
                x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
                y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
                frags.append((float(x), float(y), text))
            except Exception:
                return

        page.extract_text(visitor_text=visit)
        width = float(page.mediabox.width)
        if not _is_two_column(frags, width):
            return ""
        return order_columns(frags, width)
    except Exception:
        return ""


def _pdf_pages_text(reader, max_pages: int, layout: bool) -> tuple[str, int]:
    parts, n = [], 0
    for page in reader.pages[:max_pages]:
        n += 1
        try:
            if layout:
                parts.append(page.extract_text(extraction_mode="layout") or "")
            else:
                parts.append(_columns_page_text(page) or page.extract_text() or "")
        except Exception:
            parts.append("")
    return "\n".join(parts).strip(), n


def pdf_to_text(data: bytes, max_pages: int = 80) -> str:
    """Extract PDF text (pypdf, with layout-mode fallback). '' for scanned/broken PDFs."""
    try:
        if len(data) > MAX_PDF_BYTES:
            return ""
        logging.getLogger("pypdf").setLevel(logging.CRITICAL)
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if getattr(reader, "is_encrypted", False):
            try:
                reader.decrypt("")
            except Exception:
                return ""
        text, n = "", 0
        try:
            text, n = _pdf_pages_text(reader, max_pages, layout=False)
        except Exception:
            pass
        if looks_scanned(text, n or 1):
            try:
                alt, n2 = _pdf_pages_text(reader, max_pages, layout=True)
            except Exception:
                alt, n2 = "", n
            if len(_WS.sub("", alt)) > len(_WS.sub("", text)):
                text, n = alt, n2
        if looks_scanned(text, n or 1):
            return ""
        return text
    except Exception:
        return ""


# ----------------------------------------------------------------------------- HTML

_NOISE_TAGS = ["script", "style", "noscript", "template", "nav", "footer", "aside", "form", "svg", "iframe"]
_NOISE_ROLES = {"navigation", "banner", "contentinfo", "complementary", "search"}
_HEADINGS = {f"h{i}": i for i in range(1, 7)}
_INLINE = {
    "a", "span", "b", "strong", "i", "em", "code", "small", "sub", "sup", "mark", "u", "abbr", "cite",
    "q", "time", "img", "br", "math", "kbd", "samp", "var", "s", "del", "ins", "label", "font", "bdi",
}
_MATHY_IMG = re.compile(r"(?i)math|latex|\btex\b|equation")


def _classes(tag) -> list[str]:
    c = tag.get("class") if tag.attrs else None
    if isinstance(c, str):
        return c.split()
    return list(c or [])


def _inline(n) -> str:
    if isinstance(n, NavigableString):
        return "" if isinstance(n, PreformattedString) else str(n)
    name = n.name
    if name in ("script", "style"):
        return ""
    if name == "br":
        return " "
    if name == "math":
        ann = n.find("annotation", attrs={"encoding": "application/x-tex"})
        if ann is not None and ann.get_text().strip():
            return " $" + ann.get_text().strip() + "$ "
        return n.get_text("")
    cls = _classes(n)
    if "katex-html" in cls:
        return ""
    if name == "img":
        alt = (n.get("alt") or "").strip()
        if alt and _MATHY_IMG.search(" ".join(cls) + " " + (n.get("src") or "")):
            return f" ${alt}$ "
        return ""
    return "".join(_inline(c) for c in n.children)


class _Renderer:
    def __init__(self) -> None:
        self.blocks: list[tuple[str, str]] = []
        self.buf: list[str] = []
        self.prefix = ""

    def flush(self) -> None:
        txt = _collapse("".join(self.buf))
        self.buf = []
        if txt:
            self.blocks.append(("li" if self.prefix else "p", self.prefix + txt))
        self.prefix = ""

    def text(self) -> str:
        out = ""
        prev = ""
        for kind, t in self.blocks:
            if out:
                out += "\n" if (kind in ("li", "tr") and prev == kind) else "\n\n"
            out += t
            prev = kind
        return out

    def render(self, el) -> None:
        for ch in el.children:
            if isinstance(ch, NavigableString):
                if not isinstance(ch, PreformattedString):
                    self.buf.append(str(ch))
                continue
            name = ch.name
            if name in _HEADINGS:
                self.flush()
                t = _collapse(_inline(ch))
                if t:
                    self.blocks.append(("h", "#" * _HEADINGS[name] + " " + t))
            elif name == "p":
                self.flush()
                self.buf.append(_inline(ch))
                self.flush()
            elif name == "li":
                self.flush()
                self.prefix = "- "
                self.render(ch)
                self.flush()
            elif name == "pre":
                self.flush()
                code = ch.get_text().strip("\n")
                if code.strip():
                    self.blocks.append(("pre", "```\n" + code + "\n```"))
            elif name == "blockquote":
                self.flush()
                sub = _Renderer()
                sub.render(ch)
                sub.flush()
                t = sub.text()
                if t:
                    self.blocks.append(("bq", "\n".join(("> " + ln) if ln else ">" for ln in t.split("\n"))))
            elif name == "table":
                self.flush()
                for tr in ch.find_all("tr"):
                    if tr.find_parent("table") is not ch:
                        continue
                    cells = [_collapse(_inline(c)) for c in tr.find_all(["th", "td"])
                             if c.find_parent("tr") is tr]
                    if any(cells):
                        self.blocks.append(("tr", " | ".join(cells)))
            elif name in _INLINE:
                self.buf.append(_inline(ch))
            else:
                self.flush()
                self.render(ch)
                self.flush()


def _nl_len(el) -> int:
    """Non-link text length."""
    return len(el.get_text(" ", strip=True)) - sum(len(a.get_text(" ", strip=True)) for a in el.find_all("a"))


def _density_main(body):
    scores: dict[int, float] = {}
    nodes: dict[int, object] = {}
    for p in body.find_all(["p", "pre", "li", "td", "blockquote"]):
        own = _nl_len(p)
        if own < 25:
            continue
        anc = p.parent
        for depth in (1, 2):
            if anc is None or anc.name in ("[document]", "html", "body"):
                break
            scores[id(anc)] = scores.get(id(anc), 0.0) + own / depth
            nodes[id(anc)] = anc
            anc = anc.parent
    if not scores:
        return body

    def final(k: int) -> float:
        el = nodes[k]
        total = max(1, len(el.get_text(" ", strip=True)))
        links = sum(len(a.get_text(" ", strip=True)) for a in el.find_all("a"))
        return scores[k] * (1 - links / total)

    best = nodes[max(scores, key=final)]
    while best.parent is not None and best.parent.name not in ("[document]", "html", "body"):
        if _nl_len(best.parent) <= 1.3 * max(1, _nl_len(best)):
            best = best.parent
        else:
            break
    return best


def html_to_text(html: str) -> tuple[str, str]:
    """Return (title, markdown-ish main text)."""
    try:
        soup = BeautifulSoup((html or "")[:MAX_HTML_CHARS], "html.parser")
        title = ""
        if soup.title and soup.title.get_text():
            title = _collapse(soup.title.get_text())
        if not title:
            h1 = soup.find("h1")
            title = _collapse(h1.get_text()) if h1 else ""

        for tag in soup.find_all(_NOISE_TAGS):
            tag.decompose()
        for tag in soup.find_all(attrs={"role": True}):
            if getattr(tag, "decomposed", False):
                continue
            if str(tag.get("role")).lower() in _NOISE_ROLES:
                tag.decompose()
        for tag in soup.find_all("header"):
            if getattr(tag, "decomposed", False):
                continue
            if tag.find_parent(["article", "main"]) is None:
                tag.decompose()

        cands = soup.find_all(["main", "article"]) + soup.find_all(attrs={"role": "main"})
        if cands:
            main = max(cands, key=lambda e: len(e.get_text(" ", strip=True)))
            if len(main.get_text(" ", strip=True)) < 20:
                main = _density_main(soup.body or soup)
        else:
            main = _density_main(soup.body or soup)

        r = _Renderer()
        r.render(main)
        r.flush()
        return title, r.text().strip()
    except Exception:
        return "", ""


# ----------------------------------------------------------------------------- office / notebooks / plain text

def decode_text(data: bytes) -> str:
    """Decode bytes trying utf-8, utf-8-sig, cp1252, latin-1."""
    if len(data) > MAX_TEXT_BYTES:
        return ""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return fix_mojibake(data.decode("utf-16"))
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "utf-8-sig", "cp1252"):
        try:
            return fix_mojibake(data.decode(enc).lstrip("\ufeff"))
        except UnicodeDecodeError:
            continue
    return fix_mojibake(data.decode("latin-1"))


def _cp1252_char(b: int) -> str:
    try:
        return bytes([b]).decode("cp1252")
    except UnicodeDecodeError:
        return chr(b)


_CONT = re.escape("".join(_cp1252_char(b) for b in range(0x80, 0xC0)))
_LEAD = {n: re.escape("".join(chr(b) for b in rng)) for n, rng in
         ((2, range(0xC2, 0xE0)), (3, range(0xE0, 0xF0)), (4, range(0xF0, 0xF5)))}
_MOJI = re.compile(
    "[" + _LEAD[4] + "][" + _CONT + "]{3}|[" + _LEAD[3] + "][" + _CONT + "]{2}|[" + _LEAD[2] + "][" + _CONT + "]"
)


def _unmoji(m: re.Match) -> str:
    seg = m.group(0)
    try:
        raw = b"".join(c.encode("cp1252") if _cp1252_ok(c) else c.encode("latin-1") for c in seg)
        fixed = raw.decode("utf-8")
    except (UnicodeError, ValueError):
        return seg
    return fixed if len(fixed) < len(seg) else seg


def _cp1252_ok(c: str) -> bool:
    try:
        c.encode("cp1252")
        return True
    except UnicodeEncodeError:
        return False


def fix_mojibake(text: str) -> str:
    """Repair UTF-8 text mis-decoded as cp1252/latin-1 ('â€™' -> '’'); clean text is left untouched."""
    try:
        if not text or text.isascii():
            return text
        for _ in range(3):
            new = _MOJI.sub(_unmoji, text)
            if new == text:
                break
            text = new
        return text
    except Exception:
        return text


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def docx_to_text(data: bytes) -> str:
    try:
        z = _open_zip(data)
        if z is None:
            return ""
        with z:
            root = ET.fromstring(z.read("word/document.xml"))
        paras = []
        for p in root.iter(_W + "p"):
            parts = []
            for el in p.iter():
                if el.tag == _W + "t" and el.text:
                    parts.append(el.text)
                elif el.tag in (_W + "tab", _W + "br"):
                    parts.append(" ")
            text = _collapse("".join(parts))
            if not text:
                continue
            style = p.find(f"{_W}pPr/{_W}pStyle")
            val = style.get(_W + "val", "") if style is not None else ""
            m = re.match(r"(?i)heading\s*(\d)", val)
            if m:
                text = "#" * min(int(m.group(1)), 6) + " " + text
            elif val.lower() == "title":
                text = "# " + text
            paras.append(text)
        return "\n\n".join(paras)
    except Exception:
        return ""


def _pptx_slide_names(z: zipfile.ZipFile) -> list[str]:
    names = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
    numeric = sorted(names, key=lambda n: int(re.findall(r"\d+", n)[-1]))
    try:
        rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
        pres = ET.fromstring(z.read("ppt/presentation.xml"))
        rels = ET.fromstring(z.read("ppt/_rels/presentation.xml.rels"))
        target = {r.get("Id"): r.get("Target") for r in rels}
        ordered = []
        for sld in pres.iter("{http://schemas.openxmlformats.org/presentationml/2006/main}sldId"):
            t = target.get(sld.get(rel_ns + "id"))
            if t:
                path = t.lstrip("/") if t.startswith("/") else posixpath.normpath(posixpath.join("ppt", t))
                if path in names:
                    ordered.append(path)
        if len(ordered) == len(names):
            return ordered
    except Exception:
        pass
    return numeric


def pptx_to_text(data: bytes) -> str:
    try:
        z = _open_zip(data)
        if z is None:
            return ""
        with z:
            slides = []
            for name in _pptx_slide_names(z):
                root = ET.fromstring(z.read(name))
                paras = []
                for p in root.iter(_A + "p"):
                    t = _collapse("".join(x.text or "" for x in p.iter(_A + "t")))
                    if t:
                        paras.append(t)
                if paras:
                    slides.append("\n".join(paras))
            return "\n\n".join(slides)
    except Exception:
        return ""


def ipynb_to_text(data: bytes | str) -> str:
    try:
        nb = json.loads(data if isinstance(data, str) else decode_text(data))
        lang = ((nb.get("metadata") or {}).get("language_info") or {}).get("name", "")
        out = []
        for c in nb.get("cells", []):
            src = c.get("source", "")
            src = "".join(src) if isinstance(src, list) else str(src)
            if not src.strip():
                continue
            if c.get("cell_type") == "code":
                out.append(f"```{lang}\n{src.strip(chr(10))}\n```")
            else:
                out.append(src.strip("\n"))
        return "\n\n".join(out)
    except Exception:
        return ""


# ----------------------------------------------------------------------------- subtitles

_TAG = re.compile(r"<[^>]*>")
_ASS = re.compile(r"\{\\[^}]*\}")


def subtitles_to_text(raw: str) -> str:
    """WebVTT / SRT -> clean transcript paragraphs."""
    raw = (raw or "").replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    lines: list[str] = []
    for block in re.split(r"\n\s*\n", raw):
        bl = block.split("\n")
        idx = next((i for i, ln in enumerate(bl) if "-->" in ln), None)
        if idx is None:
            continue  # WEBVTT header, NOTE, STYLE, REGION, stray text
        for ln in bl[idx + 1:]:
            ln = _ASS.sub("", _html.unescape(_TAG.sub("", ln)))
            ln = _collapse(ln)
            if ln:
                lines.append(ln)
    dedup: list[str] = []
    for i, ln in enumerate(lines):
        if dedup and dedup[-1] == ln:
            continue
        if i + 1 < len(lines) and lines[i + 1] != ln and lines[i + 1].startswith(ln):
            continue  # growing rolling caption
        dedup.append(ln)
    text = " ".join(dedup)
    sentences = re.split(r"(?<=[.!?])\s+", text)
    paras, cur = [], ""
    for s in sentences:
        cur = f"{cur} {s}".strip()
        if len(cur) >= 400:
            paras.append(cur)
            cur = ""
    if cur:
        paras.append(cur)
    return "\n\n".join(paras)


# ----------------------------------------------------------------------------- dispatcher

_HTML_SNIFF = re.compile(r"(?i)<!doctype html|<html|<head[\s>]|<body[\s>]|<div[\s>]|<p[\s>]")


def bytes_to_text(data: bytes, content_type: str = "", url: str = "") -> str:
    """Dispatch on magic bytes, content-type and URL extension; fall back to text decode."""
    try:
        return fix_mojibake(_bytes_to_text(data, content_type, url))
    except Exception:
        return ""


def _bytes_to_text(data: bytes, content_type: str = "", url: str = "") -> str:
    try:
        if not data:
            return ""
        ct = (content_type or "").lower().split(";")[0].strip()
        ext = posixpath.splitext(urlparse(url or "").path.lower())[1]
        head = data[:1024]

        if b"%PDF-" in head[:1024] and (head.lstrip().startswith(b"%PDF") or ct == "application/pdf" or ext == ".pdf"):
            return pdf_to_text(data)
        if head.startswith(b"PK\x03\x04"):
            z = _open_zip(data)
            if z is None:
                return ""
            names = z.namelist()
            z.close()
            if "word/document.xml" in names:
                return docx_to_text(data)
            if "ppt/presentation.xml" in names:
                return pptx_to_text(data)
            return ""
        if ct == "application/pdf" or ext == ".pdf":
            return pdf_to_text(data)
        if b"\x00" in head and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
            return ""

        text = decode_text(data)
        s = text.lstrip()
        if s.startswith("WEBVTT") or ext in (".vtt", ".srt") or ct in ("text/vtt", "application/x-subrip"):
            return subtitles_to_text(text)
        if s.startswith("{") and (ext == ".ipynb" or '"cells"' in s[:20000]):
            nb = ipynb_to_text(text)
            if nb:
                return nb
        if "html" in ct or ext in (".htm", ".html", ".xhtml") or (
            ct in ("", "application/octet-stream") and _HTML_SNIFF.search(s[:1000])
        ) or (ct not in ("text/plain", "text/markdown") and ext not in (".txt", ".md") and s.startswith("<")
              and _HTML_SNIFF.search(s[:1000])):
            return html_to_text(text)[1]
        return text.strip()
    except Exception:
        return ""


# ----------------------------------------------------------------------------- language detection

_STOP = {
    "en": "the of and to in is that it for was on with as are this by be at from or have an not but they which you "
          "his had were their one all we can has there been if more when will would who so no",
    "es": "el la de que y en los las un una por con para es del se no su al lo como más pero sus le ya o fue este "
          "ha sí porque esta son entre cuando muy sin sobre también me hasta hay donde",
    "fr": "le la les de des du et en un une que qui dans pour pas sur au avec ce il elle est sont ne se plus par "
          "mais ou nous vous ils cette son sa ses été être",
    "de": "der die das und ist in den von zu mit sich des auf für nicht ein eine dem im als auch es an werden aus er "
          "hat dass sie nach wird bei einer um am sind noch wie einem über so zum",
    "pt": "o os as de do da dos das em um uma que e é para com não por mais se na no como mas foi ao ele tem à seu "
          "sua ou ser quando muito há nos já está eu também só pelo pela",
    "it": "il lo la i gli le di del della dei delle e che in un una per con non è sono da si come più ma al alla "
          "anche se ha nel nella ho lui lei questo",
    "nl": "de het een en van in is dat op te zijn voor met niet aan er maar om ook als dan bij nog uit wordt door "
          "over ze heeft was hij wel naar kan",
}
_STOP = {k: frozenset(v.split()) for k, v in _STOP.items()}
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)

_SCRIPTS = [
    ("kana", 0x3040, 0x30FF),
    ("hangul", 0xAC00, 0xD7AF),
    ("hangul", 0x1100, 0x11FF),
    ("han", 0x4E00, 0x9FFF),
    ("han", 0x3400, 0x4DBF),
    ("arabic", 0x0600, 0x06FF),
    ("devanagari", 0x0900, 0x097F),
    ("cyrillic", 0x0400, 0x04FF),
]
_SCRIPT_LANG = {"hangul": "ko", "han": "zh", "arabic": "ar", "devanagari": "hi", "cyrillic": "ru"}


def detect_lang(text: str) -> str:
    """ISO-639-1 guess ('' if unsure). Supports en es fr de pt it nl ru zh ja ko ar hi."""
    if not text:
        return ""
    words = _WORD.findall(text[:60000])[:3000]
    letters = "".join(words)
    total = len(letters)
    if total < 20:
        return ""
    counts: dict[str, int] = {}
    for ch in letters:
        o = ord(ch)
        if o < 0x0370:
            continue
        for name, lo, hi in _SCRIPTS:
            if lo <= o <= hi:
                counts[name] = counts.get(name, 0) + 1
                break
    if counts.get("kana", 0) / total > 0.1:
        return "ja"
    for name in ("hangul", "han", "arabic", "devanagari", "cyrillic"):
        if counts.get(name, 0) / total > 0.3:
            return _SCRIPT_LANG[name]
    toks = [w.lower() for w in words]
    if len(toks) < 8:
        return ""
    scores = sorted(((sum(1 for t in toks if t in sw), lang) for lang, sw in _STOP.items()), reverse=True)
    (s1, l1), (s2, _) = scores[0], scores[1]
    if s1 < 3 or s1 / len(toks) < 0.08 or s1 < 1.25 * s2:
        return ""
    return l1


# ----------------------------------------------------------------------------- boilerplate / references

def _bkey(s: str) -> str:
    return re.sub(r"\d", "#", _collapse(s).lower())


_PARA_SPLIT = re.compile(r"\n\s*\n")


def strip_boilerplate(texts: list[str], min_docs: int = 3, min_frac: float = 0.3) -> list[str]:
    """Drop short lines/paragraphs that repeat across many documents."""
    if len(texts) < min_docs:
        return list(texts)
    threshold = max(min_docs, min_frac * len(texts))
    df: dict[str, int] = {}
    for t in texts:
        keys = set()
        for para in _PARA_SPLIT.split(t or ""):
            if len(para.strip()) <= 200:
                keys.add(_bkey(para))
            for ln in para.split("\n"):
                if len(ln.strip()) <= 200:
                    keys.add(_bkey(ln))
        keys.discard("")
        for k in keys:
            df[k] = df.get(k, 0) + 1
    bad = {k for k, c in df.items() if c >= threshold}
    if not bad:
        return list(texts)
    out = []
    for t in texts:
        t = t or ""
        paras, changed = [], False
        for para in _PARA_SPLIT.split(t):
            if len(para.strip()) <= 200 and _bkey(para) in bad:
                changed = True
                continue
            kept = []
            for ln in para.split("\n"):
                if ln.strip() and len(ln.strip()) <= 200 and _bkey(ln) in bad:
                    changed = True
                    continue
                kept.append(ln)
            if any(k.strip() for k in kept):
                paras.append("\n".join(kept))
            elif para.strip():
                changed = True
        out.append("\n\n".join(paras).strip() if changed else t)
    return out


_REF_HEAD = re.compile(
    r"^[ \t]*(?:#+[ \t]*)?(?:(?:\d+|[IVX]+)[.)]?[ \t]+)?"
    r"(?:references?(?: list)?|bibliography|works cited|literature cited)[ \t]*:?[ \t]*$",
    re.I | re.M,
)
_ACK_HEAD = re.compile(
    r"^[ \t]*(?:#+[ \t]*)?(?:(?:\d+|[IVX]+)[.)]?[ \t]+)?acknowledge?ments?[ \t]*:?[ \t]*$", re.I | re.M
)
_YEAR = re.compile(r"\b(?:1[89]|20)\d\d[a-z]?\b")
_DOI = re.compile(r"doi\.org/|\bdoi:|\b10\.\d{4,9}/", re.I)
_BRACKET = re.compile(r"^\s*\[\d+\]", re.M)


def strip_references(text: str) -> str:
    """Cut a trailing references/bibliography section (and acknowledgements right before it)."""
    if not text:
        return text
    n = len(text)
    for m in reversed(list(_REF_HEAD.finditer(text))):
        if m.start() < 0.6 * n:
            break
        tail = text[m.end():]
        nonblank = [ln for ln in tail.split("\n") if ln.strip()]
        if not nonblank:
            continue
        score = len(_YEAR.findall(tail)) + len(_DOI.findall(tail)) + len(_BRACKET.findall(tail))
        if score < 3 or score < 0.15 * len(nonblank):
            continue
        head = text[: m.start()]
        acks = list(_ACK_HEAD.finditer(head))
        if acks:
            a = acks[-1]
            if len(head) - a.start() <= 1200:
                head = head[: a.start()]
        return head.rstrip() + ("\n" if head.strip() else "")
    return text


# ----------------------------------------------------------------------------- figure / caption noise

_CAPTION = re.compile(
    r"^\s*(?:fig(?:ure)?s?|table)\.?\s*(?:S?\d+[A-Za-z]?|[IVX]+)(?:\s*\([a-z]\))?\s*(?P<sep>[.:|\u2013\u2014-]|$)?\s*(?P<rest>.*)$",
    re.I,
)
_BODY_VERB = re.compile(
    r"(?i)^(?:shows?|showed|present|presents|lists?|summari[sz]es|gives?|illustrates?|compares?|reports?|depicts?|"
    r"displays?|provides?|contains?|and|or|is|are|was|were|can|has|have|also|in|of|to|for|with|from|that|as|"
    r"above|below|at|on|the|by)\b"
)
_STRAY = re.compile(r"^\s*(?:[*\u2020\u2021\u00a7\u00b6\u2022]|\d)\s*$")
_SENT_END = (".", "!", "?", ":", ";", '"', "\u201d", ")", "]")


def _is_caption(line: str) -> bool:
    s = line.strip()
    if len(s) > 200:
        return False
    m = _CAPTION.match(s)
    if not m:
        return False
    rest = m.group("rest").strip()
    if m.group("sep") or not rest:
        return True
    # no separator: "Table 4 Summary of results" (short, not a sentence)
    return len(s) <= 120 and rest[0].isupper() and not _BODY_VERB.match(rest) and not s.endswith((".", "!", "?"))


def _is_axis_junk(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 3:
        return False
    return sum(c.isdigit() for c in s) / len(s) > 0.5


def strip_figure_noise(text: str) -> str:
    """Drop short standalone caption lines, stray footnote markers and axis-label junk. Idempotent."""
    try:
        if not text:
            return text
        out: list[str] = []
        changed = False
        for ln in text.split("\n"):
            s = ln.strip()
            if s:
                prev = out[-1].strip() if out else ""
                mid_sentence = len(prev) >= 50 and not prev.endswith(_SENT_END)
                if _STRAY.match(s) or _is_axis_junk(s) or (_is_caption(s) and not mid_sentence):
                    changed = True
                    continue
            out.append(ln)
        if not changed:
            return text
        return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    except Exception:
        return text


# ----------------------------------------------------------------------------- license / rights detection

_LIC_VERB = re.compile(
    r"(?i)(?:licen[sc]ed?|distributed|released|published|available|made available|dedicated)\b[^.]{0,100}"
    r"\bunder\b[^.]{0,40}$|under\s+the\s+terms\s+of[^.]{0,60}$|licen[sc]e\s*(?:[:\-\u2013]\s*)?$|licen[sc]e\b[^.]{0,20}$"
)
_CC_URL = re.compile(r"(?i)creativecommons\.org/licenses/([a-z\-]+)/(\d\.\d)")
_CC_ZERO_URL = re.compile(r"(?i)creativecommons\.org/publicdomain/zero/")
_PD_MARK_URL = re.compile(r"(?i)creativecommons\.org/publicdomain/mark/")
_CC_NAME = re.compile(
    r"(?i)Creative\s+Commons\s+Attribution((?:[\s\-\u2013\u2014]*(?:Non-?\s?Commercial|No-?\s?Deriv(?:ative)?s?|"
    r"Share-?\s?Alike))*)(?:\s+(\d\.\d))?"
)
_CC_ABBR = re.compile(r"\bCC[\s\-]BY((?:[\s\-](?:NC|ND|SA))*)(?:[\s\-]?(\d\.\d))?\b", re.I)
_CC_ZERO = re.compile(r"\bCC0\b|Creative\s+Commons\s+Zero|CC\s+Zero", re.I)
_PUBLIC_DOMAIN = re.compile(
    r"(?i)\b(?:released|dedicated|placed|donated)\s+(?:in)?to\s+the\s+public\s+domain|"
    r"\b(?:is|are)\s+(?:now\s+)?in\s+the\s+public\s+domain|\bpublic\s+domain\s+(?:dedication|mark)"
)


def _head_tail(text: str, n: int = 3000) -> str:
    if len(text) <= 2 * n:
        return text
    return text[:n] + "\n\n" + text[-n:]


def _cc_label(mods: str, version: str | None) -> str:
    low = (mods or "").lower().replace("-", "").replace(" ", "")
    parts = ["BY"]
    for key, tag in (("noncommercial", "NC"), ("noderiv", "ND"), ("sharealike", "SA")):
        if key in low:
            parts.append(tag)
    for tag in ("nc", "nd", "sa"):
        if re.search(r"(?<![a-z])" + tag + r"(?![a-z])", (mods or "").lower()) and tag.upper() not in parts:
            parts.append(tag.upper())
    order = {"BY": 0, "NC": 1, "ND": 2, "SA": 3}
    parts.sort(key=lambda p: order[p])
    return "CC " + "-".join(parts) + (" " + version if version else "")


def _licensed_context(text: str, start: int) -> bool:
    return bool(_LIC_VERB.search(text[max(0, start - 150):start]))


def detect_license_in_text(text: str) -> str:
    """Explicit license statement in the first/last 3000 chars ('CC BY 4.0', 'CC0', 'public domain'; '' if none)."""
    try:
        if not text:
            return ""
        s = _head_tail(text)
        if _CC_ZERO_URL.search(s):
            return "CC0"
        m = _CC_URL.search(s)
        if m:
            kind = m.group(1).upper()
            if kind.startswith("BY"):
                return "CC " + kind + " " + m.group(2)
        if _PD_MARK_URL.search(s):
            return "public domain"
        for m in _CC_NAME.finditer(s):
            if _licensed_context(s, m.start()):
                return _cc_label(m.group(1), m.group(2))
        for m in _CC_ABBR.finditer(s):
            if _licensed_context(s, m.start()):
                return _cc_label(m.group(1), m.group(2))
        for m in _CC_ZERO.finditer(s):
            if _licensed_context(s, m.start()) or re.search(r"(?i)dedicat|waive", s[max(0, m.start() - 150):m.end() + 150]):
                return "CC0"
        if _PUBLIC_DOMAIN.search(s):
            return "public domain"
        return ""
    except Exception:
        return ""


_RIGHTS = re.compile(
    r"(?i)\ball\s+rights\s+reserved\b|no\s+part\s+of\s+this\s+(?:publication|book|work|article|document|"
    r"journal)\s+may\s+be\s+(?:reproduced|copied|transmitted|reprinted)|\bmay\s+not\s+be\s+(?:reproduced|copied|"
    r"redistributed)\b"
)


def has_rights_reserved(text: str) -> bool:
    """True for 'All rights reserved' / 'may not be reproduced' style notices (head/tail), unless licensed."""
    try:
        if not text:
            return False
        s = _head_tail(text)
        return bool(_RIGHTS.search(s)) and not detect_license_in_text(text)
    except Exception:
        return False


# ----------------------------------------------------------------------------- web boilerplate detector

_WEB_SIGNALS: dict[str, re.Pattern] = {
    "cookie": re.compile(
        r"(?i)we use cookies|this (?:web)?site uses cookies|accept (?:all )?cookies|cookie (?:policy|settings|"
        r"preferences|notice|consent|banner)|manage cookies|cookies? (?:and|&) (?:similar|tracking)"
    ),
    "js": re.compile(
        r"(?i)enable javascript|javascript (?:is )?(?:disabled|required|must be)|requires? javascript|"
        r"turn on javascript"
    ),
    "newsletter": re.compile(
        r"(?i)subscribe to our (?:news)?letter|sign up for (?:our|the) (?:news)?letter|join our mailing list|"
        r"subscribe (?:now|today)|enter your email"
    ),
    "signin": re.compile(
        r"(?i)(?:sign|log) in to (?:continue|view|read|access)|please (?:sign|log) in|create (?:a free )?account to|"
        r"subscribe to (?:read|continue)"
    ),
    "skip": re.compile(r"(?i)skip to (?:main )?(?:content|navigation)|jump to (?:content|navigation)"),
    "privacy": re.compile(
        r"(?i)privacy (?:policy|notice|statement)|terms (?:of use|of service|and conditions)|do not sell my"
    ),
    "notfound": re.compile(
        r"(?i)page not found|404 (?:error|not found)|error 404|the page you (?:are looking for|requested)|"
        r"(?:doesn.t|does not) exist"
    ),
    "social": re.compile(r"(?i)follow us on|share on (?:facebook|twitter|linkedin)|share this (?:article|page|post)"),
    "consent": re.compile(r"(?i)accept all|reject all|i agree|allow all|got it!?$"),
}
_STRONG_WEB = ("js", "notfound", "signin")


def looks_web_boilerplate(text: str) -> bool:
    """True when a chunk/page is dominated by cookie banners, nav lists, sign-in walls, 404 text etc."""
    try:
        if not text or not text.strip():
            return False
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        words = len(text.split())
        hit = {name for name, rx in _WEB_SIGNALS.items() if rx.search(text)}
        sig_lines = sum(1 for ln in lines if len(ln) <= 300 and any(rx.search(ln) for rx in _WEB_SIGNALS.values()))
        frac = sig_lines / max(1, len(lines))
        if len(hit) >= 3:
            return True
        if len(hit) >= 2 and (frac >= 0.25 or words < 150):
            return True
        if any(h in hit for h in _STRONG_WEB) and words < 120:
            return True
        if len(hit) >= 1 and frac >= 0.5 and len(lines) >= 2:
            return True
        short = sum(1 for ln in lines if len(ln.split()) <= 3 and len(ln) <= 30)
        if len(lines) >= 10 and short / len(lines) >= 0.8 and words / len(lines) < 4:
            return True
        return False
    except Exception:
        return False

