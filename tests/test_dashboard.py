"""Dashboard backend: Gemini key pool failover, slash commands, heuristic topic split, chat store, and the local
server's endpoints and cross-site protections."""

from __future__ import annotations

import importlib
import json
import time

import pytest

# ------------------------------------------------------------------ key pool


@pytest.fixture
def pool(home, monkeypatch):
    for v in ("GEMINI_API_KEY", "GEMINI_API_KEYS", "GOOGLE_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.delenv("INFOCOLLECTOR_NO_LLM", raising=False)
    from infocollector import keys

    importlib.reload(keys)
    return keys


def test_pool_add_list_reorder_remove(pool):
    P = pool.POOL
    a = P.add("A" * 39, "first")
    b = P.add("B" * 39, "second")
    assert [k["label"] for k in P.list()] == ["first", "second"]
    assert a["masked"].startswith("AAAA") and "A" * 10 not in a["masked"]
    P.move(b["id"], -1)
    assert [k["label"] for k in P.list()] == ["second", "first"]
    with pytest.raises(ValueError):
        P.add("A" * 39)          # duplicate
    with pytest.raises(ValueError):
        P.add("short")           # not a key
    P.update(a["id"], enabled=False)
    assert [k.label for k in P.candidates()] == ["second"]
    P.remove(a["id"])
    stored = json.loads(P.path.read_text(encoding="utf-8"))
    assert [d["label"] for d in stored] == ["second"]


def test_env_keys_are_included_but_read_only(pool, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEYS", "E" * 39 + ", " + "F" * 39)
    P = pool.POOL
    ks = P.list()
    assert [k["source"] for k in ks] == ["env", "env"]
    with pytest.raises(ValueError):
        P.remove(ks[0]["id"])


def test_classify_errors(pool):
    from google.genai import errors

    rate = errors.ClientError(429, {"error": {"code": 429, "message": "Resource exhausted", "status": "RESOURCE_EXHAUSTED"}})
    daily = errors.ClientError(429, {"error": {"code": 429, "message": "Quota exceeded: requests per day",
                                               "status": "RESOURCE_EXHAUSTED"}})
    bad = errors.ClientError(400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                                             "status": "INVALID_ARGUMENT"}})
    down = errors.ServerError(503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}})
    other = errors.ClientError(400, {"error": {"code": 400, "message": "Invalid JSON payload", "status": "INVALID_ARGUMENT"}})
    assert pool.classify(rate) == "rate" and pool.classify(daily) == "daily"
    assert pool.classify(bad) == "invalid" and pool.classify(down) == "down"
    assert pool.classify(other) is None
    assert pool.short_error(bad) == "400 API key not valid. Please pass a valid API key."


def test_failover_to_next_key_and_cooldown(pool, monkeypatch):
    from google.genai import errors

    from infocollector import llm

    importlib.reload(llm)
    P = pool.POOL
    P.add("A" * 39, "a")
    P.add("B" * 39, "b")
    calls = []

    class FakeModels:
        def __init__(self, key):
            self.key = key

        def generate_content(self, **kw):
            calls.append(self.key[0])
            if self.key[0] == "A":
                raise errors.ClientError(429, {"error": {"code": 429, "message": "Resource exhausted",
                                                         "status": "RESOURCE_EXHAUSTED"}})
            return type("R", (), {"parsed": None, "text": '{"ok": true}'})()

    class FakeClient:
        def __init__(self, key):
            self.models = FakeModels(key)

    monkeypatch.setattr(llm, "_client_for", lambda key: FakeClient(key))
    from pydantic import BaseModel

    class Out(BaseModel):
        ok: bool

    assert llm._gemini_ask("s", "u", Out, 100).ok is True
    assert calls == ["A", "B"]
    st = {k["label"]: k for k in P.list()}
    assert "rate limit" in st["a"]["last_error"] and st["b"]["status"] == "ok"
    calls.clear()
    llm._gemini_ask("s", "u", Out, 100)
    assert calls == ["B"]  # the rate-limited (key, model) pair is skipped until it recovers


