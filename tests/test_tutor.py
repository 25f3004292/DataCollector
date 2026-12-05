"""Tutor mode (course planning, overlap merging, module progress) and the licence / rules policy."""

from __future__ import annotations

import importlib
import json
import time

import pytest

from tests.test_dashboard import deep_source, pool  # noqa: F401  (fixtures)

H = {"X-InfoCollector": "1"}


# ------------------------------------------------------------------ licence policy

def test_full_text_only_for_open_licences_on_gemini(home, monkeypatch):
    from infocollector import config, llm
    from infocollector.dashboard import policy

    monkeypatch.setattr(llm, "provider", lambda: "gemini")
    assert policy.ai_text_policy() == "open-only"
    assert policy.full_text_allowed("CC BY 4.0") and policy.full_text_allowed("cc0")
    for lic in ("CC BY-NC-SA 4.0", "cc-by-nc-nd", "", None, "arXiv non-exclusive distribution licence"):
        assert not policy.full_text_allowed(lic), lic
    monkeypatch.setitem(config._VALUES, "ai_text_policy", "all")
    assert policy.full_text_allowed("CC BY-NC-SA 4.0")
    monkeypatch.setitem(config._VALUES, "ai_text_policy", "open-only")
    monkeypatch.setattr(llm, "provider", lambda: "claude")  # paid API: no training on inputs
    assert policy.full_text_allowed(None)


def test_context_sends_only_abstract_for_restricted_licences(home, monkeypatch):
    from infocollector import llm
    from infocollector.dashboard import agent

    monkeypatch.setattr(llm, "provider", lambda: "gemini")
    t = agent.Turn(1, "q", [], lambda *a, **k: None)
    src = [dict(n=1, topic="t", source="arxiv", year="2024", tier="A", title="Open", excerpt="FULL OPEN TEXT",
                ai_full=True),
           dict(n=2, topic="t", source="ocw", year="2020", tier="A", title="NC", excerpt="FULL NC TEXT",
                ai_full=False, abstract="short abstract")]
    ctx = t._context(src)
    assert "FULL OPEN TEXT" in ctx and "FULL NC TEXT" not in ctx and "short abstract" in ctx


@pytest.fixture
def client(pool, monkeypatch):  # noqa: F811
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    monkeypatch.setenv("INFOCOLLECTOR_NO_LLM", "1")
    from infocollector.dashboard import agent, server, tutor

    importlib.reload(agent)
    importlib.reload(tutor)
    importlib.reload(server)
    return TestClient(server.create_app(), base_url="http://127.0.0.1:8765")


def test_rules_consent_and_ai_policy_setting(client):
    st = client.get("/api/status").json()
    assert st["consent"]["accepted"] is False and st["ai_text_policy"] == "open-only"
    assert client.post("/api/consent").status_code == 403          # needs the app header
    assert client.post("/api/consent", headers=H).json()["accepted"] is True
    assert client.get("/api/consent").json()["accepted"] is True
    assert client.post("/api/settings", json={"ai_text_policy": "everything"}, headers=H).status_code == 400
    assert client.post("/api/settings", json={"ai_text_policy": "all"}, headers=H).status_code == 200
    assert client.get("/api/status").json()["ai_text_policy"] == "all"
    client.post("/api/settings", json={"ai_text_policy": "open-only"}, headers=H)


# ------------------------------------------------------------------ tutor helpers

def test_dedupe_merges_overlapping_documents():
    from infocollector.dashboard.tutor import dedupe

    docs = [dict(url="a", title="Attention Is All You Need"),
            dict(url="b", title="Attention is all you need."),          # same paper, other listing
            dict(url="a", title="something else"),                      # same URL
            dict(url="c", title="Lecture 3: Gradient Descent"),
            dict(url="d", title="Lecture 4: Backpropagation")]
    assert [d["url"] for d in dedupe(docs)] == ["a", "c", "d"]


def test_strip_marker():
    from infocollector.dashboard.tutor import strip_marker

    assert strip_marker("Recap.\n[[module complete]]\n") == ("Recap.", True)
    assert strip_marker("What do you think?") == ("What do you think?", False)


# ------------------------------------------------------------------ tutor flow

def _wait(job, s=60):
    t0 = time.time()
    while not job.done and time.time() - t0 < s:
        time.sleep(0.05)
    assert job.done
    return [e for e in job.events if e["type"] == "done"][0]["message"]


