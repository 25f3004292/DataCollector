"""What document text may be sent to the AI, and the rules the user accepted.

On the Gemini free tier Google uses submitted content to improve its products and human reviewers may read it.
Sending the full text of NonCommercial or all-rights-reserved documents there can go beyond what their licences
allow, so by default (ai_text_policy = "open-only") only CC0 / public-domain / CC BY / CC BY-SA documents go out
in full; for everything else the AI sees just the title and a short abstract. Users on a paid key can choose "all".
See USAGE_RULES.md section 3.
"""

from __future__ import annotations

import json
import time

from .. import config, llm

RULES_VERSION = 2  # 2: simple welcome screen with licence terms
OPEN_FOR_AI = frozenset({"cc0", "public-domain", "cc-by", "cc-by-sa"})
POLICIES = ("open-only", "all")


def ai_text_policy() -> str:
    p = str(config.get("ai_text_policy") or "open-only").lower()
    return p if p in POLICIES else "open-only"


def restricted() -> bool:
    """True when full text must be limited to openly licensed documents (Gemini + 'open-only')."""
    return ai_text_policy() == "open-only" and llm.provider() == "gemini"


def full_text_allowed(license_raw: str | None) -> bool:
    if not restricted():
        return True
    from ..corpus import normalize_license

    return normalize_license(license_raw) in OPEN_FOR_AI


# ---------------------------------------------------------------- rules acceptance

def _consent_path():
    return config.HOME / "consent.json"


def consent() -> dict:
    try:
        d = json.loads(_consent_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    accepted = d.get("version") == RULES_VERSION
    return dict(version=RULES_VERSION, accepted=accepted, accepted_at=d.get("accepted_at") if accepted else None)


def accept() -> dict:
    p = _consent_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"version": RULES_VERSION, "accepted_at": time.time()}), encoding="utf-8")
    return consent()
