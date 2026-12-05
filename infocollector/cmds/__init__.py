"""CLI plugins. Every module in this package may define ``register(sub)``, which adds subparsers
(each with ``set_defaults(fn=...)``) to the main argparse subparsers object."""

from __future__ import annotations

import importlib
import pkgutil


def register_all(sub) -> None:
    for m in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        mod = importlib.import_module(f"{__name__}.{m.name}")
        if hasattr(mod, "register"):
            mod.register(sub)
