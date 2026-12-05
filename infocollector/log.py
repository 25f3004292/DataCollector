"""Logging helpers: one 'infocollector' logger, compact output on stderr.

Optional extras (104, 186): JSON-lines output, a rotating log file, and a filter that redacts secrets
(API keys, bearer tokens, cookies, `key=`/`token=` URL parameters) from every record.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import re
import sys
from pathlib import Path

ROOT = "infocollector"
_LEVELS = {-1: logging.WARNING, 0: logging.INFO, 1: logging.DEBUG}

_SECRET_PATTERNS = [
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"), "sk-ant-***"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{8,}"), r"\1***"),
    (re.compile(r"(?i)((?:x-api-key|authorization|cookie|set-cookie)\s*[:=]\s*)[^\s,;]+"), r"\1***"),
    (re.compile(r"(?i)([?&](?:api[_-]?key|key|token|access_token|apikey|sig|signature)=)[^&\s#]+"), r"\1***"),
]


def redact(text: str) -> str:
    """Mask anything that looks like a credential."""
    for rx, repl in _SECRET_PATTERNS:
        text = rx.sub(repl, text)
    return text


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        clean = redact(msg)
        if clean != msg:
            record.msg, record.args = clean, None
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": round(record.created, 3), "level": record.levelname.lower(), "logger": record.name,
               "msg": record.getMessage()}
        if record.exc_info:
            out["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(out, ensure_ascii=False)


def setup(verbosity: int = 0, json_lines: bool = False, log_file: Path | str | None = None) -> logging.Logger:
    """-1 = WARNING, 0 = INFO, >=1 = DEBUG. Safe to call repeatedly."""
    logger = logging.getLogger(ROOT)
    level = logging.DEBUG if verbosity >= 1 else _LEVELS.get(verbosity, logging.WARNING)
    for h in list(logger.handlers):
        if getattr(h, "_infocollector", False):
            logger.removeHandler(h)
            h.close()
    # filters go on the handlers: logger-level filters do not see records from child loggers
    handler = logging.StreamHandler(sys.stderr)
    handler._infocollector = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter() if json_lines else logging.Formatter("%(levelname).1s %(name)s: %(message)s"))
    handler.setLevel(level)
    handler.addFilter(RedactFilter())
    logger.addHandler(handler)

    if log_file:
        try:
            p = Path(log_file)
            p.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(p, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
            fh._infocollector = True  # type: ignore[attr-defined]
            fh.setFormatter(JsonFormatter())
            fh.setLevel(logging.DEBUG)
            fh.addFilter(RedactFilter())
            logger.addHandler(fh)
            level = logging.DEBUG  # the file keeps debug detail; the console handler filters by its own level
        except OSError:
            pass
    logger.setLevel(level)
    logger.propagate = False
    return logger


def get(name: str = "") -> logging.Logger:
    if not name:
        return logging.getLogger(ROOT)
    if name == ROOT or name.startswith(ROOT + "."):
        return logging.getLogger(name)
    return logging.getLogger(f"{ROOT}.{name}")
