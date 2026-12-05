"""Pool of Gemini API keys with automatic failover.

Keys come from HOME/keys.json (managed in the dashboard) plus GEMINI_API_KEY / GEMINI_API_KEYS (comma-separated)
/ GOOGLE_API_KEY from the environment or .env. Calls use the first healthy key; when a key is rate-limited,
rejected or stops responding it cools down and the next key takes over. Cooled-down keys come back on their own.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import config

COOLDOWN = {"rate": 65.0, "daily": 3600.0, "invalid": 24 * 3600.0, "down": 30.0}


_KEY_PREFIX = re.compile(r"^(?:export\s+)?(?:GEMINI_API_KEYS?|GOOGLE_API_KEY)\s*[=:]\s*", re.IGNORECASE)
_QUOTES = "\"'`“”‘’"


def clean_key(raw: str) -> str:
    """Tidy a pasted key: drop spaces, a `GEMINI_API_KEY=` prefix and any surrounding quotes (straight or curly)."""
    key = (raw or "").strip()
    key = _KEY_PREFIX.sub("", key).strip()
    while key and key[0] in _QUOTES:
        key = key[1:].strip()
    while key and key[-1] in _QUOTES + ",;":
        key = key[:-1].strip()
    return "".join(key.split())


@dataclass
class KeyState:
    id: str
    key: str
    label: str = ""
    enabled: bool = True
    source: str = "dashboard"          # dashboard | env
    cooldown_until: float = 0.0
    last_error: str = ""
    last_ok: float = 0.0
    calls: int = 0
    failures: int = 0
    starts: list = field(default_factory=list)  # request start times in the last minute (pacing)

    def masked(self) -> str:
        k = self.key
        return (k[:4] + "…" + k[-4:]) if len(k) > 12 else "…"

    def public(self) -> dict:
        now = time.time()
        wait = max(0.0, self.cooldown_until - now)
        status = "disabled" if not self.enabled else ("cooling" if wait > 0 else ("ok" if self.last_ok else "unused"))
        if self.enabled and "invalid" in self.last_error.lower() and wait > 0:
            status = "invalid"
        return dict(id=self.id, label=self.label, masked=self.masked(), enabled=self.enabled, source=self.source,
                    status=status, cooldown_s=round(wait), last_error=self.last_error, calls=self.calls,
                    failures=self.failures)


class KeyPool:
    def __init__(self):
        self._lock = threading.RLock()
        self._keys: list[KeyState] = []
        self._loaded_sig = None

    # ---------------------------------------------------------------- persistence
    @property
    def path(self) -> Path:
        return config.HOME / "keys.json"

    def _env_keys(self) -> list[str]:
        raw = ",".join(os.environ.get(n, "") for n in ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"))
        out = []
        for k in (clean_key(x) for x in raw.split(",")):
            if k and k not in out:
                out.append(k)
        return out

    def _sync(self) -> None:
        """(Re)load keys.json + env keys, keeping runtime state of keys that are still present."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else []
        except (OSError, ValueError):
            data = []
        env = self._env_keys()
        sig = (json.dumps(data, sort_keys=True), tuple(env))
        if sig == self._loaded_sig:
            return
        old = {k.key: k for k in self._keys}
        keys: list[KeyState] = []
        for d in data if isinstance(data, list) else []:
            if not isinstance(d, dict) or not d.get("key"):
                continue
            st = old.get(d["key"]) or KeyState(id=d.get("id") or uuid.uuid4().hex[:8], key=d["key"])
            st.id, st.label, st.enabled, st.source = d.get("id") or st.id, d.get("label", ""), bool(d.get("enabled", True)), "dashboard"
            keys.append(st)
        for i, k in enumerate(env):
            if any(x.key == k for x in keys):
                continue
            st = old.get(k) or KeyState(id=f"env{i + 1}", key=k)
            st.label, st.source = st.label or f"From .env #{i + 1}", "env"
            keys.append(st)
        self._keys, self._loaded_sig = keys, sig

    def _save(self) -> None:
        data = [dict(id=k.id, label=k.label, key=k.key, enabled=k.enabled) for k in self._keys if k.source == "dashboard"]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        self._loaded_sig = None
        self._sync()

    # ---------------------------------------------------------------- management (dashboard)
    def list(self) -> list[dict]:
        with self._lock:
            self._sync()
            return [k.public() for k in self._keys]

    def add(self, key: str, label: str = "") -> dict:
        key = clean_key(key)
        if not re.fullmatch(r"[A-Za-z0-9_\-\.]{20,200}", key):
            raise ValueError("that does not look like an API key")
        with self._lock:
            self._sync()
            if any(k.key == key for k in self._keys):
                raise ValueError("this key is already in the list")
            n = sum(1 for k in self._keys if k.source == "dashboard") + 1
            st = KeyState(id=uuid.uuid4().hex[:8], key=key, label=label.strip()[:40] or f"Key {n}")
            # dashboard keys go before env keys, in the order added
            idx = max([i + 1 for i, k in enumerate(self._keys) if k.source == "dashboard"], default=0)
            self._keys.insert(idx, st)
            self._save()
            return st.public()

    def update(self, key_id: str, label: str | None = None, enabled: bool | None = None) -> dict:
        with self._lock:
            self._sync()
            st = self._find(key_id)
            if st.source != "dashboard" and label is not None:
                raise ValueError("keys from .env can't be renamed here")
            if label is not None:
                st.label = label.strip()[:40] or st.label
            if enabled is not None:
                st.enabled = bool(enabled)
                if enabled:
                    st.cooldown_until, st.last_error = 0.0, ""
            if st.source == "dashboard":
                self._save()
            return st.public()

    def remove(self, key_id: str) -> None:
        with self._lock:
            self._sync()
            st = self._find(key_id)
            if st.source != "dashboard":
                raise ValueError("this key comes from your .env file; remove it there")
            self._keys.remove(st)
            self._save()

    def move(self, key_id: str, direction: int) -> list[dict]:
        with self._lock:
            self._sync()
            dash = [k for k in self._keys if k.source == "dashboard"]
            st = self._find(key_id)
            if st not in dash:
                raise ValueError("only keys added in the dashboard can be reordered")
            i = dash.index(st)
            j = max(0, min(len(dash) - 1, i + direction))
            dash[i], dash[j] = dash[j], dash[i]
            self._keys = dash + [k for k in self._keys if k.source != "dashboard"]
            self._save()
            return self.list()

    def reset(self, key_id: str) -> dict:
        with self._lock:
            st = self._find(key_id)
            st.cooldown_until, st.last_error = 0.0, ""
            return st.public()

    def _find(self, key_id: str) -> KeyState:
        for k in self._keys:
            if k.id == key_id:
                return k
        raise KeyError(key_id)

    # ---------------------------------------------------------------- runtime selection
    def has_keys(self) -> bool:
        with self._lock:
            self._sync()
            return any(k.enabled for k in self._keys)

    def candidates(self) -> list[KeyState]:
        """Enabled keys, healthy ones first (in priority order), then cooling ones by soonest recovery."""
        with self._lock:
            self._sync()
            now = time.time()
            on = [k for k in self._keys if k.enabled]
            ready = [k for k in on if k.cooldown_until <= now]
            cooling = sorted((k for k in on if k.cooldown_until > now), key=lambda k: k.cooldown_until)
            return ready + cooling

    def pace(self, st: KeyState) -> None:
        """Per-key requests-per-minute cap (free tier friendly)."""
        rpm = max(1.0, float(config.get("gemini_rpm") or 10))
        while True:
            with self._lock:
                now = time.monotonic()
                st.starts = [t for t in st.starts if now - t < 60]
                if len(st.starts) < rpm:
                    st.starts.append(now)
                    return
                delay = 60 - (now - st.starts[0]) + 0.05
            time.sleep(min(delay, 5))

    def ok(self, st: KeyState) -> None:
        with self._lock:
            st.calls += 1
            st.last_ok, st.last_error, st.cooldown_until = time.time(), "", 0.0

    def fail(self, st: KeyState, kind: str, message: str) -> None:
        with self._lock:
            st.calls += 1
            st.failures += 1
            st.last_error = f"{kind}: {message[:160]}"
            st.cooldown_until = time.time() + COOLDOWN.get(kind, 30.0)


def short_error(e: Exception) -> str:
    """Google's own one-line message ("API key not valid. Please pass a valid API key.") instead of the JSON dump."""
    msg = getattr(e, "message", None) or str(e)
    code = getattr(e, "code", None)
    return (f"{code} " if code else "") + str(msg).strip().splitlines()[0][:160]


def classify(e: Exception) -> str | None:
    """'rate' | 'daily' | 'invalid' | 'down' for errors where another key may succeed; None = not a key problem."""
    code = getattr(e, "code", None)
    msg = str(e)
    low = msg.lower()
    if code == 429 or "resource_exhausted" in low or "quota" in low:
        return "daily" if ("per day" in low or "perday" in low or "daily" in low) else "rate"
    if code in (401, 403) or "api key not valid" in low or "api_key_invalid" in low or "permission_denied" in low:
        return "invalid"
    if code == 400 and ("api key" in low or "expired" in low):
        return "invalid"
    if code in (500, 502, 503, 504) or isinstance(e, (TimeoutError, ConnectionError)):
        return "down"
    name = type(e).__name__.lower()
    if any(s in name for s in ("timeout", "connect", "remoteprotocol", "readerror")):
        return "down"
    return None


POOL = KeyPool()
