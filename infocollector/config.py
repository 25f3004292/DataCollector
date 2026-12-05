"""Paths and global settings. Override the data folder with INFOCOLLECTOR_HOME.

Optional ``HOME/config.toml`` may set: delay, model, http_cache_ttl_hours, max_pdf_pages, user_agent,
proxy, ca_bundle, source_timeout, log_json, index_body, notify (webhook URL or file path).
Booleans accept true/false/1/0/yes/no/on/off (any case) from the environment.
Environment variables ``INFOCOLLECTOR_<KEY>`` override the file. Bad values raise ValueError.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

HOME = Path(os.environ.get("INFOCOLLECTOR_HOME", Path.cwd() / "data")).resolve()
STORE_DIR = HOME / "store"          # layered knowledge store
PROFILES_DIR = HOME / "profiles"    # one browser profile per site (keeps your logins)
RAW_DIR = HOME / "raw"              # optional: original PDFs, if --keep-raw is used
CACHE_DIR = HOME / "cache"          # HTTP cache etc.
LOCK = HOME / "store.lock"          # data-dir lock file (see storage.store_lock)
CONFIG_FILE = HOME / "config.toml"

# key -> (type, default)
_SCHEMA: dict[str, tuple[type, object]] = {
    "delay": (float, 2.0),
    "model": (str, "claude-opus-5-5"),
    "http_cache_ttl_hours": (float, 24.0),
    "max_pdf_pages": (int, 200),
    "user_agent": (str, "infocollector/0.1 (research data collector; respects robots.txt)"),
    "proxy": (str, ""),
    "ca_bundle": (str, ""),
    "source_timeout": (float, 30.0),
    "log_json": (bool, False),
    "index_body": (bool, True),   # False: only title+summary go into the FTS index
    "notify": (str, ""),          # webhook URL or file path
    "llm_provider": (str, "auto"),                  # auto | gemini | claude | none
    "gemini_model": (str, "gemini-3.8-flash"),      # chat answers (free tier)
    "gemini_fast_model": (str, "gemini-3.5-flash-lite"),  # bulk work: ranking, page decisions (free tier)
    "gemini_fallback_models": (str, "gemini-3.6-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite"),  # tried when a model is busy
    "gemini_rpm": (float, 10.0),                    # client-side request cap per minute (free-tier friendly)
    "ai_text_policy": (str, "open-only"),           # open-only | all  (see USAGE_RULES.md section 3)
}


def _coerce(key: str, value, typ: type, origin: str):
    try:
        if typ is str:
            if not isinstance(value, str):
                raise TypeError
            return value
        if typ is bool:
            if isinstance(value, bool):
                return value
            if isinstance(value, int) and value in (0, 1):
                return bool(value)
            if isinstance(value, str):
                v = value.strip().lower()
                if v in ("true", "1", "yes", "on"):
                    return True
                if v in ("false", "0", "no", "off"):
                    return False
            raise TypeError
        if isinstance(value, bool):
            raise TypeError
        if typ is int:
            if isinstance(value, float) and not value.is_integer():
                raise TypeError
            return int(value)
        out = float(value)
        if out < 0:
            raise ValueError
        return out
    except (TypeError, ValueError):
        raise ValueError(f"invalid config value for '{key}' from {origin}: {value!r} (expected {typ.__name__}"
                         f"{' >= 0' if typ is float else ''})") from None


def _load_file(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as e:
        raise ValueError(f"cannot read {path}: {e}") from None
    return data


def _build() -> dict:
    file_vals = _load_file(CONFIG_FILE)
    out: dict = {}
    for key, (typ, default) in _SCHEMA.items():
        val, origin = default, "default"
        if key in file_vals:
            val, origin = file_vals[key], str(CONFIG_FILE)
        env = os.environ.get("INFOCOLLECTOR_" + key.upper())
        if env is not None and env != "":
            val, origin = env, "env INFOCOLLECTOR_" + key.upper()
        out[key] = val if origin == "default" else _coerce(key, val, typ, origin)
    for key in file_vals:
        if key not in _SCHEMA:
            out[key] = file_vals[key]  # unknown keys pass through for other modules
    return out


_VALUES = _build()


def get(key: str, default=None):
    """Return a setting (env > config.toml > built-in default), or `default` for unknown keys."""
    return _VALUES.get(key, default)


USER_AGENT = _VALUES["user_agent"]

# Claude is used for page-layout understanding and relevance ranking.
CLAUDE_MODEL = _VALUES["model"]

# Politeness: minimum seconds between requests to the same host.
DEFAULT_DELAY = _VALUES["delay"]

for d in (STORE_DIR, PROFILES_DIR, CACHE_DIR):
    d.mkdir(parents=True, exist_ok=True)
