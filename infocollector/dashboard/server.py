"""FastAPI app for the local dashboard. Binds to 127.0.0.1 only.

Protection against other websites poking a localhost server from your browser:
* Host header must be localhost / 127.0.0.1 (blocks DNS-rebinding).
* Every state-changing request must carry the header `X-InfoCollector: 1`. Browsers cannot add a custom header
  to a cross-site request without a CORS preflight, and this server never answers preflights.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import config, llm
from ..keys import POOL
from . import materials
from .agent import DEPTHS, JobManager
from .catalog import Catalog
from .chats import ChatStore
from .files import FileStore, reveal
from .policy import POLICIES, accept, ai_text_policy, consent
from .tutor import TutorStore

STATIC = Path(__file__).parent / "static"
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


class NewChat(BaseModel):
    title: str = "New chat"


class ChatPatch(BaseModel):
    title: str | None = None
    pinned: bool | None = None


class NewMessage(BaseModel):
    content: str
    depth: str = "standard"


class TutorSetup(BaseModel):
    goal: str = ""
    level: str = ""
    known: str = ""
    style: str = ""
    collect: bool = True
    material: str = ""          # the learner's own notes, roadmap, question paper or extracted file text
    material_name: str = ""     # file name when it came from an upload


class MaterialFile(BaseModel):
    filename: str
    data: str                   # base64 file contents


class TutorJump(BaseModel):
    module: int


class Settings(BaseModel):
    gemini_model: str | None = None
    gemini_fast_model: str | None = None
    ai_text_policy: str | None = None


class NewKey(BaseModel):
    key: str
    label: str = ""


class KeyPatch(BaseModel):
    label: str | None = None
    enabled: bool | None = None


class KeyMove(BaseModel):
    direction: int


class RevealBody(BaseModel):
    file_id: int | None = None
    folder: str | None = None


class DeleteFiles(BaseModel):
    ids: list[int]


class CatalogPatch(BaseModel):
    key: str
    status: str | None = None
    notes: str | None = None


class ShelfBody(BaseModel):
    name: str


class ShelfItems(BaseModel):
    keys: list[str]
    add: bool = True


class ImportBody(BaseModel):
    filename: str
    text: str
    topic: str = ""


def _write_env(path: Path, updates: dict[str, str]) -> None:
    """Set KEY=VALUE lines in a .env file, keeping everything else."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    seen = set()
    for i, ln in enumerate(lines):
        m = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", ln)
        if m and m.group(1) in updates:
            lines[i] = f"{m.group(1)}={updates[m.group(1)]}"
            seen.add(m.group(1))
    lines += [f"{k}={v}" for k, v in updates.items() if k not in seen]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _clean(text: str | None) -> str:
    """Plain text for display: drop HTML/XML tags (some abstracts arrive as JATS markup) and ** highlights."""
    t = re.sub(r"<[^>]{1,200}>", " ", text or "")
    t = t.replace("**", "")
    return re.sub(r"\s+", " ", t).strip()


