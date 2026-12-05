"""Tutor intake: reading learner material (PDF/Word/PowerPoint/text) and planning a course that keeps every topic."""
from __future__ import annotations

import base64
import importlib
import io
import zipfile

import pytest

from tests.test_dashboard import pool  # noqa: F401  (fixture used by client)
from tests.test_tutor import H, _wait, client  # noqa: F401  (fixture)


def _docx(paragraphs: list[str]) -> bytes:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>')
    return buf.getvalue()


def _pptx(slides: list[list[str]]) -> bytes:
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i, lines in enumerate(slides, 1):
            ps = "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in lines)
            z.writestr(f"ppt/slides/slide{i}.xml", f'<p:sld xmlns:p="p" xmlns:a="{a}"><a:txBody>{ps}</a:txBody></p:sld>')
    return buf.getvalue()


def test_clean_removes_extraction_noise():
    from infocollector.dashboard.materials import clean

    raw = ("SCIENCE\n12.1 ELECTRIC CURRENT\nA con-\ntinuous path is a circuit.\n201\nSCIENCE\n"
           "12.2 POTENTIAL\nPage 202\nSCIENCE\n12.3 OHM'S LAW\n")
    out = clean(raw)
    assert "continuous" in out and "201" not in out and "Page 202" not in out
    assert "SCIENCE" not in out                       # running header repeated on every page
    assert out.index("12.1") < out.index("12.2") < out.index("12.3")


def test_extract_word_powerpoint_text_and_rejects_photos():
    from infocollector.dashboard.materials import UnsupportedFile, extract_text

    assert "Normalisation" in extract_text("notes.docx", _docx(["DBMS Unit 3", "Normalisation", "1NF: atomic values"]))
    ppt = extract_text("deck.pptx", _pptx([["Qubits", "Superposition"], ["Quantum gates", "CNOT"]]))
    assert ppt.index("Qubits") < ppt.index("Quantum gates") and "Slide 2" in ppt
    assert "Archimedes" in extract_text("q.txt", b"what is Archimedes' principle and why do ships float")
    with pytest.raises(UnsupportedFile):
        extract_text("photo.jpg", b"\xff\xd8")
    with pytest.raises(UnsupportedFile):
        extract_text("broken.docx", b"not a zip")


def test_material_excerpt_finds_the_right_section():
    from infocollector.dashboard.tutor import material_excerpt

    m = "Intro text\n12.4 OHM'S LAW\nV = IR at constant temperature\n12.5 FACTORS\nlength and area"
    assert material_excerpt(m, "Ohm's law", []).startswith("12.4 OHM'S LAW")
    assert material_excerpt(m, "Week 2: Factors", []).startswith("12.5 FACTORS")
    assert material_excerpt(m, "Something else", ["nothing here"]) == ""


def _setup(home, monkeypatch, tmp_path, make_plans):
    """make_plans(tutor_module) -> the IntakePlans the fake AI returns, in order."""
    from infocollector import llm
    from infocollector.dashboard import agent
    from infocollector.dashboard import tutor as tutor_mod
    from infocollector.dashboard.chats import ChatStore

    importlib.reload(agent)
    tutor_mod = importlib.reload(tutor_mod)
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "provider", lambda: "gemini")
    plans = iter(make_plans(tutor_mod))
    seen = {"intake": [], "lessons": []}

    def ask(system, user, schema, **kw):
        if schema is tutor_mod.IntakePlan:
            seen["intake"].append(user)
            return next(plans)
        # only reached for short plans without material: a fixed two-module syllabus
        return schema(title="Force and pressure", intro="", modules=[
            tutor_mod.Module(title="Force", summary="", objectives=["define force"], docs=[]),
            tutor_mod.Module(title="Pressure", summary="", objectives=["define pressure"], docs=[])])

    def stream(system, history, **kw):
        seen["lessons"].append(history[-1][1])
        yield "Meet Bharat Plate... Which plate is he?"

    monkeypatch.setattr(llm, "ask", ask)
    monkeypatch.setattr(llm, "stream_chat", stream)
    chats = ChatStore(tmp_path / "c.sqlite")
    ts = tutor_mod.TutorStore(chats)
    return tutor_mod, agent, chats, ts, seen


