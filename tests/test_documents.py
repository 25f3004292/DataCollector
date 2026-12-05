"""Real documents: per-chat folders and index, course page parsing, the download step in a turn, and the
file API (list / open / zip / delete)."""

from __future__ import annotations

import importlib
import io
import json
import time
import zipfile

import pytest

PDF = b"%PDF-1.4\n% test document\n" + b"x" * 200


@pytest.fixture
def fs(tmp_path):
    from infocollector.dashboard.chats import ChatStore
    from infocollector.dashboard.files import FileStore

    chats = ChatStore(tmp_path / "chats.sqlite")
    return chats, FileStore(chats, tmp_path / "documents")


def test_save_dedup_rename_delete(fs):
    chats, files = fs
    cid = chats.create_chat("Quantum ML")["id"]
    a = files.save(cid, PDF, category="Research papers", group="Quantum ML", filename="2023 - A: paper?.pdf",
                   source_url="https://x/1")
    assert a and a["folder"].endswith("— Quantum ML") and a["path"] == "Research papers/Quantum ML/2023 - A paper.pdf"
    # same bytes, or same source, in the same chat: not saved again
    assert files.save(cid, PDF, category="Research papers", group="Quantum ML", filename="other.pdf") is None
    assert files.save(cid, PDF + b"2", category="Research papers", group="Quantum ML", filename="x.pdf",
                      source_url="https://x/1") is None
    other = chats.create_chat("Other")["id"]
    assert files.save(other, PDF, category="Research papers", group="Q", filename="a.pdf")  # another chat may
    new = files.rename_chat_folder(cid, "Quantum machine learning")
    assert new.endswith("— Quantum machine learning") and files.get(a["id"])[1].is_file()
    assert files.delete([a["id"]]) == 1 and files.get(a["id"]) is None


def test_get_refuses_paths_outside_documents(fs):
    chats, files = fs
    cid = chats.create_chat("c")["id"]
    row = files.save(cid, PDF, category="Courses", group="g", filename="a.pdf")
    with files._lock:
        files.con.execute("UPDATE files SET relpath='../../evil.txt' WHERE id=?", (row["id"],))
    assert files.get(row["id"]) is None


def test_safe_name():
    from infocollector.dashboard.files import safe_name

    assert safe_name('a<b>c:"d/e\\f|g?h*') == "a b c d e f g h"
    assert safe_name("CON") == "_CON" and safe_name("  ..  ") == "untitled"
    long = safe_name("x" * 300 + ".pdf", 50)
    assert len(long) <= 50 and long.endswith(".pdf")


OCW_HTML = """<html><main>
<h2>Download</h2><a href="https://ocw.mit.edu/courses/c/c.zip">Download course</a>
<h2>Lecture Videos</h2><ul><li><a href="/courses/c/resources/lecture-1/">Lecture 1</a></li></ul>
<h2>Lecture Notes</h2>
<ul><li><a href="/courses/c/abc123def456abc123def456abc123de_MIT_L1.pdf">pdf 1 MB</a>
        <a href="/courses/c/resources/l1/">Lecture 1: Introduction</a></li>
    <li><a href="/courses/c/0123456789abcdef0123456789abcdef_MIT_L2.pdf">pdf 2 MB</a></li></ul>
<h2>Assignments</h2><ul><li><a href="/courses/c/ff_lab0.zip">file 9 kB</a><a href="/courses/c/resources/lab0/">Lab 0 code</a></li></ul>
</main></html>"""


def test_ocw_course_files_parses_sections(monkeypatch):
    from infocollector import documents as D

    class R:
        text = OCW_HTML

    monkeypatch.setattr(D.net, "get", lambda url, **kw: R())
    c = D.Course(title="Course", url="https://ocw.mit.edu/courses/c/", institution="MIT OCW", code="6.0")
    got = D.ocw_course_files(c)
    assert [(f.section, f.title, f.ext) for f in got] == [
        ("Lecture Notes", "Lecture 1: Introduction", "pdf"), ("Lecture Notes", "MIT L2", "pdf"),
        ("Assignments", "Lab 0 code", "zip")]
    assert D.kind_of("Lecture Notes", "x", "pdf") == "lecture-notes"
    assert D.kind_of("Exams", "Quiz 1", "pdf") == "exam"


