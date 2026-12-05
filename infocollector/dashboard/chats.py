"""Saved chats (sqlite at HOME/chats.sqlite): chats you can rename/delete, and their messages."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chats(
    id INTEGER PRIMARY KEY, title TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS messages(
    id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role TEXT NOT NULL, content TEXT NOT NULL, meta TEXT NOT NULL DEFAULT '{}', ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
-- per-chat memory: every document a chat has collected or shown, so follow-ups ("25 more") never repeat
CREATE TABLE IF NOT EXISTS chat_docs(
    chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE, url TEXT NOT NULL, topic TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '', collected INTEGER NOT NULL DEFAULT 0, shown INTEGER NOT NULL DEFAULT 0,
    message_id INTEGER, ts REAL NOT NULL, PRIMARY KEY(chat_id, url)) WITHOUT ROWID;
"""


class ChatStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.con = sqlite3.connect(self.path, check_same_thread=False)
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(_SCHEMA)

    # -- chats
    def list_chats(self) -> list[dict]:
        with self._lock:
            rows = self.con.execute(
                "SELECT c.id, c.title, c.created, c.updated, c.pinned, "
                "(SELECT COUNT(*) FROM messages m WHERE m.chat_id=c.id) "
                "FROM chats c ORDER BY c.pinned DESC, c.updated DESC").fetchall()
        return [dict(id=i, title=t, created=c, updated=u, pinned=bool(p), messages=n) for i, t, c, u, p, n in rows]

    def create_chat(self, title: str = "New chat") -> dict:
        now = time.time()
        with self._lock:
            cur = self.con.execute("INSERT INTO chats(title, created, updated) VALUES(?,?,?)",
                                   (title.strip()[:120] or "New chat", now, now))
            self.con.commit()
        return self.get_chat(cur.lastrowid)

    def get_chat(self, chat_id: int) -> dict | None:
        with self._lock:
            r = self.con.execute("SELECT id, title, created, updated, pinned FROM chats WHERE id=?",
                                 (chat_id,)).fetchone()
        return dict(id=r[0], title=r[1], created=r[2], updated=r[3], pinned=bool(r[4])) if r else None

    def update_chat(self, chat_id: int, title: str | None = None, pinned: bool | None = None) -> dict | None:
        with self._lock:
            if title is not None:
                self.con.execute("UPDATE chats SET title=? WHERE id=?", (title.strip()[:120] or "Untitled", chat_id))
            if pinned is not None:
                self.con.execute("UPDATE chats SET pinned=? WHERE id=?", (int(pinned), chat_id))
            self.con.commit()
        return self.get_chat(chat_id)

    def delete_chat(self, chat_id: int) -> bool:
        with self._lock:
            n = self.con.execute("DELETE FROM chats WHERE id=?", (chat_id,)).rowcount
            self.con.commit()
        return n > 0

    # -- messages
    def add_message(self, chat_id: int, role: str, content: str, meta: dict | None = None) -> dict:
        now = time.time()
        with self._lock:
            cur = self.con.execute("INSERT INTO messages(chat_id, role, content, meta, ts) VALUES(?,?,?,?,?)",
                                   (chat_id, role, content, json.dumps(meta or {}, ensure_ascii=False), now))
            self.con.execute("UPDATE chats SET updated=? WHERE id=?", (now, chat_id))
            self.con.commit()
        return dict(id=cur.lastrowid, chat_id=chat_id, role=role, content=content, meta=meta or {}, ts=now)

    # -- per-chat document memory
    def remember_docs(self, chat_id: int, docs: list[dict], message_id: int | None = None) -> None:
        """docs: [{url, topic, title, collected: bool, shown: bool}]. Flags only ever turn on."""
        now = time.time()
        with self._lock:
            for d in docs:
                if not d.get("url"):
                    continue
                self.con.execute(
                    "INSERT INTO chat_docs(chat_id, url, topic, title, collected, shown, message_id, ts) "
                    "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(chat_id, url) DO UPDATE SET "
                    "collected = MAX(collected, excluded.collected), shown = MAX(shown, excluded.shown)",
                    (chat_id, d["url"], d.get("topic", ""), d.get("title", "")[:300], int(bool(d.get("collected"))),
                     int(bool(d.get("shown"))), message_id, now))
            self.con.commit()

    def chat_urls(self, chat_id: int, shown_only: bool = False) -> set[str]:
        q = "SELECT url FROM chat_docs WHERE chat_id=?" + (" AND shown=1" if shown_only else "")
        with self._lock:
            return {r[0] for r in self.con.execute(q, (chat_id,))}

    def chat_topics(self, chat_id: int) -> list[dict]:
        """Topics researched in this chat with how many documents were collected / shown for each."""
        with self._lock:
            rows = self.con.execute(
                "SELECT topic, SUM(collected), SUM(shown), COUNT(*) FROM chat_docs WHERE chat_id=? "
                "GROUP BY topic ORDER BY MIN(ts)", (chat_id,)).fetchall()
        return [dict(topic=t, collected=c or 0, shown=s or 0, total=n) for t, c, s, n in rows]

    def messages(self, chat_id: int, limit: int | None = None) -> list[dict]:
        q = "SELECT id, role, content, meta, ts FROM messages WHERE chat_id=? ORDER BY id"
        with self._lock:
            rows = self.con.execute(q, (chat_id,)).fetchall()
        rows = rows[-limit:] if limit else rows
        return [dict(id=i, chat_id=chat_id, role=r, content=c, meta=json.loads(m or "{}"), ts=t) for i, r, c, m, t in rows]
