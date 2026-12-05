"""Get the actual documents: open-access paper PDFs and free university course materials.

* Papers: the doc's own open-access PDF link, arXiv's PDF for arXiv papers, or (with UNPAYWALL_EMAIL) Unpaywall.
* Courses:
    MIT OpenCourseWare - relevant courses come from MIT's public Learn API; each course's "download" page lists
                         every resource grouped by section (Lecture Notes, Readings, Assignments, Exams ...).
    Stanford Engineering Everywhere - 18 free courses; handouts are grouped under headings on the course page.
  Videos are skipped; documents (PDF, slides, notebooks, code) are kept.

Politeness: robots.txt is honoured including Crawl-delay (arXiv asks for 15 s between requests), one request at a
time per host, and every file is size-capped.
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from . import net
from .config import USER_AGENT

log = logging.getLogger("infocollector.documents")

MAX_FILE_MB = 60
KEEP_EXT = {"pdf", "ppt", "pptx", "doc", "docx", "txt", "md", "ipynb", "py", "m", "r", "zip", "tex", "csv"}
MAX_ZIP_MB = 25          # small code/lab zips only; whole-course archives can be gigabytes
_PDF_MAGIC = b"%PDF"


# ------------------------------------------------------------------ fetching

def _honour_crawl_delay(url: str) -> None:
    p = urllib.parse.urlparse(url)
    rp = net._robots.get(f"{p.scheme}://{p.netloc}")
    try:
        cd = rp.crawl_delay(USER_AGENT) if rp else None
    except Exception:
        cd = None
    if cd:
        net.set_host_delay(p.netloc, max(float(cd), net._host_delay(p.netloc)))


def fetch_file(url: str, max_mb: float = MAX_FILE_MB) -> tuple[bytes, str]:
    """Download one file politely. Returns (bytes, extension). Raises on refusal, error or wrong content."""
    if not net.robots_allows(url):
        raise PermissionError("robots.txt does not allow this download")
    _honour_crawl_delay(url)
    r = net.get(url, cache=False, max_bytes=int(max_mb * 1024 * 1024), timeout=90, retries=2)
    data = r.content
    ctype = r.headers.get("content-type", "").lower()
    ext = _ext_from(url, ctype, data)
    if ext == "html":
        raise ValueError("got a web page, not a document")
    if ext == "pdf" and not data.startswith(_PDF_MAGIC):
        raise ValueError("not a real PDF (probably a login or paywall page)")
    return data, ext


def _ext_from(url: str, ctype: str, data: bytes) -> str:
    if data[:4] == _PDF_MAGIC or "pdf" in ctype:
        return "pdf"
    if "html" in ctype or data.lstrip()[:15].lower().startswith((b"<!doctype", b"<html")):
        return "html"
    path_ext = urllib.parse.urlparse(url).path.rsplit(".", 1)
    return path_ext[1].lower()[:6] if len(path_ext) == 2 else "bin"


# ------------------------------------------------------------------ papers

_ARXIV = re.compile(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/[0-9]{7})(v\d+)?", re.I)
_ARXIV_DOI = re.compile(r"10\.48550/arxiv\.([0-9]{4}\.[0-9]{4,5})", re.I)


def paper_pdf_urls(url: str, pdf_url: str = "") -> list[str]:
    """Candidate PDF links for a paper, best first (non-arXiv open-access copies first: arXiv asks for 15 s gaps)."""
    out: list[str] = []
    if pdf_url and pdf_url.startswith("http"):
        out.append(pdf_url)
    m = _ARXIV.search(url) or _ARXIV.search(pdf_url or "")
    aid = m.group(1) if m else (_ARXIV_DOI.search(url).group(1) if _ARXIV_DOI.search(url) else "")
    if not aid and pdf_url:
        m2 = _ARXIV_DOI.search(pdf_url)
        aid = m2.group(1) if m2 else ""
    if aid:
        out.append(f"https://arxiv.org/pdf/{aid}")
    doi = re.search(r"(10\.\d{4,9}/[^\s?#]+)", url)
    if doi and not aid:
        from .papers import resolve_oa_pdf

        oa = resolve_oa_pdf(doi.group(1))
        if oa:
            out.append(oa)
    arxiv_last = [u for u in out if "arxiv.org" not in u] + [u for u in out if "arxiv.org" in u]
    return list(dict.fromkeys(arxiv_last))


# ------------------------------------------------------------------ courses

@dataclass
class Course:
    title: str
    url: str
    institution: str           # "MIT OCW" | "Stanford SEE"
    code: str = ""
    term: str = ""
    description: str = ""
    license: str = ""

    @property
    def folder(self) -> str:
        if self.institution == "NPTEL":  # numeric ids mean nothing to people; the institute does
            return f"NPTEL - {self.title}" + (f" ({self.term})" if self.term else "")
        bits = [self.institution, "-", f"{self.code} {self.title}".strip()]
        return " ".join(bits) + (f" ({self.term})" if self.term else "")


@dataclass
class CourseFile:
    section: str
    title: str
    url: str
    ext: str
    size_hint: str = ""
    extra: dict = field(default_factory=dict)


def _words(s: str) -> set[str]:
    stop = {"and", "the", "of", "for", "to", "in", "a", "an", "on", "with", "introduction", "intro", "course"}
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 1 and w not in stop}


def find_ocw_courses(topic: str, n: int = 2) -> list[Course]:
    """Relevant MIT OCW courses via MIT Learn's public search API."""
    r = net.get("https://api.learn.mit.edu/api/v1/learning_resources_search/",
                params={"q": topic, "offered_by": "ocw", "resource_type": "course", "limit": max(12, n * 6)},
                timeout=30).json()
    want = _words(topic)
    out = []
    ranked = []
    for pos, x in enumerate(r.get("results") or []):
        tw = _words(x.get("title") or "")
        overlap = len(want & tw)
        # a course titled like the topic ("Machine Learning") beats a niche one ("ML for Healthcare")
        score = overlap * 2 - 0.4 * len(tw - want) + (0.6 if "introduction" in (x.get("title") or "").lower() else 0)
        ranked.append((-score, pos, x))
    for _, _, x in sorted(ranked, key=lambda t: (t[0], t[1])):
        url = x.get("url") or ""
        if "ocw.mit.edu/courses/" not in url:
            continue
        title = x.get("title") or ""
        text = f"{title} {' '.join(t.get('name', '') for t in x.get('topics') or [])} {x.get('description') or ''}"
        if want and not (want & _words(text)):
            continue  # search can drift; insist on at least one shared word with the topic
        run = (x.get("runs") or [{}])[0] or {}
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        code = (x.get("readable_id") or "").split("+")[0] or slug.split("-")[0]
        code = re.sub(r"^(\d+)-(\w+)$", r"\1.\2", code)
        term = " ".join(filter(None, [run.get("semester"), str(run.get("year") or "")])).strip()
        out.append(Course(title=title, url=url if url.endswith("/") else url + "/", institution="MIT OCW",
                          code=code.upper() if code[:1].isdigit() else code, term=term,
                          description=(x.get("description") or "")[:400], license="CC BY-NC-SA 4.0"))
        if len(out) >= n:
            break
    return out