def test_paper_pdf_urls_prefers_non_arxiv_copies():
    from infocollector.documents import paper_pdf_urls

    assert paper_pdf_urls("https://arxiv.org/abs/2401.00001v2") == ["https://arxiv.org/pdf/2401.00001"]
    assert paper_pdf_urls("https://doi.org/10.48550/arxiv.2401.00001", "https://oa.example/p.pdf") == [
        "https://oa.example/p.pdf", "https://arxiv.org/pdf/2401.00001"]


@pytest.fixture
def agent_env(home, monkeypatch):
    from infocollector import collector, documents
    from infocollector.models import Document

    importlib.reload(collector)

    def src(q, limit):
        for i in range(min(limit, 8)):
            yield Document(url=f"https://arxiv.org/abs/2401.0000{i}", title=f"Planning world models paper {i}",
                           source="fake", published="2024-01-01", citations=100 - i,
                           summary=f"planning world models agent number {i} " * 10, pdf_url=f"https://oa.test/{i}.pdf")

    monkeypatch.setitem(collector.SOURCES, "fake", src)
    monkeypatch.setattr(collector, "references", lambda d, n: [])   # no network in tests
    monkeypatch.setattr(collector, "cited_by", lambda d, n: [])
    monkeypatch.setattr(collector, "resolve_fulltext", lambda d: "")
    monkeypatch.setattr(collector.net, "fetch_text", lambda u: "")
    fetched: list[str] = []

    def fake_fetch(url, max_mb=60):
        fetched.append(url)
        return PDF + url.encode(), "pdf"

    course = documents.Course(title="World Models", url="https://ocw.mit.edu/courses/wm/", institution="MIT OCW",
                              code="6.X", term="Fall 2024")
    monkeypatch.setattr(documents, "fetch_file", fake_fetch)
    monkeypatch.setattr(documents, "find_courses", lambda topic, n: [course])
    monkeypatch.setattr(documents, "course_files", lambda c: [
        documents.CourseFile("Lecture Notes", "Lecture 1", "https://ocw.mit.edu/courses/wm/l1.pdf", "pdf"),
        documents.CourseFile("Lecture Notes", "Lecture 2", "https://ocw.mit.edu/courses/wm/l2.pdf", "pdf"),
        documents.CourseFile("Exams", "Quiz 1", "https://ocw.mit.edu/courses/wm/q1.pdf", "pdf")])
    from infocollector.dashboard import agent

    importlib.reload(agent)
    monkeypatch.setattr(agent, "DEFAULT_PAPERS", ["fake"])
    return agent, fetched


def _run(agent, chats, files, cid, text, depth):
    jm = agent.JobManager(chats, files)
    job, _ = jm.start(cid, text, depth)
    t0 = time.time()
    while not job.done and time.time() - t0 < 60:
        time.sleep(0.05)
    return [e for e in job.events if e["type"] == "done"][0]["message"], job


def test_standard_turn_saves_papers_and_course_files(agent_env, tmp_path):
    from infocollector.dashboard.chats import ChatStore
    from infocollector.dashboard.files import FileStore

    agent, fetched = agent_env
    chats = ChatStore(tmp_path / "c.sqlite")
    files = FileStore(chats, tmp_path / "documents")
    cid = chats.create_chat("World models")["id"]
    msg, job = _run(agent, chats, files, cid, "find research on planning world models", "standard")
    meta = msg["meta"]
    assert meta["files"]["papers"] >= 1, meta.get("error")
    assert meta["files"]["courses"][0]["files"] == 3
    rows = files.list(chat_id=cid)
    assert {r["category"] for r in rows} == {"Research papers", "Courses"}
    course_pdfs = {r["path"] for r in rows if r["category"] == "Courses" and r["ext"] == "pdf"}
    base = "Courses/MIT OCW - 6.X World Models (Fall 2024)"
    assert course_pdfs == {f"{base}/Lecture Notes/01 - Lecture 1.pdf", f"{base}/Lecture Notes/02 - Lecture 2.pdf",
                           f"{base}/Exams/01 - Quiz 1.pdf"}
    assert any(r["name"] == "Open course page.url" for r in rows)
    assert all(r["exists"] for r in rows)
    assert any(e["type"] == "file_saved" for e in job.events)
    assert all(r["id"] for r in files.list(message_id=msg["id"]))  # files are linked to the answer
    # the same request again in the same chat: nothing is downloaded twice
    f_before = list(fetched)
    _run(agent, chats, files, cid, "find research on planning world models", "standard")
    assert not (set(fetched[len(f_before):]) & set(f_before))


