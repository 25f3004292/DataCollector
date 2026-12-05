"""Downloaded documents (real files) organised per chat, plus their index.

On disk, under HOME/documents:

    2026-11-22 18-40 — Quantum machine learning/          <- one folder per chat (date + time it started)
        Research papers/Quantum machine learning/2023 - Quantum Machine Learning—An Overview.pdf
        Courses/MIT OCW - 6.034 Artificial Intelligence (Fall 2010)/Readings/Boosting Notes.pdf

The index (table `files` in chats.sqlite) remembers where every file came from. Files are kept when a chat is
deleted: the documents are the valuable part. Within one chat the same file is never saved twice (same bytes or
same source URL).
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files(
    id INTEGER PRIMARY KEY, chat_id INTEGER, message_id INTEGER, folder TEXT NOT NULL, relpath TEXT NOT NULL,
    name TEXT NOT NULL, category TEXT NOT NULL, grp TEXT NOT NULL DEFAULT '', section TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'other', title TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '', page_url TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL, added REAL NOT NULL, UNIQUE(folder, relpath));
CREATE INDEX IF NOT EXISTS files_chat ON files(chat_id, added);
CREATE INDEX IF NOT EXISTS files_sha ON files(sha256);
CREATE TABLE IF NOT EXISTS chat_folders(chat_id INTEGER PRIMARY KEY, folder TEXT NOT NULL UNIQUE);
"""

CATEGORIES = ("Research papers", "Courses")
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def safe_name(s: str, max_len: int = 90) -> str:
    """A file/folder name that is valid on Windows, macOS and Linux."""
    s = _BAD.sub(" ", s or "").replace(" ", " ")
    s = re.sub(r"\s+", " ", s).strip().strip(".")
    s = re.sub(r"\s+(\.[A-Za-z0-9]{1,5})$", r"\1", s)  # "paper ?.pdf" -> "paper.pdf", not "paper .pdf"
    if not s:
        s = "untitled"
    if s.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                                   *(f"LPT{i}" for i in range(1, 10))}:
        s = "_" + s
    if len(s) > max_len:
        stem, dot, ext = s.rpartition(".")
        s = (stem[: max_len - len(ext) - 2].rstrip() + "." + ext) if dot and len(ext) <= 5 else s[:max_len].rstrip()
    return s