def test_long_plan_keeps_every_topic_and_teaches_from_the_material(home, monkeypatch, tmp_path):
    names = [f"Topic {i}" for i in range(1, 12)]   # 11 topics: more than the old cap of 7
    material = "\n".join(f"{n}\nnotes about {n.lower()}" for n in names)

    def plans(tm):
        return [tm.IntakePlan(input_type="notes", subject="Physical geography", topics=[
            tm.IntakeTopic(name=n, subtopics=[f"{n} part a", f"{n} part b"], priority="high", why="in the notes")
            for n in names], coverage_note="11 topics, all kept")]

    tutor_mod, agent, chats, ts, seen = _setup(home, monkeypatch, tmp_path, plans)
    cid = chats.create_chat("Tutor")["id"]
    ts.create(cid, dict(goal="Learn everything in geo.pdf", level="Class 11", collect=True,
                        material=material, material_name="geo.pdf", material_kind="PDF file"))
    jm = agent.JobManager(chats, None, ts)
    _wait(jm.start(cid, "I want to learn: Learn everything in geo.pdf", "standard")[0])
    syl = ts.get(cid)["syllabus"]
    assert [m["title"] for m in syl["modules"]] == names
    assert syl["modules"][3]["objectives"] == ["Topic 4 part a", "Topic 4 part b"]
    assert syl["collected"] == 0                                   # own material: no collecting
    assert "PDF file 'geo.pdf' (extracted text)" in seen["intake"][0]
    assert "[1] Your material: geo.pdf" in seen["lessons"][0] and "notes about topic 1" in seen["lessons"][0]


def test_clarifying_question_is_asked_once_then_answer_is_used(home, monkeypatch, tmp_path):
    def plans(tm):
        two = [tm.IntakeTopic(name="Force"), tm.IntakeTopic(name="Pressure")]
        return [tm.IntakePlan(input_type="question", subject="Physics", needs_clarification=True,
                              clarifying_question="Do you mean ISC Class 11 or ICSE Class 10?", topics=two),
                tm.IntakePlan(input_type="question", subject="Physics", needs_clarification=True,
                              clarifying_question="Which board?", topics=two)]   # ignored: already asked once

    tutor_mod, agent, chats, ts, seen = _setup(home, monkeypatch, tmp_path, plans)
    cid = chats.create_chat("Tutor")["id"]
    ts.create(cid, dict(goal="difference between force and pressure class 11 icse", collect=False))
    jm = agent.JobManager(chats, None, ts)
    m1 = _wait(jm.start(cid, "I want to learn: force and pressure", "standard")[0])
    assert "ISC Class 11" in m1["content"] and ts.get(cid)["syllabus"] is None
    _wait(jm.start(cid, "ISC class 11", "standard")[0])
    st = ts.get(cid)
    assert st["syllabus"] and st["profile"]["board_or_class"] == "ISC class 11"
    assert "Board / class: ISC class 11" in seen["intake"][1]
    assert len(seen["lessons"]) == 1 and "CURRENT MODULE 1: Force" in seen["lessons"][0]


def test_extract_endpoint_and_course_from_material_only(client):  # noqa: F811
    data = base64.b64encode(b"Unit I: Probability\nUnit II: Bayes' theorem").decode()
    r = client.post("/api/tutor/extract", json={"filename": "syllabus.txt", "data": data}, headers=H)
    assert r.status_code == 200 and "Bayes" in r.json()["text"]
    bad = client.post("/api/tutor/extract", json={"filename": "scan.png", "data": data}, headers=H)
    assert bad.status_code == 400 and "Paste the text" in bad.json()["detail"]
    r = client.post("/api/tutor", json={"goal": "", "material": r.json()["text"], "material_name": "syllabus.txt",
                                        "collect": False}, headers=H)
    assert r.status_code == 200
    cid, job = r.json()["chat"]["id"], r.json()["job_id"]
    client.get(f"/api/jobs/{job}/events")
    course = client.get(f"/api/tutor/{cid}").json()
    assert course["profile"]["goal"] == "Learn everything in syllabus.txt"
    assert "material" not in course["profile"] and course["profile"]["material_name"] == "syllabus.txt"
    assert client.post("/api/tutor", json={"goal": "", "material": ""}, headers=H).status_code == 400
