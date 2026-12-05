"""Run notifications (183). Config `notify` = a webhook URL (JSON POST) or a file path (JSON lines appended).
Failures are logged, never raised: a notification must not break a collection run."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from . import config

log = logging.getLogger("infocollector.notify")


def send(event: str, payload: dict, target: str | None = None) -> bool:
    target = target if target is not None else str(config.get("notify") or "")
    if not target:
        return False
    body = {"event": event, "ts": round(time.time(), 3), **payload}
    try:
        if target.startswith(("http://", "https://")):
            import httpx

            r = httpx.post(target, json=body, timeout=15, headers={"User-Agent": config.USER_AGENT})
            r.raise_for_status()
        else:
            p = Path(target).expanduser()
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps(body, ensure_ascii=False) + "\n")
        return True
    except Exception as e:
        log.warning("notification to %s failed: %s", target.split("?")[0], e)
        return False
