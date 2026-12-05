"""The Library catalogue: every paper and course you have, organised like a book catalogue.

* Items: every document in the knowledge store (papers, pages) plus every downloaded course (one item per course).
  Keys: the document URL, or "course:<course page URL>".
* Shelves: automatic topic shelves (from what you researched), and your own shelves.
* Reading status per item (to-read / reading / done) and free-text notes.

User data lives in chats.sqlite next to the chats and the file index, so a backup of the data folder keeps it.
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime

STATUSES = ("to-read", "reading", "done")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_meta(
    key TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '', updated REAL NOT NULL)
    WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS shelves(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS shelf_items(
    shelf_id INTEGER NOT NULL REFERENCES shelves(id) ON DELETE CASCADE, key TEXT NOT NULL, added REAL NOT NULL,
    PRIMARY KEY(shelf_id, key)) WITHOUT ROWID;
"""


def topic_name(slug: str) -> str:
    s = (slug or "").replace("-", " ").strip()
    return s[:1].upper() + s[1:] if s else "Other"


class Catalog:
    def __init__(self, chats, files):
        self.chats, self.files = chats, files
        self.con = chats.con
        self._lock: threading.Lock = chats._lock
        with self._lock:
            self.con.executescript(_SCHEMA)
            self.con.commit()

    # ---------------------------------------------------------------- user data
    def meta(self) -> dict[str, dict]:
        with self._lock:
            rows = self.con.execute("SELECT key, status, notes, updated FROM catalog_meta").fetchall()
        return {k: dict(status=s, notes=n, updated=u) for k, s, n, u in rows}

    def set_meta(self, key: str, status: str | None = None, notes: str | None = None) -> dict:
        if status is not None and status not in ("", *STATUSES):
            raise ValueError(f"status must be one of {', '.join(STATUSES)} (or empty)")
        with self._lock:
            cur = self.con.execute("SELECT status, notes FROM catalog_meta WHERE key=?", (key,)).fetchone()
            st, nt = cur if cur else ("", "")
            st = st if status is None else status
            nt = nt if notes is None else notes[:20000]
            if not st and not nt.strip():
                self.con.execute("DELETE FROM catalog_meta WHERE key=?", (key,))
            else:
                self.con.execute("INSERT INTO catalog_meta(key,status,notes,updated) VALUES(?,?,?,?) ON CONFLICT(key) "
                                 "DO UPDATE SET status=excluded.status, notes=excluded.notes, updated=excluded.updated",
                                 (key, st, nt, time.time()))
            self.con.commit()
        return dict(key=key, status=st, notes=nt)

    def shelves(self) -> list[dict]:
        with self._lock:
            rows = self.con.execute(
                "SELECT s.id, s.name, s.created, COUNT(i.key) FROM shelves s LEFT JOIN shelf_items i ON i.shelf_id=s.id "
                "GROUP BY s.id ORDER BY s.name COLLATE NOCASE").fetchall()
        return [dict(id=i, name=n, created=c, count=k) for i, n, c, k in rows]

    def create_shelf(self, name: str) -> dict:
        name = re.sub(r"\s+", " ", name or "").strip()[:60]
        if not name:
            raise ValueError("give the shelf a name")
        with self._lock:
            if self.con.execute("SELECT 1 FROM shelves WHERE name=? COLLATE NOCASE", (name,)).fetchone():
                raise ValueError("a shelf with that name already exists")
            cur = self.con.execute("INSERT INTO shelves(name, created) VALUES(?,?)", (name, time.time()))
            self.con.commit()
        return dict(id=cur.lastrowid, name=name, count=0)

    def rename_shelf(self, shelf_id: int, name: str) -> dict:
        name = re.sub(r"\s+", " ", name or "").strip()[:60]
        if not name:
            raise ValueError("give the shelf a name")
        with self._lock:
            clash = self.con.execute("SELECT id FROM shelves WHERE name=? COLLATE NOCASE", (name,)).fetchone()
            if clash and clash[0] != shelf_id:
                raise ValueError("a shelf with that name already exists")
            n = self.con.execute("UPDATE shelves SET name=? WHERE id=?", (name, shelf_id)).rowcount
            self.con.commit()
        if not n:
            raise KeyError(shelf_id)
        return dict(id=shelf_id, name=name)

    def delete_shelf(self, shelf_id: int) -> bool:
        with self._lock:
            self.con.execute("DELETE FROM shelf_items WHERE shelf_id=?", (shelf_id,))
            n = self.con.execute("DELETE FROM shelves WHERE id=?", (shelf_id,)).rowcount
            self.con.commit()
        return n > 0

    def shelve(self, shelf_id: int, keys: list[str], add: bool = True) -> int:
        with self._lock:
            if not self.con.execute("SELECT 1 FROM shelves WHERE id=?", (shelf_id,)).fetchone():
                raise KeyError(shelf_id)
            n = 0
            for k in keys[:5000]:
                if add:
                    n += self.con.execute("INSERT OR IGNORE INTO shelf_items(shelf_id,key,added) VALUES(?,?,?)",
                                          (shelf_id, k, time.time())).rowcount
                else:
                    n += self.con.execute("DELETE FROM shelf_items WHERE shelf_id=? AND key=?", (shelf_id, k)).rowcount
            self.con.commit()
        return n

    def item_shelves(self) -> dict[str, list[int]]:
        with self._lock:
            rows = self.con.execute("SELECT key, shelf_id FROM shelf_items").fetchall()
        out: dict[str, list[int]] = {}
        for k, s in rows:
            out.setdefault(k, []).append(s)
        return out

    # ---------------------------------------------------------------- items
    def _items(self, store) -> list[dict]:
        """Papers/pages from the knowledge store + one item per downloaded course."""
        files = self.files.list() if self.files is not None else []
        pdfs: dict[str, list[dict]] = {}
        courses: dict[str, dict] = {}
        seen_file: set[tuple] = set()  # the same file downloaded by several chats is listed once (newest copy)
        for f in files:  # newest first
            ident = (f["category"], f["source_url"] or f["name"], f["section"])
            if ident in seen_file:
                continue
            seen_file.add(ident)
            if f["category"] == "Research papers" and f["source_url"]:
                pdfs.setdefault(f["source_url"], []).append(dict(id=f["id"], name=f["name"], ext=f["ext"], size=f["size"]))
            elif f["category"] == "Courses" and f["page_url"]:
                c = courses.setdefault(f["page_url"], dict(
                    key=f"course:{f['page_url']}", kind="course", title=f["group"], url=f["page_url"], source=f["source"],
                    year="", tier="", score=None, topic="", summary="", authors=[], added=f["added"], files=[]))
                if f["ext"] != "url":
                    c["files"].append(dict(id=f["id"], name=f["name"], ext=f["ext"], size=f["size"], section=f["section"]))
                c["added"] = max(c["added"], f["added"])
        items = []
        for d in store.iter_meta():
            try:
                authors = json.loads(d.get("authors") or "[]")
            except ValueError:
                authors = []
            try:
                added_ts = datetime.fromisoformat(d["added_at"]).timestamp() if d.get("added_at") else 0.0
            except ValueError:
                added_ts = 0.0
            items.append(dict(
                key=d["url"], kind=d.get("kind") or "paper", title=d.get("title") or d["url"], url=d["url"],
                source=d.get("source") or "", year=(d.get("published") or "")[:4], tier=d.get("tier") or "",
                score=d.get("score"), topic=d.get("topic") or "", summary=(d.get("summary") or "")[:600],
                authors=authors[:6] if isinstance(authors, list) else [], citations=d.get("citations"),
                license=d.get("license") or "", full_text=d.get("text_status") == "full", added=added_ts,
                files=pdfs.get(d["url"], [])))
        items += list(courses.values())
        return items

    def listing(self, store, q: str = "", shelf: int | None = None, topic: str = "", status: str = "",
                kind: str = "", notes: bool = False, limit: int = 100, offset: int = 0, sort: str = "added") -> dict:
        items = self._items(store)
        meta = self.meta()
        shelves_of = self.item_shelves()
        for it in items:
            m = meta.get(it["key"], {})
            it["status"], it["notes"] = m.get("status", ""), m.get("notes", "")
            it["has_notes"] = bool(it["notes"].strip())
            it["shelves"] = shelves_of.get(it["key"], [])

        # facets over everything, so the shelf panel always shows full counts
        topics: dict[str, int] = {}
        for it in items:
            if it["topic"]:
                topics[it["topic"]] = topics.get(it["topic"], 0) + 1
        counts = dict(all=len(items), papers=sum(1 for i in items if i["kind"] != "course"),
                      courses=sum(1 for i in items if i["kind"] == "course"),
                      notes=sum(1 for i in items if i["has_notes"]),
                      **{s: sum(1 for i in items if i["status"] == s) for s in STATUSES})

        sel = items
        if shelf is not None:
            sel = [i for i in sel if shelf in i["shelves"]]
        if topic:
            sel = [i for i in sel if i["topic"] == topic]
        if status:
            sel = [i for i in sel if i["status"] == status]
        if kind == "papers":
            sel = [i for i in sel if i["kind"] != "course"]
        elif kind == "courses":
            sel = [i for i in sel if i["kind"] == "course"]
        if notes:
            sel = [i for i in sel if i["has_notes"]]
        words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 1]
        if words:
            def hay(i):
                return f"{i['title']} {i['summary']} {i['source']} {' '.join(i['authors'])} {i['notes']}".lower()
            sel = [i for i in sel if all(w in hay(i) for w in words)]
        key = {"title": lambda i: i["title"].lower(), "year": lambda i: i["year"] or "0",
               "score": lambda i: i["score"] or 0}.get(sort, lambda i: i["added"])
        sel = sorted(sel, key=key, reverse=sort != "title")
        return dict(items=sel[offset:offset + limit], total=len(sel), counts=counts,
                    topics=sorted(({"slug": k, "name": topic_name(k), "count": v} for k, v in topics.items()),
                                  key=lambda t: -t["count"]),
                    shelves=self.shelves())

    def item(self, store, key: str) -> dict | None:
        for it in self._items(store):
            if it["key"] == key:
                m = self.meta().get(key, {})
                it["status"], it["notes"] = m.get("status", ""), m.get("notes", "")
                it["shelves"] = self.item_shelves().get(key, [])
                if it["kind"] != "course":
                    doc = store.get_doc(key) or {}
                    it["summary"] = (doc.get("summary") or it["summary"])[:4000]
                return it
        return None