def ocw_course_files(course: Course) -> list[CourseFile]:
    """Every downloadable document on an OCW course, grouped by the sections of its 'download' page."""
    html = net.get(course.url + "download/", timeout=45).text
    soup = BeautifulSoup(html, "html.parser")
    main = soup.find("main") or soup
    files: list[CourseFile] = []
    section = "Course materials"
    seen: set[str] = set()
    for el in main.find_all(["h2", "h3", "h4", "a"]):
        if el.name != "a":
            section = el.get_text(" ", strip=True) or section
            continue
        href = el.get("href") or ""
        path = urllib.parse.urlparse(href).path.lower()
        ext = path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
        if ext not in KEEP_EXT or section.lower() in ("download",):
            continue
        url = urllib.parse.urljoin(course.url, href)
        if url in seen:
            continue
        seen.add(url)
        # the human title is the neighbouring '/resources/...' link in the same list item
        holder = el.find_parent(["li", "tr", "div"]) or el.parent
        title = ""
        for a in holder.find_all("a", href=True) if holder else []:
            if "/resources/" in a["href"]:
                title = a.get_text(" ", strip=True)
                break
        if not title:
            raw = urllib.parse.unquote(urllib.parse.urlparse(href).path.rsplit("/", 1)[-1])
            title = re.sub(r"^[0-9a-f]{32}_", "", raw).rsplit(".", 1)[0].replace("_", " ")
        files.append(CourseFile(section=section, title=title, url=url, ext=ext,
                                size_hint=el.get_text(" ", strip=True)))
    return files


_SEE_INDEX = "https://see.stanford.edu/Course"


def find_see_courses(topic: str, n: int = 1) -> list[Course]:
    soup = BeautifulSoup(net.get(_SEE_INDEX, timeout=30).text, "html.parser")
    want = _words(topic)
    scored = []
    seen = set()
    for a in soup.select("a[href^='/Course/']"):
        title = a.get_text(" ", strip=True)
        code = a["href"].rsplit("/", 1)[-1]
        if not title or code in seen:
            continue
        seen.add(code)
        overlap = len(want & _words(f"{title} {code}"))
        # "reinforcement learning" must not match "Machine Learning" on the word "learning" alone
        if overlap and overlap >= min(2, len(want)):
            scored.append((overlap, Course(title=title, url=f"https://see.stanford.edu/Course/{code}",
                                           institution="Stanford SEE", code=code, license="CC BY-NC-SA 4.0")))
    scored.sort(key=lambda t: -t[0])
    return [c for _, c in scored[:n]]


