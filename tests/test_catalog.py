"""Library catalogue: items (papers + courses), topic shelves, custom shelves, reading status, notes, and the API."""

from __future__ import annotations

import importlib

import pytest

from infocollector.models import Document

PDF = b"%PDF-1.4\n" + b"x" * 100


@pytest.fixture
def env(home, tmp_path):
    from infocollector import storage
    from infocollector.dashboard.catalog import Catalog
    from infocollector.dashboard.chats import ChatStore
    from infocollector.dashboard.files import FileStore

    st = storage.LayeredStore()
    st.add(Document(url="https://arxiv.org/abs/1", title="Dreamer world models", source="arxiv", published="2020-01-01",
                    summary="latent imagination world model planning agent " * 4, authors=["D. Hafner"]),
           "world models")
    st.add(Document(url="https://arxiv.org/abs/2", title="Graph neural networks", source="openalex",
                    summary="message passing on graphs for molecules " * 4), "graph learning")
    chats = ChatStore(tmp_path / "c.sqlite")
    files = FileStore(chats, tmp_path / "documents")
    cid = chats.create_chat("x")["id"]
    files.save(cid, PDF, category="Research papers", group="world models", filename="Dreamer.pdf",
               source_url="https://arxiv.org/abs/1")
    files.save(cid, PDF + b"1", category="Courses", group="MIT OCW - 6.X World Models", section="Lecture Notes",
               filename="01 - L1.pdf", source_url="https://ocw/l1.pdf", page_url="https://ocw/c/")
    files.save(cid, b"[InternetShortcut]", category="Courses", group="MIT OCW - 6.X World Models",
               filename="Open course page.url", source_url="https://ocw/c/", page_url="https://ocw/c/")
    return Catalog(chats, files), st


def test_items_topics_and_linked_files(env):
    cat, st = env
    out = cat.listing(st)
    keys = {i["key"]: i for i in out["items"]}
    assert set(keys) == {"https://arxiv.org/abs/1", "https://arxiv.org/abs/2", "course:https://ocw/c/"}
    assert [f["name"] for f in keys["https://arxiv.org/abs/1"]["files"]] == ["Dreamer.pdf"]
    course = keys["course:https://ocw/c/"]
    assert course["kind"] == "course" and [f["name"] for f in course["files"]] == ["01 - L1.pdf"]  # .url link left out
    assert {t["slug"]: t["name"] for t in out["topics"]} == {"world-models": "World models", "graph-learning": "Graph learning"}
    assert out["counts"]["papers"] == 2 and out["counts"]["courses"] == 1
    assert [i["key"] for i in cat.listing(st, topic="world-models")["items"]] == ["https://arxiv.org/abs/1"]
    assert [i["kind"] for i in cat.listing(st, kind="courses")["items"]] == ["course"]


def test_status_notes_and_search(env):
    cat, st = env
    cat.set_meta("https://arxiv.org/abs/1", status="reading")
    cat.set_meta("https://arxiv.org/abs/1", notes="Key idea: learn a latent world model, plan inside it.")
    with pytest.raises(ValueError):
        cat.set_meta("https://arxiv.org/abs/2", status="someday")
    out = cat.listing(st)
    assert out["counts"]["reading"] == 1 and out["counts"]["notes"] == 1
    assert [i["key"] for i in cat.listing(st, status="reading")["items"]] == ["https://arxiv.org/abs/1"]
    assert [i["key"] for i in cat.listing(st, notes=True)["items"]] == ["https://arxiv.org/abs/1"]
    assert [i["key"] for i in cat.listing(st, q="plan inside")["items"]] == ["https://arxiv.org/abs/1"]  # notes searched
    assert [i["key"] for i in cat.listing(st, q="hafner")["items"]] == ["https://arxiv.org/abs/1"]  # authors searched
    cat.set_meta("https://arxiv.org/abs/1", status="", notes="")  # clearing both removes the record
    assert cat.meta() == {}