def test_tutor_without_llm_collects_thin_topics_and_skips(deep_source, tmp_path):  # noqa: F811
    from infocollector.dashboard import tutor as tutor_mod
    from infocollector.dashboard.chats import ChatStore

    tutor_mod = importlib.reload(tutor_mod)
    chats = ChatStore(tmp_path / "c.sqlite")
    ts = tutor_mod.TutorStore(chats)
    cid = chats.create_chat("Tutor: planning")["id"]
    ts.create(cid, dict(goal="planning world models", level="2nd year data science", collect=True))
    jm = deep_source.JobManager(chats, None, ts)
    job, _ = jm.start(cid, "I want to learn: planning world models", "standard")
    msg = _wait(job)
    st = ts.get(cid)
    syl = st["syllabus"]
    assert syl and syl["modules"] and syl["collected"] > 0      # empty library -> collected first
    assert syl["modules"][0]["docs"], "module 1 teaches from library documents"
    assert any(e["type"] == "syllabus" for e in job.events)
    assert "Module 1" in msg["content"] and msg["meta"]["tutor"]

    job, _ = jm.start(cid, "skip", "standard")
    msg = _wait(job)
    st = ts.get(cid)
    assert st["module"] == 1 and st["syllabus"]["modules"][0]["done"]


def test_tutor_lesson_advances_on_module_marker(home, monkeypatch, tmp_path):
    from infocollector import llm
    from infocollector.dashboard import agent
    from infocollector.dashboard import tutor as tutor_mod
    from infocollector.dashboard.chats import ChatStore

    importlib.reload(agent)
    tutor_mod = importlib.reload(tutor_mod)
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "provider", lambda: "gemini")

    def ask(system, user, schema, **kw):
        if schema is tutor_mod.TopicDraft:
            return schema(assumed_known=["basic Python"], topics=[
                tutor_mod.LessonTopic(name="Bayes rule", query="bayes rule", why="foundation"),
                tutor_mod.LessonTopic(name="Naive Bayes", query="naive bayes classifier", why="goal")])
        return schema(title="Bayes for DS", intro="hook", modules=[
            tutor_mod.Module(title="Bayes rule", summary="s", objectives=["apply Bayes"], docs=[]),
            tutor_mod.Module(title="Naive Bayes", summary="s", objectives=["train NB"], docs=[])])

    replies = iter(["Imagine a doctor... What would you guess?",
                    "Exactly right. Recap: priors matter.\n[[module complete]]",
                    "Now spam filters... Which word is most telling?"])
    seen: list = []

    def stream(system, history, **kw):
        seen.append(history[-1][1])
        yield next(replies)

    monkeypatch.setattr(llm, "ask", ask)
    monkeypatch.setattr(llm, "stream_chat", stream)
    chats = ChatStore(tmp_path / "c.sqlite")
    ts = tutor_mod.TutorStore(chats)
    cid = chats.create_chat("Tutor")["id"]
    ts.create(cid, dict(goal="naive bayes", level="2nd year DS", collect=False))
    jm = agent.JobManager(chats, None, ts)
    m1 = _wait(jm.start(cid, "I want to learn: naive bayes", "standard")[0])
    assert ts.get(cid)["syllabus"]["assumed_known"] == ["basic Python"] and m1["meta"]["module"] == 0
    assert "CURRENT MODULE 1: Bayes rule" in seen[0]
    m2 = _wait(jm.start(cid, "about 9%?", "standard")[0])
    assert "[[module complete]]" not in m2["content"] and m2["meta"]["module_done"] == 0
    assert ts.get(cid)["module"] == 1
    _wait(jm.start(cid, "continue", "standard")[0])
    assert "CURRENT MODULE 2: Naive Bayes" in seen[-1] and "Learner's message: continue" in seen[-1]
    assert json.dumps(ts.get(cid)["syllabus"]).count('"done": true') == 1


def test_tutor_endpoints(client):
    r = client.post("/api/tutor", json={"goal": "", "level": "x"}, headers=H)
    assert r.status_code == 400
    r = client.post("/api/tutor", json={"goal": "linear regression", "level": "1st year", "collect": False}, headers=H)
    assert r.status_code == 200
    cid, job = r.json()["chat"]["id"], r.json()["job_id"]
    client.get(f"/api/jobs/{job}/events")  # waits for the turn to finish
    kinds = {c["id"]: c["kind"] for c in client.get("/api/chats").json()}
    assert kinds[cid] == "tutor"
    course = client.get(f"/api/tutor/{cid}").json()
    assert course["profile"]["goal"] == "linear regression" and course["syllabus"]["modules"]
    assert client.post(f"/api/tutor/{cid}/module", json={"module": 99}, headers=H).status_code == 400
    assert client.post(f"/api/tutor/{cid}/module", json={"module": 0}, headers=H).json()["module"] == 0
    assert client.get("/api/tutor/999999").status_code == 404