class FileStore:
    def __init__(self, chats, root: Path):
        self.chats = chats            # ChatStore (shares its sqlite connection and lock)
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock: threading.Lock = chats._lock
        self.con: sqlite3.Connection = chats.con
        with self._lock:
            self.con.executescript(_SCHEMA)
            self.con.commit()

    # ---------------------------------------------------------------- chat folders
    def chat_folder(self, chat_id: int, create: bool = True) -> str | None:
        with self._lock:
            r = self.con.execute("SELECT folder FROM chat_folders WHERE chat_id=?", (chat_id,)).fetchone()
        if r:
            return r[0]
        if not create:
            return None
        chat = self.chats.get_chat(chat_id) or {"title": f"Chat {chat_id}", "created": time.time()}
        stamp = time.strftime("%Y-%m-%d %H-%M", time.localtime(chat["created"]))
        base = safe_name(f"{stamp} — {chat['title']}", 100)
        name, n = base, 2
        with self._lock:
            while self.con.execute("SELECT 1 FROM chat_folders WHERE folder=?", (name,)).fetchone() \
                    or (self.root / name).exists():
                name, n = f"{base} ({n})", n + 1
            self.con.execute("INSERT INTO chat_folders(chat_id, folder) VALUES(?,?)", (chat_id, name))
            self.con.commit()
        (self.root / name).mkdir(parents=True, exist_ok=True)
        return name

    def rename_chat_folder(self, chat_id: int, title: str) -> str | None:
        """Keep the date/time prefix, follow the chat's new title. No-op if the chat has no folder yet."""
        old = self.chat_folder(chat_id, create=False)
        if not old:
            return None
        prefix = old.split(" — ", 1)[0]
        new_base = safe_name(f"{prefix} — {title}", 100)
        if new_base == old:
            return old
        new, n = new_base, 2
        while (self.root / new).exists():
            new, n = f"{new_base} ({n})", n + 1
        try:
            os.replace(self.root / old, self.root / new)
        except OSError:
            return old  # a file is open somewhere; keep the old name
        with self._lock:
            self.con.execute("UPDATE chat_folders SET folder=? WHERE chat_id=?", (new, chat_id))
            self.con.execute("UPDATE files SET folder=? WHERE folder=?", (new, old))
            self.con.commit()
        return new

    # ---------------------------------------------------------------- saving
    def known(self, chat_id: int, source_url: str = "", sha256: str = "") -> bool:
        with self._lock:
            return bool(self.con.execute(
                "SELECT 1 FROM files WHERE chat_id=? AND ((?<>'' AND source_url=?) OR (?<>'' AND sha256=?)) LIMIT 1",
                (chat_id, source_url, source_url, sha256, sha256)).fetchone())

    def save(self, chat_id: int, data: bytes, *, category: str, group: str, filename: str, section: str = "",
             kind: str = "other", title: str = "", source: str = "", source_url: str = "", page_url: str = "",
             message_id: int | None = None) -> dict | None:
        """Write the file into the chat's folder and index it. None if this chat already has it."""
        sha = hashlib.sha256(data).hexdigest()
        if self.known(chat_id, source_url, sha):
            return None
        folder = self.chat_folder(chat_id)
        parts = [safe_name(category, 40), safe_name(group, 90)] + ([safe_name(section, 60)] if section else [])
        directory = self.root / folder / Path(*parts)
        directory.mkdir(parents=True, exist_ok=True)
        name = safe_name(filename, 110)
        stem, ext = os.path.splitext(name)
        target, n = directory / name, 2
        while target.exists():
            target, n = directory / f"{stem} ({n}){ext}", n + 1
        tmp = target.with_suffix(target.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        rel = target.relative_to(self.root / folder).as_posix()
        row = dict(chat_id=chat_id, message_id=message_id, folder=folder, relpath=rel, name=target.name,
                   category=category, grp=group, section=section, kind=kind, title=title or stem,
                   source=source, source_url=source_url, page_url=page_url, size=len(data), sha256=sha,
                   added=time.time())
        with self._lock:
            cur = self.con.execute(
                "INSERT INTO files(chat_id,message_id,folder,relpath,name,category,grp,section,kind,title,source,"
                "source_url,page_url,size,sha256,added) VALUES(:chat_id,:message_id,:folder,:relpath,:name,:category,"
                ":grp,:section,:kind,:title,:source,:source_url,:page_url,:size,:sha256,:added)", row)
            self.con.commit()
        row["id"] = cur.lastrowid
        return self._public(row)

    # ---------------------------------------------------------------- reading
    _COLS = ("id,chat_id,message_id,folder,relpath,name,category,grp,section,kind,title,source,source_url,"
             "page_url,size,sha256,added")

    def _public(self, r: dict) -> dict:
        p = self.root / r["folder"] / r["relpath"]
        return dict(id=r["id"], chat_id=r["chat_id"], folder=r["folder"], path=r["relpath"], name=r["name"],
                    category=r["category"], group=r["grp"], section=r["section"], kind=r["kind"], title=r["title"],
                    source=r["source"], source_url=r["source_url"], page_url=r["page_url"], size=r["size"],
                    added=r["added"], ext=os.path.splitext(r["name"])[1].lstrip(".").lower(), exists=p.is_file())

    def list(self, chat_id: int | None = None, q: str = "", category: str | None = None,
             message_id: int | None = None) -> list[dict]:
        where, args = [], []
        if chat_id is not None:
            where.append("chat_id=?")
            args.append(chat_id)
        if message_id is not None:
            where.append("message_id=?")
            args.append(message_id)
        if category:
            where.append("category=?")
            args.append(category)
        for word in q.split():
            where.append("(name LIKE ? OR title LIKE ? OR grp LIKE ? OR section LIKE ? OR folder LIKE ?)")
            args += [f"%{word}%"] * 5
        sql = f"SELECT {self._COLS} FROM files" + (" WHERE " + " AND ".join(where) if where else "") + \
              " ORDER BY added DESC, id DESC"
        with self._lock:
            rows = self.con.execute(sql, args).fetchall()
        keys = self._COLS.split(",")
        return [self._public(dict(zip(keys, r))) for r in rows]

    def get(self, file_id: int) -> tuple[dict, Path] | None:
        with self._lock:
            r = self.con.execute(f"SELECT {self._COLS} FROM files WHERE id=?", (file_id,)).fetchone()
        if not r:
            return None
        row = dict(zip(self._COLS.split(","), r))
        path = (self.root / row["folder"] / row["relpath"]).resolve()
        if self.root.resolve() not in path.parents:  # never serve anything outside the documents folder
            return None
        return self._public(row), path

    def folders(self) -> list[dict]:
        with self._lock:
            rows = self.con.execute(
                "SELECT f.folder, f.chat_id, COUNT(*), SUM(f.size), MAX(f.added) FROM files f "
                "GROUP BY f.folder ORDER BY MAX(f.added) DESC").fetchall()
        out = []
        for folder, chat_id, n, size, last in rows:
            chat = self.chats.get_chat(chat_id) if chat_id else None
            out.append(dict(folder=folder, chat_id=chat_id, chat_title=chat["title"] if chat else None,
                            files=n, bytes=size or 0, last=last))
        return out

    def delete(self, ids: list[int]) -> int:
        n = 0
        for i in ids:
            got = self.get(i)
            if not got:
                continue
            _, path = got
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                continue
            with self._lock:
                self.con.execute("DELETE FROM files WHERE id=?", (i,))
                self.con.commit()
            n += 1
            # tidy up now-empty folders up to the documents root
            d = path.parent
            while d != self.root and d.is_dir() and not any(d.iterdir()):
                d.rmdir()
                d = d.parent
        return n

    def folder_path(self, folder: str) -> Path | None:
        p = (self.root / folder).resolve()
        return p if p.is_dir() and self.root.resolve() in p.parents else None


def bytes_from_any_chat(store: FileStore, source_url: str) -> bytes | None:
    """Bytes of the same source file if any chat already downloaded it (saves a re-download)."""
    if not source_url:
        return None
    with store._lock:
        rows = store.con.execute("SELECT folder, relpath FROM files WHERE source_url=? ORDER BY added DESC",
                                 (source_url,)).fetchall()
    for folder, rel in rows:
        p = store.root / folder / rel
        if p.is_file():
            return p.read_bytes()
    return None


def assign_message(store: FileStore, chat_id: int, since: float, message_id: int) -> None:
    """Link the files saved during a turn to that turn's assistant message."""
    with store._lock:
        store.con.execute("UPDATE files SET message_id=? WHERE chat_id=? AND message_id IS NULL AND added>=?",
                          (message_id, chat_id, since))
        store.con.commit()


def copy_if_present(store: FileStore, sha256: str) -> bytes | None:
    """Bytes of a file some other chat already downloaded (so we don't fetch it again)."""
    with store._lock:
        r = store.con.execute("SELECT folder, relpath FROM files WHERE sha256=? LIMIT 1", (sha256,)).fetchone()
    if r:
        p = store.root / r[0] / r[1]
        if p.is_file():
            return p.read_bytes()
    return None


def reveal(path: Path) -> None:
    """Open the OS file manager at `path` (selecting it if it's a file)."""
    import subprocess
    import sys

    if sys.platform.startswith("win"):
        if path.is_file():
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)] if path.is_file() else ["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent if path.is_file() else path)])


__all__ = ["FileStore", "safe_name", "reveal", "CATEGORIES", "copy_if_present"]