def see_course_files(course: Course) -> list[CourseFile]:
    soup = BeautifulSoup(net.get(course.url, timeout=45).text, "html.parser")
    files, section, seen = [], "Handouts", set()
    for el in soup.find_all(["h2", "h3", "h4", "a"]):
        if el.name != "a":
            t = el.get_text(" ", strip=True)
            if t and len(t) < 60 and not t.lower().startswith(("stanford", "course details", "instructor")):
                section = t
            continue
        href = el.get("href") or ""
        path = urllib.parse.urlparse(href).path
        ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
        if ext not in KEEP_EXT or "allmaterials" in path.lower():
            continue
        url = urllib.parse.urljoin(course.url, href)
        if url in seen:
            continue
        seen.add(url)
        name = el.get_text(" ", strip=True)
        stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        generic = name.lower() in ("here", "click here", "link", "download", "pdf", "this", "slides", "file", "")
        title = name if not generic and not name.lower().endswith(f".{ext}") else stem.replace("-", " ").replace("_", " ")
        files.append(CourseFile(section=section, title=title, url=url, ext=ext))
    return files




# ------------------------------------------------------------------ NPTEL (IITs & IISc)
# Public, robots-allowed endpoints: the course list page, /api/downloads/<id> (assignments, lecture-note
# archives, e-books, transcripts) and the SvelteKit data feed /courses/<id>/__data.json (weeks and lessons).
# Google Drive links (most e-books) are skipped: drive.google.com's robots.txt disallows automated downloads.
# English transcripts are only listed for signed-in users, so they are usually absent here.

_NPTEL = "https://nptel.ac.in"


def find_nptel_courses(topic: str, n: int = 1) -> list[Course]:
    soup = BeautifulSoup(net.get(f"{_NPTEL}/courses", timeout=60).text, "html.parser")  # cached for a day by net
    want = _words(topic)
    scored = []
    seen: set[str] = set()
    for a in soup.select("a[href^='/courses/']"):
        cid = a["href"].rsplit("/", 1)[-1]
        if not cid.isdigit() or cid in seen:
            continue
        seen.add(cid)
        name_el = a.select_one(".name")
        title = re.sub(r"^NOC\s*:\s*", "", (name_el.get_text(" ", strip=True) if name_el else a.get_text(" ", strip=True)))
        tw = _words(title)
        overlap = len(want & tw)
        if not overlap or (len(want) > 1 and overlap < min(2, len(want))):
            continue
        spans = a.select(".meta-data span")
        inst = spans[-1].get_text(" ", strip=True) if spans else ""
        score = overlap * 2 - 0.4 * len(tw - want) + (0.6 if "introduction" in title.lower() else 0)
        scored.append((-score, len(scored), Course(
            title=title, url=f"{_NPTEL}/courses/{cid}", institution="NPTEL", code=cid, term=inst,
            description=(a.select_one(".discipline").get_text(" ", strip=True) if a.select_one(".discipline") else ""),
            license="not stated by NPTEL (check nptel.ac.in terms)")))
    scored.sort(key=lambda t: (t[0], t[1]))
    return [c for _, _, c in scored[:n]]


def _devalue(data: list, i: int, depth: int = 0):
    """Resolve SvelteKit's flattened 'devalue' payload: containers hold indexes into `data`."""
    if depth > 40 or not isinstance(i, int) or i < 0 or i >= len(data):
        return None
    v = data[i]
    if isinstance(v, dict):
        return {k: _devalue(data, j, depth + 1) for k, j in v.items()}
    if isinstance(v, list):
        return [_devalue(data, j, depth + 1) for j in v]
    return v


def nptel_outline(course: Course) -> list[dict]:
    """[{'week': 'Week 1', 'lessons': [{'name': ..., 'youtube': ...}]}] from the course's public data feed."""
    try:
        doc = net.get(f"{course.url}/__data.json", timeout=45).json()
    except Exception:
        return []
    for node in doc.get("nodes") or []:
        data = (node or {}).get("data") if isinstance(node, dict) else None
        if not isinstance(data, list) or not data or not isinstance(data[0], dict) or "courseOutline" not in data[0]:
            continue
        outline = _devalue(data, data[0]["courseOutline"]) or {}
        out = []
        for unit in outline.get("units") or []:
            if not isinstance(unit, dict):
                continue
            lessons = [dict(name=ls.get("name") or "", youtube=ls.get("youtube_id") or "")
                       for ls in unit.get("lessons") or [] if isinstance(ls, dict)]
            out.append(dict(week=unit.get("name") or "", lessons=lessons))
        if out:
            return out
    return []