def create_app() -> FastAPI:
    app = FastAPI(title="infocollector dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    chats = ChatStore(config.HOME / "chats.sqlite")
    files = FileStore(chats, config.HOME / "documents")
    tutor = TutorStore(chats)
    jobs = JobManager(chats, files, tutor)
    catalog = Catalog(chats, files)
    app.state.chats, app.state.jobs, app.state.files, app.state.catalog = chats, jobs, files, catalog
    app.state.last_seen = time.time()

    @app.middleware("http")
    async def guard(request: Request, call_next):
        app.state.last_seen = time.time()  # any request from an open window counts as activity
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].lower()
        if host not in _ALLOWED_HOSTS:
            return JSONResponse({"detail": "forbidden host"}, status_code=403)
        if request.method not in ("GET", "HEAD") and request.headers.get("x-infocollector") != "1":
            return JSONResponse({"detail": "missing X-InfoCollector header"}, status_code=403)
        resp = await call_next(request)
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    # ---------------------------------------------------------------- pages
    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # ---------------------------------------------------------------- status & settings
    @app.get("/api/status")
    def status():
        from ..storage import LayeredStore

        try:
            s = LayeredStore().stats()
            store = dict(docs=s["total_docs"], blocks=len(s["blocks"]), mb=round(s["raw_text_bytes"] / 1e6, 1))
        except Exception:
            store = dict(docs=0, blocks=0, mb=0)
        keys = POOL.list()
        return dict(provider=llm.provider(), llm=llm.describe(), keys=keys, ai_text_policy=ai_text_policy(),
                    consent=consent(),
                    keys_ready=sum(1 for k in keys if k["status"] in ("ok", "unused")),
                    gemini_model=config.get("gemini_model"), gemini_fast_model=config.get("gemini_fast_model"),
                    depths=list(DEPTHS), store=store, home=str(config.HOME))

    @app.post("/api/settings")
    def save_settings(s: Settings):
        updates = {}
        if s.ai_text_policy is not None:
            if s.ai_text_policy not in POLICIES:
                raise HTTPException(400, f"ai_text_policy must be one of {', '.join(POLICIES)}")
            updates["INFOCOLLECTOR_AI_TEXT_POLICY"] = s.ai_text_policy
            config._VALUES["ai_text_policy"] = s.ai_text_policy
        for field, env in (("gemini_model", "INFOCOLLECTOR_GEMINI_MODEL"),
                           ("gemini_fast_model", "INFOCOLLECTOR_GEMINI_FAST_MODEL")):
            v = getattr(s, field)
            if v:
                if not re.fullmatch(r"[a-z0-9.\-]{3,60}", v.strip()):
                    raise HTTPException(400, f"invalid model id: {v}")
                updates[env] = v.strip()
                config._VALUES[field] = v.strip()
        if updates:
            _write_env(config.HOME / ".env", updates)  # private to this PC; loaded at every start
            for k, v in updates.items():
                if v:
                    os.environ[k] = v
                else:
                    os.environ.pop(k, None)
        return status()

    # ---------------------------------------------------------------- Gemini keys (failover pool)
    def _key_call(fn):
        try:
            return fn()
        except KeyError:
            raise HTTPException(404, "no such key") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/keys")
    def list_keys():
        return POOL.list()

    @app.post("/api/keys")
    def add_key(body: NewKey):
        return _key_call(lambda: POOL.add(body.key, body.label))

    @app.patch("/api/keys/{key_id}")
    def patch_key(key_id: str, body: KeyPatch):
        return _key_call(lambda: POOL.update(key_id, body.label, body.enabled))

    @app.delete("/api/keys/{key_id}")
    def delete_key(key_id: str):
        _key_call(lambda: POOL.remove(key_id))
        return {"ok": True}

    @app.post("/api/keys/{key_id}/move")
    def move_key(key_id: str, body: KeyMove):
        return _key_call(lambda: POOL.move(key_id, 1 if body.direction > 0 else -1))

    @app.post("/api/keys/{key_id}/test")
    def test_key(key_id: str):
        """One tiny request with exactly this key (no failover), to check it works."""
        from ..keys import classify, short_error

        st = _key_call(lambda: POOL._find(key_id))
        t0 = time.time()
        try:
            r = llm._client_for(st.key).models.generate_content(model=str(config.get("gemini_fast_model")),
                                                                 contents="Reply with the single word: ok")
            POOL.ok(st)
            return dict(ok=True, ms=round((time.time() - t0) * 1000), reply=(r.text or "").strip()[:40],
                        key=st.public())
        except Exception as e:  # report, don't raise
            kind = classify(e)
            if kind:
                POOL.fail(st, kind, short_error(e))
            return dict(ok=False, ms=round((time.time() - t0) * 1000), error=short_error(e), key=st.public())

    # ---------------------------------------------------------------- import a reading list (paperclip)
    @app.post("/api/import")
    def import_list(body: ImportBody):
        import tempfile

        from .. import importers, storage
        from ..ranker import rank

        suffix = Path(body.filename).suffix.lower()
        if suffix not in (".bib", ".ris", ".txt", ".csv", ""):
            raise HTTPException(400, "attach a .bib, .ris or .txt list of DOIs / arXiv ids / links")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / ("list" + (suffix or ".txt"))
            f.write_text(body.text[:2_000_000], encoding="utf-8")
            docs = importers.read_any(f)
        if not docs:
            raise HTTPException(400, "no papers recognised in that file")
        docs = [importers.resolve(x) for x in docs[:200]]
        docs = [x for x in docs if x.title]
        topic = body.topic.strip() or Path(body.filename).stem or "imported"
        rank(docs, topic)
        st = storage.LayeredStore()
        added = sum(1 for x in docs if st.add(x, topic))
        return dict(read=len(docs), added=added, topic=topic)

    # ---------------------------------------------------------------- library (collected documents)
    # ---------------------------------------------------------------- rules & privacy acceptance
    @app.get("/api/consent")
    def get_consent():
        return consent()

    @app.post("/api/consent")
    def post_consent():
        return accept()

    # ---------------------------------------------------------------- catalogue (shelves, status, notes)
    def _store():
        from ..storage import LayeredStore

        return LayeredStore()

    def _cat_call(fn):
        try:
            return fn()
        except KeyError:
            raise HTTPException(404, "no such shelf") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/catalog")
    def catalog_list(q: str = "", shelf: int | None = None, topic: str = "", status: str = "", kind: str = "",
                     notes: bool = False, limit: int = 100, offset: int = 0, sort: str = "added"):
        return catalog.listing(_store(), q=q[:200], shelf=shelf, topic=topic, status=status, kind=kind, notes=notes,
                               limit=max(1, min(limit, 500)), offset=max(0, offset), sort=sort)

    @app.get("/api/catalog/item")
    def catalog_item(key: str):
        it = catalog.item(_store(), key)
        if it is None:
            raise HTTPException(404, "not in the catalogue")
        return it

    @app.patch("/api/catalog/item")
    def catalog_patch(body: CatalogPatch):
        return _cat_call(lambda: catalog.set_meta(body.key, body.status, body.notes))

    @app.get("/api/shelves")
    def shelves_list():
        return catalog.shelves()

    @app.post("/api/shelves")
    def shelves_create(body: ShelfBody):
        return _cat_call(lambda: catalog.create_shelf(body.name))

    @app.patch("/api/shelves/{shelf_id}")
    def shelves_rename(shelf_id: int, body: ShelfBody):
        return _cat_call(lambda: catalog.rename_shelf(shelf_id, body.name))

    @app.delete("/api/shelves/{shelf_id}")
    def shelves_delete(shelf_id: int):
        if not catalog.delete_shelf(shelf_id):
            raise HTTPException(404, "no such shelf")
        return {"ok": True}

    @app.post("/api/shelves/{shelf_id}/items")
    def shelves_items(shelf_id: int, body: ShelfItems):
        return {"changed": _cat_call(lambda: catalog.shelve(shelf_id, body.keys, body.add))}

    @app.get("/api/library")
    def library(q: str = "", limit: int = 40, offset: int = 0):
        from .. import search, storage

        st = storage.LayeredStore()
        limit = max(1, min(limit, 100))
        if q.strip():
            rows = search.search(st, q.strip()[:300], n=limit, offset=max(0, offset))
            items = [dict(title=r["title"], url=r["url"], source=r.get("source"), kind=r.get("kind"),
                          tier=r.get("tier"), score=r.get("score"), year=(r.get("published") or "")[:4],
                          license=r.get("license"), snippet=_clean(r.get("snippet"))[:240])
                     for r in rows]
        else:
            docs = sorted(st.iter_docs(), key=lambda d: d.get("added_at") or 0, reverse=True)
            items = [dict(title=d["title"], url=d["url"], source=d["source"], kind=d["kind"], tier=d["tier"],
                          score=d["score"], year=(d["published"] or "")[:4], license=d["license"],
                          snippet=_clean(d["summary"])[:240], topic=d["block"].split("/")[-1].removesuffix(".sqlite"))
                     for d in docs[offset:offset + limit]]
        s = st.stats()
        return dict(items=items, total=s["total_docs"],
                    blocks=[dict(layer=b["layer"], topic=b["topic"], docs=b["docs"]) for b in s["blocks"]],
                    by_source=s.get("by_source", {}), by_tier=s.get("by_tier", {}))

    # ---------------------------------------------------------------- chats
    @app.get("/api/chats")
    def list_chats():
        tutors = tutor.ids()
        return [c | {"kind": "tutor" if c["id"] in tutors else "chat"} for c in chats.list_chats()]

    @app.post("/api/chats")
    def new_chat(body: NewChat):
        return chats.create_chat(body.title)

    @app.patch("/api/chats/{chat_id}")
    def patch_chat(chat_id: int, body: ChatPatch):
        c = chats.update_chat(chat_id, body.title, body.pinned)
        if not c:
            raise HTTPException(404, "no such chat")
        if body.title and not jobs.active_for(chat_id):  # the chat's documents folder follows its name
            files.rename_chat_folder(chat_id, c["title"])
        return c

    # ---------------------------------------------------------------- documents (real files)
    @app.get("/api/files")
    def list_files(chat_id: int | None = None, q: str = "", category: str = ""):
        rows = files.list(chat_id=chat_id, q=q.strip()[:200], category=category or None)
        return dict(files=rows, folders=files.folders(), total_bytes=sum(r["size"] for r in rows),
                    root=str(files.root))

    def _file_or_404(file_id: int):
        got = files.get(file_id)
        if not got or not got[1].is_file():
            raise HTTPException(404, "file not found (it may have been moved or deleted)")
        return got

    @app.get("/api/files/{file_id}/content")
    def file_content(file_id: int, download: bool = False):
        row, path = _file_or_404(file_id)
        media = {"pdf": "application/pdf", "txt": "text/plain; charset=utf-8", "md": "text/plain; charset=utf-8",
                 "py": "text/plain; charset=utf-8", "csv": "text/csv"}.get(row["ext"], "application/octet-stream")
        return FileResponse(path, media_type=media, filename=row["name"],
                            content_disposition_type="attachment" if download else "inline")

    @app.get("/api/files/zip")
    def files_zip(ids: str):
        import tempfile
        import zipfile

        wanted = [int(x) for x in ids.split(",") if x.strip().isdigit()][:2000]
        if not wanted:
            raise HTTPException(400, "select at least one file")
        spool = tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024)
        n = 0
        with zipfile.ZipFile(spool, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            used: set[str] = set()
            for fid in wanted:
                got = files.get(fid)
                if not got or not got[1].is_file():
                    continue
                row, path = got
                arc = f"{row['folder']}/{row['path']}"
                k = 2
                while arc in used:
                    stem, dot, ext = arc.rpartition(".")
                    arc = f"{stem} ({k}).{ext}" if dot else f"{arc} ({k})"
                    k += 1
                used.add(arc)
                # PDFs are already compressed; storing them is much faster than re-deflating
                z.write(path, arc, compress_type=zipfile.ZIP_STORED if row["ext"] in ("pdf", "zip") else None)
                n += 1
        if not n:
            raise HTTPException(404, "none of the selected files exist anymore")
        size = spool.tell()
        spool.seek(0)
        name = f"Research Collector - {n} file{'s' if n != 1 else ''} - {time.strftime('%Y-%m-%d %H-%M')}.zip"

        def stream():
            try:
                while chunk := spool.read(1024 * 1024):
                    yield chunk
            finally:
                spool.close()

        return StreamingResponse(stream(), media_type="application/zip", headers={
            "Content-Disposition": f"attachment; filename=\"{name}\"", "Content-Length": str(size)})

    @app.post("/api/files/reveal")
    def files_reveal(body: RevealBody):
        if body.file_id is not None:
            _, path = _file_or_404(body.file_id)
        elif body.folder:
            path = files.folder_path(body.folder)
            if path is None:
                raise HTTPException(404, "folder not found")
        else:
            path = files.root
        reveal(path)
        return {"ok": True, "path": str(path)}

    @app.post("/api/files/delete")
    def files_delete(body: DeleteFiles):
        return {"deleted": files.delete(body.ids[:5000])}

    @app.delete("/api/chats/{chat_id}")
    def delete_chat(chat_id: int):
        j = jobs.active_for(chat_id)
        if j:
            jobs.cancel(j.id)
        if not chats.delete_chat(chat_id):
            raise HTTPException(404, "no such chat")
        return {"ok": True}

    @app.get("/api/chats/{chat_id}/messages")
    def get_messages(chat_id: int):
        if not chats.get_chat(chat_id):
            raise HTTPException(404, "no such chat")
        j = jobs.active_for(chat_id)
        return dict(messages=chats.messages(chat_id), active_job=j.id if j else None)

    @app.post("/api/chats/{chat_id}/messages")
    def post_message(chat_id: int, body: NewMessage):
        if not chats.get_chat(chat_id):
            raise HTTPException(404, "no such chat")
        text = body.content.strip()
        if not text:
            raise HTTPException(400, "empty message")
        try:
            job, user_msg = jobs.start(chat_id, text[:8000], body.depth)
        except RuntimeError as e:
            raise HTTPException(409, str(e)) from None
        return dict(job_id=job.id, user_message=user_msg)

    # ---------------------------------------------------------------- tutor courses
    @app.post("/api/tutor/extract")
    def extract_material(body: MaterialFile):
        """Text from a PDF, Word, PowerPoint or text file, extracted locally, for the learner to check before starting."""
        import base64
        import binascii

        if len(body.data) > 28_000_000:   # ~20 MB file
            raise HTTPException(413, "that file is too large (limit 20 MB)")
        try:
            data = base64.b64decode(body.data, validate=False)
        except (binascii.Error, ValueError):
            raise HTTPException(400, "couldn't read the uploaded file") from None
        try:
            text = materials.extract_text(body.filename, data)
        except materials.UnsupportedFile as e:
            raise HTTPException(400, str(e)) from None
        return dict(filename=body.filename[:200], text=text, chars=len(text), truncated=len(text) >= materials.MAX_CHARS)

    @app.post("/api/tutor")
    def new_course(body: TutorSetup):
        goal, material = body.goal.strip(), body.material.strip()[:materials.MAX_CHARS]
        name = body.material_name.strip()[:200]
        if not goal and not material:
            raise HTTPException(400, "tell the tutor what you want to learn, or add your material")
        if not goal:
            goal = f"Learn everything in {name}" if name else "Learn everything in my notes"
        profile = dict(goal=goal[:400], level=body.level.strip()[:400], known=body.known.strip()[:400],
                       style=body.style.strip()[:200], collect=body.collect)
        if material:
            kind = {".pdf": "PDF file", ".docx": "Word file", ".pptx": "PowerPoint file"}.get(
                re.sub(r"^.*(\.[A-Za-z0-9]+)$", r"\1", name).lower(), "file") if name else ""
            profile.update(material=material, material_name=name, material_kind=kind)
        chat = chats.create_chat(f"Tutor: {(name or goal)[:80]}")
        tutor.create(chat["id"], profile)
        intro = f"I want to learn: {profile['goal']}" + (f"\nAbout me: {profile['level']}" if profile["level"] else "") \
            + (f"\nI already know: {profile['known']}" if profile["known"] else "") \
            + (f"\nMy material: {name or 'pasted text'} ({len(material):,} characters)" if material else "")
        job, user_msg = jobs.start(chat["id"], intro, "standard")
        return dict(chat=chat | {"kind": "tutor"}, job_id=job.id, user_message=user_msg)

    @app.get("/api/tutor/{chat_id}")
    def get_course(chat_id: int):
        t = tutor.get(chat_id)
        if not t:
            raise HTTPException(404, "not a tutor course")
        t["profile"] = {k: v for k, v in t["profile"].items() if k != "material"}   # can be 60k characters
        for m in (t.get("syllabus") or {}).get("modules", []):
            m.pop("material", None)
        return t

    @app.post("/api/tutor/{chat_id}/module")
    def jump_module(chat_id: int, body: TutorJump):
        t = tutor.get(chat_id)
        if not t or not t["syllabus"]:
            raise HTTPException(404, "this course has no syllabus yet")
        if not 0 <= body.module < len(t["syllabus"]["modules"]):
            raise HTTPException(400, "no such module")
        if jobs.active_for(chat_id):
            raise HTTPException(409, "the tutor is still writing")
        tutor.set_module(chat_id, body.module)
        return tutor.get(chat_id)

    # ---------------------------------------------------------------- job events (Server-Sent Events)
    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: str, request: Request, since: int = 0):
        job = jobs.jobs.get(job_id)
        if not job:
            raise HTTPException(404, "no such job")

        async def gen():
            i = since
            while True:
                if await request.is_disconnected():
                    return
                events, done = await asyncio.to_thread(job.wait_events, i, 10.0)
                for ev in events:
                    i += 1
                    yield f"id: {i}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
                if done and i >= len(job.events):
                    return
                if not events:
                    yield ": keep-alive\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        return {"ok": jobs.cancel(job_id)}

    return app


def serve(port: int = 8765, open_browser: bool = True, exit_when_idle: float = 0) -> None:
    """Run the dashboard. With exit_when_idle > 0 (used by the desktop app) the server stops by itself once no
    window has talked to it for that many seconds and no research is running: open windows poll every 20 s."""
    import threading
    import webbrowser

    import uvicorn

    url = f"http://127.0.0.1:{port}"
    print(f"infocollector dashboard running at {url}  (Ctrl+C to stop)\nLLM: {llm.describe()}", flush=True)
    app = create_app()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    if open_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    if exit_when_idle > 0:
        def watch():
            while not server.should_exit:
                time.sleep(5)
                busy = any(not j.done for j in list(app.state.jobs.jobs.values()))
                if not busy and time.time() - app.state.last_seen > exit_when_idle:
                    print(f"no window for {int(exit_when_idle)} s and nothing running: stopping", flush=True)
                    server.should_exit = True

        threading.Thread(target=watch, name="idle-exit", daemon=True).start()
    server.run()
