"""`config show` and `licenses` (audit + attribution)."""

from __future__ import annotations

import json
import os

from .. import config


def show(a):
    print(f"data dir     {config.HOME}")
    print(f"store        {config.STORE_DIR}")
    print(f"config file  {config.CONFIG_FILE}{'' if config.CONFIG_FILE.exists() else '  (not present)'}")
    print("\nsettings (env INFOCOLLECTOR_<KEY> > config.toml > default):")
    for key in config._SCHEMA:
        print(f"  {key:22} {config.get(key)!r}")
    print("\nenvironment:")
    for k in ("ANTHROPIC_API_KEY", "S2_API_KEY", "UNPAYWALL_EMAIL", "CROSSREF_MAILTO", "INFOCOLLECTOR_NO_LLM"):
        v = os.environ.get(k)
        print(f"  {k:22} {'set' if v else '-'}")


def licenses(a):
    from ..corpus import license_audit

    r = license_audit()
    if a.json:
        print(json.dumps(r, indent=2, default=str))
        return
    print(f"{r.get('total', 0)} documents")
    for lic, n in sorted(r.get("counts", {}).items(), key=lambda kv: -kv[1]):
        print(f"  {lic:16} {n}")
        for ex in (r.get("examples", {}).get(lic) or [])[:a.examples]:
            print(f"      - {str(ex.get('title', ''))[:70]}  {ex.get('url', '')}")


def register(sub):
    s = sub.add_parser("config", help="show effective settings")
    s.add_argument("action", nargs="?", default="show", choices=["show"])
    s.set_defaults(fn=show)

    s = sub.add_parser("licenses", help="audit licenses in the store (what a commercial build would keep)")
    s.add_argument("--json", action="store_true")
    s.add_argument("--examples", type=int, default=2)
    s.set_defaults(fn=licenses)