def _outline_markdown(course: Course, outline: list[dict]) -> bytes:
    lines = [f"# {course.title}", "", f"- Institute: {course.term or 'NPTEL'}", f"- Course page: {course.url}",
             f"- Licence: {course.license}", ""]
    for w in outline:
        lines.append(f"## {w['week']}")
        for i, ls in enumerate(w["lessons"], 1):
            yt = f" - https://www.youtube.com/watch?v={ls['youtube']}" if ls["youtube"] else ""
            lines.append(f"{i}. {ls['name']}{yt}")
        lines.append("")
    return "\n".join(lines).encode("utf-8")


def nptel_course_files(course: Course) -> list[CourseFile]:
    files: list[CourseFile] = []
    outline = nptel_outline(course)
    if outline:
        files.append(CourseFile(section="", title="Course outline", url=f"{course.url}#outline", ext="md",
                                extra={"data": _outline_markdown(course, outline)}))
    try:
        d = (net.get(f"{_NPTEL}/api/downloads/{course.code}", timeout=45).json() or {}).get("data") or {}
    except Exception:
        return files
    seen: set[str] = set()

    def add(section: str, title: str, url: str | None):
        if not url or url in seen or "drive.google.com" in url:
            return
        path = urllib.parse.urlparse(url).path
        ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
        if ext not in KEEP_EXT:
            return
        seen.add(url)
        files.append(CourseFile(section=section, title=title.replace("_", " "), url=url, ext=ext))

    for a in d.get("assignments") or []:
        cat = (a.get("category") or "").lower()
        add("Lecture Notes" if cat.startswith("lecture") else "Assignments", a.get("title") or "assignment", a.get("url"))
    for t in d.get("transcripts") or []:
        for x in t.get("downloads") or []:
            if (x.get("language") or "").lower() == "english":
                add("Transcripts", t.get("title") or "transcript", x.get("url"))
    for b in d.get("books") or []:
        if (b.get("title") or "").lower() == "english":
            add("Books", f"{course.title} (e-book)", b.get("url"))
    return files


COURSE_SOURCES = ("MIT OCW", "Stanford SEE", "NPTEL")


def find_courses(topic: str, n: int, sources=COURSE_SOURCES) -> list[Course]:
    """Free courses for a topic, searched on all sources at once: up to n from MIT OCW, and the best match from
    Stanford SEE and NPTEL when they have one."""
    from concurrent.futures import ThreadPoolExecutor

    finders = {"MIT OCW": lambda: find_ocw_courses(topic, n), "Stanford SEE": lambda: find_see_courses(topic, 1),
               "NPTEL": lambda: find_nptel_courses(topic, 1)}
    out: list[Course] = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = {name: ex.submit(finders[name]) for name in sources if name in finders}
        for name, f in futs.items():
            try:
                out += f.result()
            except Exception as e:
                log.warning("%s course search failed: %s", name, e)
    return out


_ORDER = re.compile(r"(?:lecture|lec|week|session|chapter|unit|module|part|notes?|quiz|exam|problem set|pset|"
                    r"assignment|homework|hw|lab|recitation)\s*#?\s*(\d+)", re.I)


def _order_key(f: CourseFile, pos: int) -> tuple:
    """Sort files inside a section by their lecture/week/assignment number, keeping page order otherwise."""
    m = _ORDER.search(f.title) or re.search(r"(\d+)", f.title)
    return (int(m.group(1)) if m else 10**6, pos)


def course_files(course: Course) -> list[CourseFile]:
    files = {"MIT OCW": ocw_course_files, "NPTEL": nptel_course_files}.get(course.institution, see_course_files)(course)
    sections: dict[str, list[tuple[int, CourseFile]]] = {}
    for i, f in enumerate(files):
        sections.setdefault(f.section, []).append((i, f))
    out: list[CourseFile] = []
    for items in sections.values():  # sections keep their page order; files inside are sorted naturally
        out += [f for i, f in sorted(items, key=lambda t: _order_key(t[1], t[0]))]
    return out


_KIND = [("lecture-notes", ("lecture note", "notes", "handout")), ("slides", ("slide",)),
         ("assignment", ("assignment", "problem set", "homework", "lab", "pset")), ("exam", ("exam", "quiz", "midterm", "final")),
         ("reading", ("reading",)), ("recitation", ("recitation", "tutorial", "review")),
         ("transcript", ("transcript",)), ("syllabus", ("syllabus", "schedule", "calendar"))]


def kind_of(section: str, title: str, ext: str) -> str:
    hay = f"{section} {title}".lower()
    for kind, keys in _KIND:
        if any(k in hay for k in keys):
            return kind
    return "code" if ext in ("py", "ipynb", "m", "r", "zip") else "course-material"
