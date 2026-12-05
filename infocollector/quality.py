"""Cheap, deterministic text-quality score (0..1) to spot garbage extractions (bad PDFs, boilerplate, spam)."""

from __future__ import annotations

import re

_WORD = re.compile(r"[A-Za-z]+")
_SENT = re.compile(r"[.!?]+(?:\s|$)")


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def _band(x: float, lo: float, hi: float, soft: float) -> float:
    """1.0 inside [lo, hi], falling linearly to 0 over `soft` outside."""
    if lo <= x <= hi:
        return 1.0
    d = lo - x if x < lo else x - hi
    return _clamp(1 - d / soft)


def quality_report(text: str) -> dict:
    """Per-component scores (each 0..1, higher = better) plus the final 'score'."""
    n = len(text or "")
    if n == 0:
        return {"length": 0.0, "alpha": 0.0, "symbols": 0.0, "word_len": 0.0, "sent_len": 0.0, "repetition": 0.0,
                "short_lines": 0.0, "printable": 0.0, "chars": 0, "score": 0.0}
    nonspace = sum(1 for c in text if not c.isspace()) or 1
    alpha = sum(1 for c in text if c.isalpha())
    digits = sum(1 for c in text if c.isdigit())
    nonprint = sum(1 for c in text if not c.isprintable() and c not in "\n\r\t")
    symbols = nonspace - alpha - digits

    words = _WORD.findall(text)
    lw = [w.lower() for w in words]
    avg_wl = sum(map(len, words)) / len(words) if words else 0.0
    sents = max(1, len(_SENT.findall(text)))
    avg_sl = len(words) / sents

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) >= 5:
        uniq_lines = len(set(lines)) / len(lines)
        short = sum(1 for ln in lines if len(ln) < 20) / len(lines)
    else:
        uniq_lines, short = 1.0, 0.0
    tri = list(zip(lw, lw[1:], lw[2:]))
    uniq_tri = len(set(tri)) / len(tri) if len(tri) >= 10 else 1.0

    comp = {
        "length": _clamp(n / 500) if n < 500 else 1.0,
        "alpha": _clamp((alpha / nonspace - 0.4) / 0.3),            # >=0.7 letters is fine
        "symbols": _clamp(1 - max(0.0, (symbols + digits) / nonspace - 0.25) / 0.35),
        "word_len": _band(avg_wl, 3.5, 7.0, 3.0) if words else 0.0,
        "sent_len": _band(avg_sl, 5, 40, 40) if words else 0.0,
        "repetition": _clamp(min(uniq_lines, uniq_tri) * 1.25 - 0.1),
        "short_lines": _clamp(1 - max(0.0, short - 0.3) / 0.5),     # many tiny lines = broken PDF layout
        "printable": _clamp(1 - nonprint / n * 20),
    }
    # Weighted geometric-ish blend: any bad component drags the score down.
    weights = {"length": 2, "alpha": 2, "symbols": 1.5, "word_len": 1, "sent_len": 0.5, "repetition": 1.5,
               "short_lines": 1, "printable": 1.5}
    total = sum(weights.values())
    mean = sum(comp[k] * w for k, w in weights.items()) / total
    worst = min(comp[k] for k in ("alpha", "repetition", "printable", "symbols"))
    score = _clamp(mean * (0.5 + 0.5 * worst))
    if n < 100:
        score = min(score, 0.3)
    return {**{k: round(v, 3) for k, v in comp.items()}, "chars": n, "score": round(score, 3)}


def quality_score(text: str) -> float:
    return quality_report(text)["score"]