def test_quick_turn_downloads_nothing(agent_env, tmp_path):
    from infocollector.dashboard.chats import ChatStore
    from infocollector.dashboard.files import FileStore

    agent, fetched = agent_env
    chats = ChatStore(tmp_path / "c.sqlite")
    files = FileStore(chats, tmp_path / "documents")
    cid = chats.create_chat("x")["id"]
    msg, _ = _run(agent, chats, files, cid, "find research on planning world models", "quick")
    assert not msg["meta"].get("files") and fetched == [] and files.list(chat_id=cid) == []


def test_files_api_list_open_zip_delete(home, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    monkeypatch.setenv("INFOCOLLECTOR_NO_LLM", "1")
    from infocollector.dashboard import agent, server

    importlib.reload(agent)
    importlib.reload(server)
    app = server.create_app()
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    H = {"X-InfoCollector": "1"}
    cid = c.post("/api/chats", json={"title": "Docs"}, headers=H).json()["id"]
    f = app.state.files
    a = f.save(cid, PDF, category="Research papers", group="T", filename="a.pdf")
    b = f.save(cid, PDF + b"b", category="Courses", group="MIT OCW - C", section="Exams", filename="q.pdf")
    listing = c.get("/api/files", params={"chat_id": cid}).json()
    assert len(listing["files"]) == 2 and listing["folders"][0]["files"] == 2
    assert c.get("/api/files", params={"q": "q.pdf"}).json()["files"][0]["id"] == b["id"]
    r = c.get(f"/api/files/{a['id']}/content")
    assert r.status_code == 200 and r.content == PDF and r.headers["content-type"] == "application/pdf"
    disp = c.get(f"/api/files/{a['id']}/content", params={"download": 1}).headers["content-disposition"]
    assert "attachment" in disp
    z = c.get("/api/files/zip", params={"ids": f"{a['id']},{b['id']}"})
    assert z.status_code == 200 and "attachment" in z.headers["content-disposition"]
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert names == [f"{a['folder']}/Research papers/T/a.pdf", f"{a['folder']}/Courses/MIT OCW - C/Exams/q.pdf"]
    assert c.post("/api/files/delete", json={"ids": [a["id"]]}).status_code == 403  # header required
    assert c.post("/api/files/delete", json={"ids": [a["id"]]}, headers=H).json()["deleted"] == 1
    assert c.get(f"/api/files/{a['id']}/content").status_code == 404
    c.patch(f"/api/chats/{cid}", json={"title": "Renamed docs"}, headers=H)  # folder follows the chat name
    assert c.get("/api/files").json()["folders"][0]["folder"].endswith("— Renamed docs")
    assert json.dumps(c.get("/api/files").json())


def test_folder_takes_the_chat_title_after_the_first_turn(agent_env, tmp_path):
    from infocollector.dashboard.chats import ChatStore
    from infocollector.dashboard.files import FileStore

    agent, _ = agent_env
    chats = ChatStore(tmp_path / "c.sqlite")
    files = FileStore(chats, tmp_path / "documents")
    cid = chats.create_chat()["id"]  # "New chat"
    msg, _ = _run(agent, chats, files, cid, "find research on planning world models", "standard")
    title = chats.get_chat(cid)["title"]
    assert title != "New chat"
    folders = {r["folder"] for r in files.list(chat_id=cid)}
    assert len(folders) == 1 and folders.pop().endswith(f"— {title}")
    assert all(r["exists"] for r in files.list(chat_id=cid))


def test_courses_download_while_papers_are_still_being_collected(agent_env, tmp_path, monkeypatch):
    from infocollector import collector
    from infocollector.dashboard.chats import ChatStore
    from infocollector.dashboard.files import FileStore
    from infocollector.models import Document

    agent, _ = agent_env

    def slow_source(q, limit):
        time.sleep(1.5)  # paper search takes a while...
        for i in range(4):
            yield Document(url=f"https://arxiv.org/abs/2402.0000{i}", title=f"Planning world models study {i}",
                           source="fake", published="2024-01-01", summary=f"planning world models agent {i} " * 10)

    monkeypatch.setitem(collector.SOURCES, "fake", slow_source)
    chats = ChatStore(tmp_path / "c.sqlite")
    files = FileStore(chats, tmp_path / "documents")
    cid = chats.create_chat("x")["id"]
    msg, job = _run(agent, chats, files, cid, "find research on planning world models", "standard")
    kinds = [(e["type"], e.get("category")) for e in job.events]
    first_course_file = next(i for i, k in enumerate(kinds) if k == ("file_saved", "Courses"))
    papers_done = next(i for i, k in enumerate(kinds) if k[0] == "topic_done")
    assert first_course_file < papers_done, "course files should arrive while papers are still being collected"
    assert msg["meta"]["files"]["courses"][0]["files"] == 3


def test_nptel_outline_and_files(monkeypatch):
    from infocollector import documents as D

    data_json = {"type": "data", "nodes": [None, {"type": "data", "data": [
        {"courseOutline": 1}, {"title": 2, "units": 3}, "Intro to ML", [4],
        {"name": 5, "lessons": 6}, "Week 1", [7], {"name": 8, "youtube_id": 9}, "Lecture 1: Basics", "abc123"]}]}
    downloads = {"data": {"assignments": [
        {"title": "noc_assignment_Week_1", "category": "Assignments", "url": "https://archive.nptel.ac.in/a/w1.pdf"},
        {"title": "Lecture Notes", "category": "lectures", "url": "https://archive.nptel.ac.in/n/notes.zip"}],
        "books": [{"title": "english", "url": "https://drive.google.com/file/d/x/view"}],
        "transcripts": [{"title": "Lecture 1", "downloads": [{"language": "english", "url": None}]}]}}

    class R:
        def __init__(self, j):
            self._j = j

        def json(self):
            return self._j

    monkeypatch.setattr(D.net, "get", lambda url, **kw: R(data_json if url.endswith("__data.json") else downloads))
    c = D.Course(title="Intro to ML", url="https://nptel.ac.in/courses/123", institution="NPTEL", code="123",
                 term="IIT Madras")
    files = D.nptel_course_files(c)
    assert [(f.section, f.title, f.ext) for f in files] == [
        ("", "Course outline", "md"), ("Assignments", "noc assignment Week 1", "pdf"),
        ("Lecture Notes", "Lecture Notes", "zip")]  # the Google Drive e-book is skipped (robots.txt)
    outline = files[0].extra["data"].decode()
    assert "## Week 1" in outline and "Lecture 1: Basics - https://www.youtube.com/watch?v=abc123" in outline
    assert c.folder == "NPTEL - Intro to ML (IIT Madras)"


def test_pdf_text_feeds_the_library_and_full_text_step_is_skipped(agent_env, tmp_path, monkeypatch):
    from infocollector import collector, storage
    from infocollector.dashboard.chats import ChatStore
    from infocollector.dashboard.files import FileStore

    agent, _ = agent_env

    def must_not_run(d):
        raise AssertionError("full-text step should be skipped when PDFs are downloaded")

    monkeypatch.setattr(collector, "resolve_fulltext", must_not_run)
    monkeypatch.setattr(agent.net, "pdf_to_text", lambda data, max_pages=60: "Full paper text about world models. " * 100)
    chats = ChatStore(tmp_path / "c.sqlite")
    files = FileStore(chats, tmp_path / "documents")
    cid = chats.create_chat("x")["id"]
    msg, _ = _run(agent, chats, files, cid, "find research on planning world models", "standard")
    assert msg["meta"]["files"]["papers"] >= 1, msg["meta"].get("error")
    pdf_rows = [r for r in files.list(chat_id=cid) if r["category"] == "Research papers"]
    doc = storage.LayeredStore().get_doc(pdf_rows[0]["source_url"])
    assert "Full paper text about world models" in doc["text"]
