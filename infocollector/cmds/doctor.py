"""`infocollector doctor`: environment health checks."""

from __future__ import annotations

import importlib
import os
import sys
import tempfile


def _checks(network: bool):
    """Yield (status, name, detail) with status in OK/WARN/FAIL."""
    v = sys.version_info
    yield ("OK" if v >= (3, 11) else "FAIL", "python", f"{v.major}.{v.minor}.{v.micro}")

    for mod, required in (("httpx", True), ("bs4", True), ("pypdf", True), ("pydantic", False),
                          ("playwright", False), ("anthropic", False)):
        try:
            importlib.import_module(mod)
            yield "OK", f"import {mod}", ""
        except ImportError:
            yield ("FAIL" if required else "WARN"), f"import {mod}", "not installed" + ("" if required else " (optional)")
    try:
        importlib.import_module("compression.zstd")
        yield "OK", "zstd", "stdlib compression.zstd"
    except ImportError:
        yield "WARN", "zstd", "unavailable; zlib fallback is used"

    for key, hint in (("ANTHROPIC_API_KEY", "LLM ranking disabled; heuristics are used"),
                      ("S2_API_KEY", "Semantic Scholar rate limits are stricter"),
                      ("UNPAYWALL_EMAIL", "Unpaywall lookups disabled")):
        yield ("OK", key, "set") if os.environ.get(key) else ("WARN", key, "not set: " + hint)

    from .. import config

    try:
        with tempfile.NamedTemporaryFile(dir=config.HOME, delete=True):
            pass
        yield "OK", "data dir", f"{config.HOME} is writable"
    except OSError as e:
        yield "FAIL", "data dir", f"{config.HOME}: {e}"

    try:
        from ..storage import LayeredStore

        st = LayeredStore()
        problems = st.verify()
        total = st.stats()["total_docs"]
        yield ("OK", "store", f"{total} docs, consistent") if not problems else \
            ("FAIL", "store", f"{len(problems)} problem(s), first: {problems[0]} (run `store verify --fix`)")
    except Exception as e:
        yield "FAIL", "store", f"{type(e).__name__}: {e}"

    if network:
        try:
            import httpx
        except ImportError:
            yield "FAIL", "network", "httpx missing"
            return
        for url in ("https://export.arxiv.org/api/query?max_results=1", "https://api.openalex.org/works?per-page=1"):
            try:
                r = httpx.get(url, timeout=5, follow_redirects=True, headers={"User-Agent": config.USER_AGENT})
                yield ("OK" if r.status_code < 400 else "WARN"), "network", f"{url.split('/')[2]} -> {r.status_code}"
            except Exception as e:
                yield "FAIL", "network", f"{url.split('/')[2]}: {type(e).__name__}"


def cmd_doctor(a):
    failed = False
    for status, name, detail in _checks(a.network):
        print(f"{status:4} {name:22} {detail}")
        failed |= status == "FAIL"
    if failed:
        sys.exit(1)


def register(sub) -> None:
    p = sub.add_parser("doctor", help="check the environment (dependencies, keys, data dir, store)")
    p.add_argument("--network", action="store_true", help="also ping arXiv and OpenAlex (5 s timeout)")
    p.set_defaults(fn=cmd_doctor)