def test_all_keys_failing_raises_quickly(pool, monkeypatch):
    from google.genai import errors

    from infocollector import llm

    importlib.reload(llm)
    pool.POOL.add("A" * 39, "a")

    class FakeClient:
        class models:  # noqa: N801
            @staticmethod
            def generate_content(**kw):
                raise errors.ClientError(400, {"error": {"code": 400, "message": "API key not valid",
                                                         "status": "INVALID_ARGUMENT"}})

    monkeypatch.setattr(llm, "_client_for", lambda key: FakeClient())
    t0 = time.time()
    with pytest.raises(llm.AllKeysFailed):
        llm._gemini_call(lambda c, m: c.models.generate_content(), max_wait=1)
    assert time.time() - t0 < 5


def test_busy_model_falls_back_to_next_model_same_key(pool, monkeypatch):
    """The real-world case: gemini-3.8-flash answers 503 'high demand' -> use the next free model."""
    from google.genai import errors

    from infocollector import llm

    importlib.reload(llm)
    pool.POOL.add("A" * 39, "a")
    tried = []

    def fn(client, model):
        tried.append(model)
        if model == "busy-model":
            raise errors.ServerError(503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}})
        return model

    monkeypatch.setattr(llm, "_client_for", lambda key: object())
    assert llm._gemini_call(fn, models=["busy-model", "spare-model"]) == "spare-model"
    assert tried == ["busy-model", "spare-model"]
    assert pool.POOL.list()[0]["status"] == "ok"  # the key itself is fine
    tried.clear()
    llm._gemini_call(fn, models=["busy-model", "spare-model"])
    assert tried == ["spare-model"]  # the busy model is skipped while it cools down
    assert llm.last_model() == "spare-model"


def test_cancel_interrupts_waiting(pool, monkeypatch):
    from google.genai import errors

    from infocollector import llm

    importlib.reload(llm)
    pool.POOL.add("A" * 39, "a")

    def fn(client, model):
        raise errors.ServerError(503, {"error": {"code": 503, "message": "busy", "status": "UNAVAILABLE"}})

    monkeypatch.setattr(llm, "_client_for", lambda key: object())
    t0 = time.time()
    stop_at = t0 + 0.6
    with pytest.raises(llm.Cancelled):
        llm._gemini_call(fn, models=["m1"], max_wait=600, cancelled=lambda: time.time() > stop_at)
    assert time.time() - t0 < 3


def test_collector_cancel_stops_promptly(home, monkeypatch):
    import threading

    from infocollector import collector as c
    from infocollector.models import Document

    importlib.reload(c)

    def slow(q, n):
        time.sleep(30)
        return iter([Document(url="https://x/1", title="t", source="slow")])

    monkeypatch.setitem(c.SOURCES, "slow", slow)
    ev = threading.Event()
    threading.Timer(0.5, ev.set).start()
    t0 = time.time()
    res = c.run_collect("anything", c.CollectOptions(papers=["slow"], cancel=ev, workers=1), say=lambda *a: None)
    assert res.interrupted and time.time() - t0 < 3


def test_provider_prefers_gemini_when_keys_exist(pool, monkeypatch):
    from infocollector import llm

    importlib.reload(llm)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(llm, "_claude_creds", lambda: False)
    assert llm.provider() is None
    pool.POOL.add("A" * 39)
    assert llm.provider() == "gemini" and "Gemini" in llm.describe()


# ------------------------------------------------------------------ agent helpers


def test_parse_command():
    from infocollector.dashboard.agent import parse_command

    assert parse_command("/deep quantum ai") == ({"intent": "collect", "depth": "deep"}, "quantum ai")
    assert parse_command("/search transformers")[0] == {"intent": "search"}
    assert parse_command("/nope x") == ({}, "/nope x")
    assert parse_command("plain question") == ({}, "plain question")


def test_heuristic_plan_splits_topics():
    from infocollector.dashboard.agent import heuristic_plan

    p = heuristic_plan("Hey, I need information about quantum machine learning and quantum AI")
    assert p.intent == "collect"
    assert [t.query for t in p.topics] == ["quantum machine learning", "quantum AI"]
    assert heuristic_plan("hi").intent == "chat"


def test_chat_store_roundtrip(tmp_path):
    from infocollector.dashboard.chats import ChatStore

    cs = ChatStore(tmp_path / "c.sqlite")
    c = cs.create_chat()
    cs.add_message(c["id"], "user", "hello")
    cs.add_message(c["id"], "assistant", "hi", {"sources": [{"n": 1}]})
    assert [m["role"] for m in cs.messages(c["id"])] == ["user", "assistant"]
    assert cs.messages(c["id"])[1]["meta"]["sources"][0]["n"] == 1
    cs.update_chat(c["id"], title="Renamed", pinned=True)
    assert cs.list_chats()[0]["title"] == "Renamed" and cs.list_chats()[0]["pinned"]
    assert cs.delete_chat(c["id"]) and cs.messages(c["id"]) == []


