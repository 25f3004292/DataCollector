"""`infocollector app`: the dashboard as a desktop app (own window, shortcuts)."""

from __future__ import annotations

import sys


def cmd_app(a):
    try:
        from .. import desktop
    except ImportError as e:
        sys.exit(f"the app needs extra packages ({e.name}): .venv\\Scripts\\pip install -e \".[dashboard]\"")
    if a.install:
        for p in desktop.install_shortcuts():
            print(f"created {p}")
        print(f"Open '{desktop.APP_NAME}' from your Desktop or Start menu.")
        return 0
    if a.uninstall:
        removed = desktop.uninstall_shortcuts()
        print("\n".join(f"removed {p}" for p in removed) or "no shortcuts found")
        return 0
    return desktop.run_app(a.port)


def register(sub) -> None:
    s = sub.add_parser("app", help="open the dashboard as a desktop app window (closing it stops the server)")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--install", action="store_true", help="create Desktop and Start-menu shortcuts")
    s.add_argument("--uninstall", action="store_true", help="remove those shortcuts")
    s.set_defaults(fn=cmd_app)