def test_custom_shelves(env):
    cat, st = env
    s = cat.create_shelf("  Thesis   reading ")
    assert s["name"] == "Thesis reading"
    with pytest.raises(ValueError):
        cat.create_shelf("thesis READING")  # names are unique, ignoring case
    assert cat.shelve(s["id"], ["https://arxiv.org/abs/1", "course:https://ocw/c/"]) == 2
    assert cat.shelve(s["id"], ["https://arxiv.org/abs/1"]) == 0  # already there
    got = cat.listing(st, shelf=s["id"])
    assert {i["key"] for i in got["items"]} == {"https://arxiv.org/abs/1", "course:https://ocw/c/"}
    assert got["shelves"][0]["count"] == 2
    cat.rename_shelf(s["id"], "Thesis")
    assert cat.shelve(s["id"], ["course:https://ocw/c/"], add=False) == 1
    assert cat.delete_shelf(s["id"]) and cat.shelves() == []
    with pytest.raises(KeyError):
        cat.shelve(s["id"], ["x"])


def test_item_detail_has_full_summary(env):
    cat, st = env
    it = cat.item(st, "https://arxiv.org/abs/1")
    assert it["title"] == "Dreamer world models" and "latent imagination" in it["summary"] and it["files"]
    assert cat.item(st, "nope") is None


def test_catalog_api(home, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    monkeypatch.setenv("INFOCOLLECTOR_NO_LLM", "1")
    from infocollector import storage
    from infocollector.dashboard import agent, server

    importlib.reload(agent)
    importlib.reload(server)
    storage.LayeredStore().add(Document(url="https://arxiv.org/abs/9", title="Policy gradients", source="arxiv",
                                        summary="policy gradient reinforcement learning " * 4), "rl")
    c = TestClient(server.create_app(), base_url="http://127.0.0.1:8765")
    H = {"X-InfoCollector": "1"}
    assert c.get("/api/catalog").json()["total"] == 1
    assert c.patch("/api/catalog/item", json={"key": "https://arxiv.org/abs/9", "status": "done"}).status_code == 403
    r = c.patch("/api/catalog/item", json={"key": "https://arxiv.org/abs/9", "status": "done", "notes": "great"}, headers=H)
    assert r.json()["status"] == "done"
    assert c.patch("/api/catalog/item", json={"key": "x", "status": "bad"}, headers=H).status_code == 400
    sh = c.post("/api/shelves", json={"name": "Must read"}, headers=H).json()
    assert c.post("/api/shelves", json={"name": "must read"}, headers=H).status_code == 400
    assert c.post(f"/api/shelves/{sh['id']}/items", json={"keys": ["https://arxiv.org/abs/9"]}, headers=H).json()["changed"] == 1
    listing = c.get("/api/catalog", params={"shelf": sh["id"]}).json()
    assert listing["total"] == 1 and listing["items"][0]["status"] == "done" and listing["items"][0]["has_notes"]
    assert c.get("/api/catalog/item", params={"key": "https://arxiv.org/abs/9"}).json()["notes"] == "great"
    assert c.patch(f"/api/shelves/{sh['id']}", json={"name": "Read first"}, headers=H).json()["name"] == "Read first"
    assert c.delete(f"/api/shelves/{sh['id']}", headers=H).json()["ok"]
    assert c.post("/api/shelves/999/items", json={"keys": ["x"]}, headers=H).status_code == 404


def test_same_course_downloaded_by_two_chats_is_listed_once(env):
    cat, st = env
    cid2 = cat.chats.create_chat("second")["id"]
    cat.files.save(cid2, PDF + b"1", category="Courses", group="MIT OCW - 6.X World Models", section="Lecture Notes",
                   filename="01 - L1.pdf", source_url="https://ocw/l1.pdf", page_url="https://ocw/c/")
    course = [i for i in cat.listing(st)["items"] if i["kind"] == "course"][0]
    assert [f["name"] for f in course["files"]] == ["01 - L1.pdf"]
