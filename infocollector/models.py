from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Document:
    """One collected item: a paper, lecture notes, a course page, slides..."""

    url: str
    title: str
    source: str                      # e.g. "arxiv", "mit-ocw"
    text: str = ""                   # full text (abstract if full text unavailable)
    summary: str = ""                # abstract / short description
    authors: list[str] = field(default_factory=list)
    published: str = ""              # ISO date if known
    kind: str = "paper"              # paper | lecture-notes | slides | course | video-transcript | page
    categories: list[str] = field(default_factory=list)  # source-native subject tags
    license: str = ""                # license if the source reports one (matters for training!)
    pdf_url: str = ""
    citations: int | None = None
    score: float | None = None       # relevance/value score from the ranker (0-10)
    tier: str = ""                   # fundamental | frontier | survey | applied (from ranker)
    lang: str = ""                   # ISO 639-1 code if detected
    quality: float | None = None     # text-quality score 0-1 (see quality.py)
    text_status: str = ""            # "full" | "abstract" ("" = decided by the store on add)
