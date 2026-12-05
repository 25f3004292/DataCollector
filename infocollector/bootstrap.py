"""Things that must happen before `config` is imported (it fixes the data paths at import time).

* ``.env`` loading (190): KEY=VALUE lines from ./.env and <home>/.env. Existing environment variables win.
* ``--home DIR`` (184): global flag, anywhere on the command line, that sets INFOCOLLECTOR_HOME.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def parse_env(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = _LINE.match(raw)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        else:
            val = val.split(" #", 1)[0].rstrip()  # inline comment on unquoted values
        out[key] = val
    return out


def load_dotenv(*paths: Path) -> list[str]:
    """Load each existing file; never overrides variables that are already set. Returns keys loaded."""
    loaded: list[str] = []
    for p in paths:
        try:
            text = Path(p).read_text(encoding="utf-8-sig")
        except OSError:
            continue
        for k, v in parse_env(text).items():
            if k not in os.environ:
                os.environ[k] = v
                loaded.append(k)
    return loaded


def home_from_argv(argv: list[str]) -> str | None:
    for i, a in enumerate(argv):
        if a == "--home" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--home="):
            return a.split("=", 1)[1]
    return None


def early(argv: list[str]) -> None:
    home = home_from_argv(argv)
    if home:
        os.environ["INFOCOLLECTOR_HOME"] = str(Path(home).expanduser().resolve())
    load_dotenv(Path.cwd() / ".env")
    h = os.environ.get("INFOCOLLECTOR_HOME")
    if h:
        load_dotenv(Path(h) / ".env")
