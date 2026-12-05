"""`infocollector dashboard`: the local chat dashboard (http://127.0.0.1:8765)."""

from __future__ import annotations

import sys


def cmd_dashboard(a):
    try:
        from ..dashboard.server import serve
    except ImportError as e:
        sys.exit(f"dashboard needs extra packages ({e.name}). Install them with:\n"
                 '  .venv\\Scripts\\pip install -e ".[dashboard]"')
    serve(port=a.port, open_browser=not a.no_browser, exit_when_idle=a.exit_when_idle)


def register(sub) -> None:
    s = sub.add_parser("dashboard", help="open the local chat dashboard in your browser (127.0.0.1 only)")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    s.add_argument("--exit-when-idle", type=float, default=0, metavar="SECONDS",
                   help="stop once no window has been open for this long (used by the desktop app)")
    s.set_defaults(fn=cmd_dashboard)
