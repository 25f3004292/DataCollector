"""LLM layer: Gemini (free tier friendly) or Claude, behind one small interface.

    provider()   -> "gemini" | "claude" | None   (config llm_provider = auto | gemini | claude | none)
    available()  -> bool
    ask(system, user, Schema)        one structured call, pydantic-validated, None on refusal/invalid output
    stream_chat(system, history)     yields text chunks for a multi-turn chat (Gemini or Claude)
    describe()   -> "Gemini (gemini-3.8-flash)" for status lines

`auto` prefers Gemini when GEMINI_API_KEY / GOOGLE_API_KEY is set, else Claude when Anthropic credentials exist.
Gemini uses a pool of API keys (keys.py): each key is paced (`gemini_rpm`) and when one is rate-limited, rejected
or down, the next key takes over automatically.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from typing import TypeVar

from pydantic import BaseModel

from . import config
from .config import CLAUDE_MODEL

T = TypeVar("T", bound=BaseModel)
_client = None


# ------------------------------------------------------------------ provider selection

def _gemini_key_env() -> bool:
    from .keys import POOL

    return POOL.has_keys()


def _claude_creds() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return os.path.isdir(os.path.expanduser("~/.config/anthropic"))


def provider() -> str | None:
    if os.environ.get("INFOCOLLECTOR_NO_LLM"):
        return None
    want = str(config.get("llm_provider") or "auto").lower()
    if want == "none":
        return None
    if want == "gemini":
        return "gemini" if _gemini_key_env() else None
    if want == "claude":
        return "claude" if _claude_creds() else None
    if _gemini_key_env():
        return "gemini"
    return "claude" if _claude_creds() else None


def available() -> bool:
    return provider() is not None


def describe() -> str:
    p = provider()
    if p == "gemini":
        return f"Gemini ({config.get('gemini_model')}, bulk: {config.get('gemini_fast_model')})"
    if p == "claude":
        return f"Claude ({CLAUDE_MODEL})"
    return "off - using heuristics (add GEMINI_API_KEY to .env)"


# ------------------------------------------------------------------ Claude

def client():
    global _client
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic()
    return _client


def _claude_ask(system: str, user: str, schema: type[T], effort: str, max_tokens: int) -> T | None:
    resp = client().beta.messages.parse(
        model=CLAUDE_MODEL,
        max_tokens=max_tokens,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",                       # re-route automatically if a safety classifier declines
        output_config={"effort": effort},
        system=system,
        messages=[{"role": "user", "content": user}],
        output_format=schema,
    )
    if resp.stop_reason in ("refusal", "max_tokens"):
        return None
    return resp.parsed_output


def _claude_stream(system: str, history: list[tuple[str, str]], max_tokens: int) -> Iterator[str]:
    msgs = [{"role": "assistant" if r == "assistant" else "user", "content": t} for r, t in history]
    with client().messages.stream(model=CLAUDE_MODEL, max_tokens=max_tokens, system=system, messages=msgs,
                                  output_config={"effort": "medium"}) as stream:
        yield from stream.text_stream


# ------------------------------------------------------------------ Gemini (key pool + model fallback)

_clients: dict = {}
_model_down: dict[str, float] = {}             # model -> time it may be tried again (overloaded / not responding)
_pair_cool: dict[tuple[str, str], float] = {}  # (key id, model) -> time (free-tier rate limits are per model)
_model_failed: dict[str, float] = {}           # model -> last time it was busy/hung (for ordering)
_local = threading.local()
_model_strikes: dict[str, int] = {}            # consecutive busy/hang failures per model (reset on success)
RECENT_FAILURE = 900.0       # models that failed in the last 15 minutes go to the back of the line


def _model_cooldown(model: str, hung: bool) -> float:
    """Google says 'high demand' spikes are brief: retry a busy model soon, backing off on repeats
    (15 s, 30 s, 60 s, 120 s ... max 5 min). A model that hangs costs ~25 s per try, so it waits longer."""
    strikes = _model_strikes.get(model, 0)
    if time.time() - _model_failed.get(model, 0) > RECENT_FAILURE:
        strikes = 0
    _model_strikes[model] = strikes + 1
    base = 60.0 if hung else 15.0
    return min(300.0, base * 2 ** strikes)


def _client_for(key: str):
    if key not in _clients:
        from google import genai
        from google.genai import types

        # 25 s without a byte = treat as "not responding" and move on to the next model/key
        _clients[key] = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=25_000))
    return _clients[key]


class AllKeysFailed(RuntimeError):
    pass


class Cancelled(RuntimeError):
    pass


def model_chain(primary: str | None) -> list[str]:
    """The model asked for, then the configured free-tier fallbacks (deduplicated, order kept)."""
    raw = [primary or str(config.get("gemini_model"))] + str(config.get("gemini_fallback_models") or "").split(",")
    out: list[str] = []
    for m in (x.strip() for x in raw):
        if m and m not in out:
            out.append(m)
    # models that were busy or hung recently go last (stable sort keeps the configured order otherwise)
    now = time.time()
    return sorted(out, key=lambda m: now - _model_failed.get(m, 0) < RECENT_FAILURE)


def last_model() -> str:
    """The model that answered the most recent Gemini call made by this thread."""
    return getattr(_local, "model", "")


def _gemini_call(fn, *, models: list[str] | None = None, max_wait: float = 90.0, cancelled=None, notify=None):
    """Run fn(client, model) on the first healthy (model, key) pair.

    * model overloaded / not responding (503, timeout) -> that model cools down, try the next model
    * rate limit (429) on a model for a key            -> that pair cools down, try the next key / model
    * key rejected                                      -> that key cools down (all models)
    If everything is cooling down, wait for the soonest recovery (up to max_wait s) before giving up.
    notify(text) receives short progress notes ("gemini-3.8-flash is busy, trying ...") for the UI."""
    from .keys import COOLDOWN, POOL, classify, short_error

    models = models or model_chain(None)
    deadline = time.time() + max_wait
    last: Exception | None = None
    while True:
        if cancelled and cancelled():
            raise Cancelled()
        keys = POOL.candidates()
        if not keys:
            raise AllKeysFailed("no Gemini API key configured: add one in Settings")
        for model in models:
            if _model_down.get(model, 0) > time.time():
                continue
            for st in keys:
                if st.cooldown_until > time.time() or _pair_cool.get((st.id, model), 0) > time.time():
                    continue
                if cancelled and cancelled():
                    raise Cancelled()
                POOL.pace(st)
                try:
                    out = fn(_client_for(st.key), model)
                    POOL.ok(st)
                    _model_strikes.pop(model, None)
                    _local.model = model
                    return out
                except Exception as e:  # noqa: BLE001 - classified below
                    kind = classify(e)
                    if kind is None:
                        raise
                    last = e
                    if kind == "down":
                        hung = "timeout" in type(e).__name__.lower() or "timed out" in str(e).lower()
                        _model_down[model] = time.time() + _model_cooldown(model, hung)
                        _model_failed[model] = time.time()
                        st.last_error = f"{model} {'not responding' if hung else 'busy'}: {short_error(e)}"
                        if notify:
                            after = models[models.index(model) + 1:] + models[: models.index(model)]
                            rest = [m for m in after if _model_down.get(m, 0) <= time.time()]
                            notify(f"{model} is {'not responding' if hung else 'busy'}"
                                   + (f", trying {rest[0]}..." if rest else "..."))
                        break  # the model is the problem, not the key: go to the next model
                    if kind in ("rate", "daily"):
                        _pair_cool[(st.id, model)] = time.time() + COOLDOWN[kind]
                        st.last_error = f"{model} {kind} limit: {short_error(e)}"
                        continue
                    POOL.fail(st, kind, short_error(e))  # rejected key
        waits = [t for t in list(_model_down.values()) + list(_pair_cool.values()) + [k.cooldown_until for k in keys]
                 if t > time.time()]
        soonest = min(waits, default=time.time())
        if soonest > deadline:
            raise AllKeysFailed(f"all Gemini keys/models are rate-limited or busy (last error: {last})") from last
        if notify:
            notify(f"Gemini is busy on every model, retrying in {max(1, round(soonest - time.time()))}s...")
        t_end = min(soonest, deadline)
        while time.time() < t_end:  # sleep in small steps so Stop works while waiting
            if cancelled and cancelled():
                raise Cancelled()
            time.sleep(min(0.25, max(0.0, t_end - time.time())))


def _gemini_ask(system: str, user: str, schema: type[T], max_tokens: int, model: str | None = None,
                cancelled=None, notify=None) -> T | None:
    from google.genai import types

    cfg = types.GenerateContentConfig(system_instruction=system, response_mime_type="application/json",
                                      response_schema=schema, max_output_tokens=max_tokens)
    resp = _gemini_call(lambda c, m: c.models.generate_content(model=m, contents=user, config=cfg),
                        models=model_chain(model or str(config.get("gemini_fast_model"))), cancelled=cancelled,
                        notify=notify)
    parsed = getattr(resp, "parsed", None)
    if isinstance(parsed, schema):
        return parsed
    try:
        return schema.model_validate_json(resp.text or "")
    except Exception:
        return None


def _gemini_stream(system: str, history: list[tuple[str, str]], max_tokens: int, model: str | None,
                   cancelled=None, notify=None) -> Iterator[str]:
    """Streams text. Fails over (key or model) only before the first chunk: a half-sent answer can't switch."""
    from google.genai import types

    contents = [types.Content(role="model" if r == "assistant" else "user", parts=[types.Part(text=t)])
                for r, t in history if t]
    cfg = types.GenerateContentConfig(system_instruction=system, max_output_tokens=max_tokens)

    def open_stream(c, m):
        it = iter(c.models.generate_content_stream(model=m, contents=contents, config=cfg))
        first = next(it, None)  # surfaces auth / quota / overload errors here, inside the failover loop
        return first, it

    first, it = _gemini_call(open_stream, models=model_chain(model), cancelled=cancelled, notify=notify)
    for chunk in ([first] if first is not None else []):
        if getattr(chunk, "text", None):
            yield chunk.text
    for chunk in it:
        if getattr(chunk, "text", None):
            yield chunk.text


# ------------------------------------------------------------------ public

def ask(system: str, user: str, schema: type[T], effort: str = "low", max_tokens: int = 16000,
        model: str | None = None, cancelled=None, notify=None) -> T | None:
    """One structured call. Returns None if the model declined or the output didn't validate."""
    p = provider()
    if p == "gemini":
        return _gemini_ask(system, user, schema, max_tokens, model, cancelled, notify)
    if p == "claude":
        return _claude_ask(system, user, schema, effort, max_tokens)
    return None


def stream_chat(system: str, history: list[tuple[str, str]], max_tokens: int = 8192,
                model: str | None = None, cancelled=None, notify=None) -> Iterator[str]:
    """history = [(role, text)] with role 'user' | 'assistant', oldest first, ending with the user turn."""
    p = provider()
    if p == "gemini":
        yield from _gemini_stream(system, history, max_tokens, model, cancelled, notify)
    elif p == "claude":
        yield from _claude_stream(system, history, max_tokens)
    else:
        raise RuntimeError("no LLM configured: add GEMINI_API_KEY to .env (or set it in the dashboard settings)")