# ------------------------------------------------------------------ server


@pytest.fixture
def client(pool, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    monkeypatch.setenv("INFOCOLLECTOR_NO_LLM", "1")
    from infocollector.dashboard import agent, server

    importlib.reload(agent)
    importlib.reload(server)
    return TestClient(server.create_app(), base_url="http://127.0.0.1:8765")


H = {"X-InfoCollector": "1"}


def test_server_rejects_cross_site_and_foreign_hosts(client):
    assert client.post("/api/chats", json={}).status_code == 403             # no custom header
    assert client.get("/api/chats", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/api/chats").status_code == 200


def test_server_chat_crud_and_turn(client):
    c = client.post("/api/chats", json={"title": "New chat"}, headers=H).json()
    assert client.patch(f"/api/chats/{c['id']}", json={"title": "Mine"}, headers=H).json()["title"] == "Mine"
    r = client.post(f"/api/chats/{c['id']}/messages", json={"content": "/chat hello there", "depth": "quick"}, headers=H)
    assert r.status_code == 200
    job = r.json()["job_id"]
    body = client.get(f"/api/jobs/{job}/events").text
    events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    assert events[-1]["type"] == "done" and any(e["type"] == "token" for e in events)
    msgs = client.get(f"/api/chats/{c['id']}/messages").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert client.delete(f"/api/chats/{c['id']}", headers=H).json()["ok"]


def test_server_keys_endpoints(client):
    k = client.post("/api/keys", json={"key": "K" * 39, "label": "main"}, headers=H).json()
    assert k["label"] == "main" and "K" * 10 not in json.dumps(client.get("/api/keys").json())
    assert client.post("/api/keys", json={"key": "nope"}, headers=H).status_code == 400
    assert client.patch(f"/api/keys/{k['id']}", json={"enabled": False}, headers=H).json()["status"] == "disabled"
    assert client.delete(f"/api/keys/{k['id']}", headers=H).json()["ok"]
    assert client.get("/api/status").json()["keys"] == []


def test_server_import_reading_list(client):
    bib = "@article{a, title={Policy gradient theorem}, abstract={policy gradient reinforcement learning}, doi={10.1234/pg}}"
    r = client.post("/api/import", json={"filename": "list.bib", "text": bib, "topic": "rl"}, headers=H)
    # resolve() would go online; any network failure just keeps the offline metadata
    assert r.status_code == 200 and r.json()["read"] == 1
    assert client.post("/api/import", json={"filename": "x.exe", "text": "x"}, headers=H).status_code == 400


def test_server_library_lists_and_searches(client):
    from infocollector import storage
    from infocollector.models import Document

    st = storage.LayeredStore()
    st.add(Document(url="https://ex.org/a", title="Dreamer world models", source="arxiv", published="2020-01-01",
                    summary="<title>Abstract</title> <p>latent imagination world model agent</p> " * 4), "world models")
    st.add(Document(url="https://ex.org/b", title="Graph networks for chemistry", source="openalex",
                    summary="molecules message passing graph neural network " * 4), "chemistry")
    lib = client.get("/api/library").json()
    assert lib["total"] == 2 and len(lib["items"]) == 2 and lib["by_source"] == {"arxiv": 1, "openalex": 1}
    assert all("<" not in (i["snippet"] or "") for i in lib["items"])
    hits = client.get("/api/library", params={"q": "dreamer"}).json()["items"]
    assert [h["url"] for h in hits] == ["https://ex.org/a"]


# ------------------------------------------------------------------ intent, chat memory, stop (round 3)


def test_quick_replies_never_research():
    from infocollector.dashboard.agent import quick_reply

    for m in ("hi", "Hi!", "hello there", "hey", "good morning", "thanks", "Thank you so much!", "ok", "bye",
              "what can you do?"):
        assert quick_reply(m), m
    for m in ("hi, find papers on quantum ML", "quantum machine learning", "what is a qubit?"):
        assert quick_reply(m) is None, m


def test_heuristic_intents_and_more():
    from infocollector.dashboard.agent import heuristic_plan

    assert heuristic_plan("what is a qubit?").intent == "question"
    assert heuristic_plan("explain backpropagation").intent == "question"
    p = heuristic_plan("find research on quantum machine learning and quantum AI")
    assert p.intent == "collect" and [t.query for t in p.topics] == ["quantum machine learning", "quantum AI"]
    mem = {"topics": [{"topic": "Quantum machine learning", "collected": 25, "shown": 8, "total": 25}]}
    m = heuristic_plan("I need 25 more", mem)
    assert m.intent == "collect" and m.more and m.topics[0].name == "Quantum machine learning"
    assert m.topics[0].count == 25


@pytest.fixture
def deep_source(home, monkeypatch):
    """A fake paper source with 120 distinct papers that honours `limit` (best first, like real APIs)."""
    from infocollector import collector
    from infocollector.models import Document

    importlib.reload(collector)
    words = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu".split()

    def src(q, limit):
        for i in range(min(limit, 120)):
            yield Document(url=f"https://papers.example/{i}", title=f"Planning world models study {words[i % 12]} {i}",
                           source="fake", published="2024-01-01", citations=200 - i,
                           summary=f"planning world models agent {words[i % 12]} {words[(i * 5) % 12]} item {i}. " * 8)

    monkeypatch.setitem(collector.SOURCES, "fake", src)
    from infocollector.dashboard import agent

    importlib.reload(agent)
    monkeypatch.setattr(agent, "DEFAULT_PAPERS", ["fake"])
    return agent


def _run_turn(agent, chats, chat_id, text, depth="quick"):
    jm = agent.JobManager(chats)
    job, _ = jm.start(chat_id, text, depth)
    t0 = time.time()
    while not job.done and time.time() - t0 < 60:
        time.sleep(0.05)
    assert job.done
    return [e for e in job.events if e["type"] == "done"][0]["message"], job


def test_more_in_same_chat_returns_only_new_documents(deep_source, tmp_path):
    from infocollector.dashboard.chats import ChatStore

    agent = deep_source
    chats = ChatStore(tmp_path / "c.sqlite")
    cid = chats.create_chat()["id"]
    first, _ = _run_turn(agent, chats, cid, "find research on planning world models")
    shown1 = {s["url"] for s in first["meta"]["sources"]}
    added1 = {a["url"] for a in first["meta"]["added_docs"]}
    assert first["meta"]["plan"]["intent"] == "collect" and shown1 and added1

    second, _ = _run_turn(agent, chats, cid, "10 more")
    plan2 = second["meta"]["plan"]
    assert plan2["intent"] == "collect" and plan2["more"] is True
    shown2 = {s["url"] for s in second["meta"]["sources"]}
    added2 = {a["url"] for a in second["meta"]["added_docs"]}
    assert shown2 and not (shown2 & shown1), "a 'more' answer must not repeat sources the chat already showed"
    assert added2 and not (added2 & added1), "nothing collected twice"
    assert len(added2) <= 10
    assert chats.chat_topics(cid)[0]["total"] >= len(shown1 | shown2)


def test_greeting_does_not_collect(deep_source, tmp_path):
    from infocollector.dashboard.chats import ChatStore

    chats = ChatStore(tmp_path / "c.sqlite")
    cid = chats.create_chat()["id"]
    msg, job = _run_turn(deep_source, chats, cid, "hi")
    assert msg["meta"]["plan"]["intent"] == "chat" and "research" in msg["content"].lower()
    assert not any(e["type"] == "topic_start" for e in job.events)
    assert chats.get_chat(cid)["title"] == "New chat"  # a greeting doesn't name the chat


def test_stop_ends_a_running_turn_quickly(deep_source, tmp_path, monkeypatch):
    from infocollector import collector
    from infocollector.dashboard.chats import ChatStore

    def stuck(q, limit):
        time.sleep(30)
        return iter([])

    monkeypatch.setitem(collector.SOURCES, "fake", stuck)
    chats = ChatStore(tmp_path / "c.sqlite")
    cid = chats.create_chat()["id"]
    jm = deep_source.JobManager(chats)
    job, _ = jm.start(cid, "find research on planning world models", "quick")
    time.sleep(0.7)
    t0 = time.time()
    assert jm.cancel(job.id)
    while not job.done and time.time() - t0 < 10:
        time.sleep(0.05)
    assert job.done and time.time() - t0 < 4
    msg = [e for e in job.events if e["type"] == "done"][0]["message"]
    assert msg["meta"].get("cancelled") and "Stopped" in msg["content"]


# ------------------------------------------------------------------ desktop app


def test_icon_is_a_valid_multi_size_ico(tmp_path):
    import struct

    from infocollector.desktop import write_icon

    data = write_icon(tmp_path / "a.ico").read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind, count) == (0, 1, 5)
    for i in range(count):
        w, h, _, _, planes, bpp, size, off = struct.unpack("<BBBBHHII", data[6 + 16 * i: 22 + 16 * i])
        assert data[off:off + 8] == b"\x89PNG\r\n\x1a\n" and off + size <= len(data) and bpp == 32


def test_app_command_is_registered():
    from infocollector import cli

    with pytest.raises(SystemExit) as e:
        cli.main(["app", "--help"])
    assert e.value.code == 0


def test_answer_restarts_when_model_drops_mid_stream(home, monkeypatch):
    from infocollector import llm
    from infocollector.dashboard import agent

    importlib.reload(agent)
    calls = {"n": 0}

    def fake_stream(system, history, max_tokens=8192, model=None, cancelled=None, notify=None):
        calls["n"] += 1
        yield "partial "
        if calls["n"] == 1:
            raise RuntimeError("503 UNAVAILABLE high demand")
        yield "complete answer"

    monkeypatch.setattr(llm, "stream_chat", fake_stream)
    events = []
    t = agent.Turn(1, "q", [], lambda ty, **d: events.append((ty, d)))
    assert t._stream("s", [("user", "q")]) == "partial complete answer"
    assert ("text_reset", {}) in events and calls["n"] == 2


def test_answer_keeps_partial_text_when_restart_also_fails(home, monkeypatch):
    from infocollector import llm
    from infocollector.dashboard import agent

    importlib.reload(agent)

    def always_breaks(system, history, max_tokens=8192, model=None, cancelled=None, notify=None):
        yield "half an answer"
        raise RuntimeError("503 UNAVAILABLE")

    monkeypatch.setattr(llm, "stream_chat", always_breaks)
    monkeypatch.setattr(llm, "available", lambda: True)
    t = agent.Turn(1, "q", [], lambda ty, **d: None)
    plan = agent.Plan(intent="collect", topics=[agent.TopicPlan(name="x", query="x", include_courses=False)],
                      title="x", note="")
    out = t.answer(plan, [])
    assert out.startswith("half an answer") and "stopped responding" in out


def test_app_launcher_never_ties_the_server_to_the_browser_process(home, monkeypatch):
    """Regression: Edge often hands a new window to a background Edge and exits at once. The launcher used to
    stop the server when that process exited, so the window showed 'refused to connect'."""
    from infocollector import desktop

    importlib.reload(desktop)
    alive = {"v": False}
    spawned, opened = [], []

    class FakeProc:
        def wait(self):
            raise AssertionError("the launcher must not wait for the browser process")

    monkeypatch.setattr(desktop, "_server_alive", lambda port: alive["v"])
    monkeypatch.setattr(desktop, "_port_free", lambda port: True)
    monkeypatch.setattr(desktop, "find_app_browser", lambda: "C:/edge/msedge.exe")

    def spawn(port):
        spawned.append(port)
        alive["v"] = True  # the background server comes up

    monkeypatch.setattr(desktop, "_spawn_server", spawn)
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda args, **kw: (opened.append(args), FakeProc())[1])
    assert desktop.run_app(8765) == 0
    assert spawned == [8765] and opened and opened[0][1] == "--app=http://127.0.0.1:8765/"
    # second launch while the server is already running: just another window, no second server
    assert desktop.run_app(8765) == 0 and spawned == [8765] and len(opened) == 2


def test_clean_key_accepts_pasted_variants():
    from infocollector.keys import clean_key

    k = "AIzaSyD-example_key.1234567890abcdef"
    for raw in (k, f'"{k}"', f"'{k}'", f"  {k}  ", f"“{k}”", f'GEMINI_API_KEY="{k}"', f"export GEMINI_API_KEY={k}",
                f'"{k}",', f"{k}\n"):
        assert clean_key(raw) == k, raw
    assert clean_key("") == ""


def test_add_strips_quotes(pool):
    k = "AIzaSyD-example_key.1234567890abcdef"
    pool.POOL.add(f'"{k}"')
    assert len(pool.POOL.list()) == 1
    with pytest.raises(ValueError):
        pool.POOL.add(k)  # same key without quotes is recognised as a duplicate
