"""Registry of 20 institute / research-lab sites handled by the layout-aware browser agent.

Fields:
    start        URL the agent starts from. "{q}" is replaced by the URL-encoded topic.
    login        "none" | "optional" | "required"  (required/optional -> run `infocollector login <site>` once)
    login_url    where `login` opens the browser
    allow        extra hostnames the agent may follow links to (start host is always allowed)
    license      what the site states about reuse - check before training on it
    hint         one line of site-specific guidance given to the agent
    delay        optional minimum seconds between requests to the site's hosts (0 = default)

Start URLs and hints are best-effort: sites redesign often, which is exactly why the agent reads the
live layout instead of relying on hard-coded selectors. Run `infocollector sites --check` to see
which start pages currently load.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


@dataclass(frozen=True)
class Site:
    name: str
    org: str
    start: str
    login: str = "none"
    login_url: str = ""
    allow: tuple[str, ...] = ()
    license: str = "check site terms"
    hint: str = ""
    kind: str = "courses"  # courses | research
    delay: float = 0.0  # min seconds between requests to this site's hosts; 0 = global default


SITES: dict[str, Site] = {s.name: s for s in [
    # ---------------------------------------------------------------- universities: courses
    Site("mit-ocw", "MIT OpenCourseWare", "https://ocw.mit.edu/search/?q={q}",
         license="CC BY-NC-SA 4.0",
         hint="Course pages have 'Lecture Notes', 'Readings', 'Assignments', 'Video Lectures' sections; "
              "PDFs live under /courses/<id>/resources/ and /courses/<id>/pages/."),
    Site("stanford-see", "Stanford Engineering Everywhere", "https://see.stanford.edu/Course",
         license="CC BY-NC-SA 4.0",
         hint="Each course has 'Lectures', 'Handouts', 'Assignments'; transcripts and handouts are PDFs/HTML."),
    Site("stanford-online", "Stanford Online", "https://online.stanford.edu/free-courses",
         login="optional", login_url="https://online.stanford.edu/user/login",
         hint="Catalog of free courses; many link out to edX/Coursera/YouTube. Prefer pages with syllabus or notes."),
    Site("harvard-online", "Harvard Online Learning", "https://pll.harvard.edu/catalog/free",
         login="optional", allow=("www.edx.org", "learning.edx.org"),
         hint="Free course catalog; course content is usually hosted on edX (needs login)."),
    Site("edx", "edX (MIT, Harvard, Berkeley, ...)", "https://www.edx.org/search?q={q}",
         login="required", login_url="https://authn.edx.org/login",
         allow=("learning.edx.org", "courses.edx.org"),
         hint="Course content is at learning.edx.org after enrolling (free audit track). "
              "'Enroll' / 'Audit this course' buttons start access."),
    Site("yale-oyc", "Open Yale Courses", "https://oyc.yale.edu/courses",
         license="CC BY-NC-SA 3.0",
         hint="Each course has per-lecture pages with transcripts (HTML) and syllabus."),
    Site("cmu-oli", "CMU Open Learning Initiative", "https://oli.cmu.edu/",
         login="required", login_url="https://proton.oli.cmu.edu/session/new",
         hint="Free independent-learner courses need an account; course content is interactive HTML."),
    Site("nptel", "NPTEL (IITs & IISc)", "https://nptel.ac.in/courses",
         login="optional", allow=("onlinecourses.nptel.ac.in", "archive.nptel.ac.in"),
         license="not stated by NPTEL (check nptel.ac.in terms)",
         hint="Course pages list weeks/modules; lecture PDFs and transcripts are under 'Downloads'."),
    Site("caltech-lfd", "Caltech - Learning From Data", "https://work.caltech.edu/telecourse",
         hint="Single ML course: lecture slides (PDF) and homework PDFs linked from the lectures table."),
    Site("openlearn", "The Open University - OpenLearn", "https://www.open.edu/openlearn/free-courses/full-catalogue",
         login="optional", login_url="https://www.open.edu/openlearn/my-openlearn", license="CC BY-NC-SA 4.0 (most)",
         hint="Course text is on-page HTML split into sections; 'Download this course' offers PDF/Word/ePub."),
    Site("cambridge-cl", "University of Cambridge - Computer Lab", "https://www.cl.cam.ac.uk/teaching/",
         hint="Per-year course pages link lecture notes and slides (mostly PDFs)."),
    Site("uw-cse", "University of Washington CSE", "https://courses.cs.washington.edu/courses/",
         hint="Directory of course sites; each quarter's site has lectures/slides/notes, often PDF."),
    Site("cmu-ml-blog", "CMU Machine Learning Blog", "https://blog.ml.cmu.edu/",
         kind="research", hint="Blog posts summarize papers; link to arXiv PDFs."),
    # ---------------------------------------------------------------- research labs
    Site("bair", "Berkeley AI Research (BAIR) Blog", "https://bair.berkeley.edu/blog/",
         kind="research", hint="Post pages explain a paper and link to arXiv."),
    Site("stanford-hai", "Stanford HAI", "https://hai.stanford.edu/research",
         kind="research", hint="Research pages, policy briefs and the AI Index report (PDF)."),
    Site("deepmind", "Google DeepMind", "https://deepmind.google/research/publications/",
         kind="research", allow=("arxiv.org", "storage.googleapis.com"),
         hint="Publication list links to paper PDFs or arXiv; use the on-page search/filter."),
    Site("google-research", "Google Research", "https://research.google/pubs/?q={q}",
         kind="research", allow=("arxiv.org", "storage.googleapis.com"),
         hint="Publications database; each entry links a PDF."),
    Site("openai", "OpenAI Research", "https://openai.com/research/index/",
         kind="research", allow=("cdn.openai.com", "arxiv.org"),
         hint="Research index; posts link to papers (cdn.openai.com PDFs or arXiv)."),
    Site("anthropic", "Anthropic Research", "https://www.anthropic.com/research",
         kind="research", allow=("arxiv.org", "transformer-circuits.pub", "assets.anthropic.com"),
         hint="Research posts; interpretability work lives on transformer-circuits.pub."),
    Site("microsoft-research", "Microsoft Research", "https://www.microsoft.com/en-us/research/search/?q={q}",
         kind="research", allow=("arxiv.org",),
         hint="Search results include publications; publication pages have a 'Download' / PDF link."),
]}

assert len(SITES) == 20, len(SITES)

_log = logging.getLogger(__name__)
_SITE_FIELDS = {"name", "org", "start", "login", "login_url", "allow", "license", "hint", "kind", "delay"}


def parse_user_sites(data: dict) -> list[tuple[Site, bool]]:
    """Validate parsed TOML (`[[site]]` tables) -> [(Site, override)]. Bad entries are skipped with a warning."""
    out = []
    for i, entry in enumerate(data.get("site", []) if isinstance(data, dict) else []):
        try:
            if not isinstance(entry, dict):
                raise ValueError("not a table")
            name, start = entry.get("name"), entry.get("start")
            if not isinstance(name, str) or not name.strip():
                raise ValueError("missing 'name'")
            if not isinstance(start, str) or urlparse(start).scheme not in ("http", "https") \
                    or not urlparse(start).netloc:
                raise ValueError("'start' must be an http(s) URL")
            kw = {k: v for k, v in entry.items() if k in _SITE_FIELDS}
            kw["name"] = name.strip()
            kw.setdefault("org", kw["name"])
            if kw.get("login", "none") not in ("none", "optional", "required"):
                raise ValueError("'login' must be none|optional|required")
            if kw.get("kind", "courses") not in ("courses", "research"):
                raise ValueError("'kind' must be courses|research")
            allow = kw.get("allow", ())
            if isinstance(allow, str) or not all(isinstance(a, str) for a in allow):
                raise ValueError("'allow' must be a list of hostnames")
            kw["allow"] = tuple(allow)
            for k in ("org", "login", "login_url", "license", "hint", "kind"):
                if k in kw and not isinstance(kw[k], str):
                    raise ValueError(f"'{k}' must be a string")
            if "delay" in kw:
                d = kw["delay"]
                if isinstance(d, bool) or not isinstance(d, (int, float)) or not 0 <= d <= 3600:
                    raise ValueError("'delay' must be a number of seconds between 0 and 3600")
                kw["delay"] = float(d)
            out.append((Site(**kw), entry.get("override") is True))
        except (ValueError, TypeError) as e:
            _log.warning("sites.toml entry #%d skipped: %s", i + 1, e)
    return out


def load_user_sites(path=None) -> dict[str, Site]:
    """Read user-defined sites from `<HOME>/sites.toml`. Returns name -> Site (override flag already applied
    by `merge_user_sites`; here only valid entries are returned)."""
    return {s.name: s for s, _ in _load_entries(path)}


def _load_entries(path=None) -> list[tuple[Site, bool]]:
    try:
        if path is None:
            from . import config

            path = Path(config.HOME) / "sites.toml"
        path = Path(path)
        if not path.is_file():
            return []
        import tomllib

        with open(path, "rb") as f:
            return parse_user_sites(tomllib.load(f))
    except Exception as e:  # unreadable file / bad TOML / no tomllib: built-ins still work
        _log.warning("could not load user sites: %s", e)
        return []


def merge_user_sites(path=None) -> None:
    for site, override in _load_entries(path):
        if site.name not in SITES or override:
            SITES[site.name] = site
        else:
            _log.warning("user site '%s' ignored: built-in exists (set override = true)", site.name)


merge_user_sites()
