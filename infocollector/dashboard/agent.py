"""The chat agent behind the dashboard.

One user turn:
  0. quick    - greetings / thanks / "what can you do" get an instant reply (no LLM call, no searching)
  1. plan     - the LLM decides what the message is:
                  chat      small talk, nothing to look up
                  question  a direct question: answer it (using the library when it has something relevant)
                  collect   a research request: find new material, one entry per distinct topic
                  search    answer only from what is already collected
                and, using this chat's memory, whether the user wants MORE on a topic already covered
  2. collect  - per topic, run the collector; things the library already has are skipped, and for "more"
                requests it digs deeper than last time so the new results really are new
  3. retrieve - pick sources for the answer; documents this chat has already shown are excluded for "more"
  4. answer   - stream an answer grounded in those sources, citing them as [1], [2], ...
  5. save     - the message keeps its plan, sources and stats; the chat remembers every document it used

Stop works at every step: LLM calls and collection run in worker threads that are abandoned on cancel.
"""

from __future__ import annotations

import queue
import re
import threading
import time
import traceback
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, Field

from .. import llm, net, storage
from .policy import full_text_allowed

MAX_TOPICS = 6
MAX_COUNT = 60
DEPTHS = {
    "quick": dict(limit=10, snowball=0, full_text=False, pages=6, show=6),
    "standard": dict(limit=25, snowball=2, full_text=True, pages=12, show=8),
    "deep": dict(limit=50, snowball=5, full_text=True, pages=25, show=12),
}
DEFAULT_PAPERS = ["arxiv", "openalex", "semanticscholar", "europepmc", "openreview"]
# real files (paper PDFs + course materials) are downloaded in Standard and Deep only; Quick is search-only
DOC_LIMITS = {
    "standard": dict(papers=12, courses=1, course_files=30),
    "deep": dict(papers=30, courses=2, course_files=100),
}
COURSE_SITES = ["mit-ocw", "stanford-see", "caltech-lfd"]


# ------------------------------------------------------------------ instant replies (no LLM, no search)

_GREETING = re.compile(r"^(hi+|hello+|hey+|hiya|yo|hola|namaste|sup|what'?s up|good (morning|afternoon|evening|night)"
                       r"|greetings)( there| again| buddy| friend)?$")
_THANKS = re.compile(r"^(thanks?( you)?( so much| a lot)?|thx|ty|thank u|great|nice|cool|awesome|perfect|ok(ay)?|"
                     r"got it|alright|sounds good|good|fine|k)$")
_BYE = re.compile(r"^(bye|goodbye|see (you|ya)|later|good night|gn|cya)$")
_HELP = re.compile(r"^(help|what can you do|who are you|what are you|how (do|does) (this|it|you) work|"
                   r"what do you do|how to use( this)?)$")

HELP_TEXT = """I'm your research collector. Here's what I can do:

- **Research a subject:** *"find research on quantum machine learning"* - I split your request into topics,
  collect papers (arXiv, OpenAlex, Semantic Scholar, Europe PMC, OpenReview) and lecture notes, and answer with sources.
- **Get more:** *"25 more"* - I remember what this chat already found and only bring new material.
- **Answer questions:** *"what is a qubit?"* - a direct answer, using your library when it has something relevant.
- **Search your library:** *"/search transformers"* - answers only from what you've already collected.

Use **Quick / Standard / Deep** under the input to choose how much to collect."""


def quick_reply(message: str) -> str | None:
    m = re.sub(r"[!.?,:;\s]+$", "", message.strip().lower())
    m = re.sub(r"\s+", " ", m)
    if not m or len(m.split()) > 6:
        return None
    if _GREETING.match(m):
        return ("Hi! What would you like to research? For example: *\"I need information about quantum machine "
                "learning and quantum AI\"*, or ask me a question directly.")
    if _THANKS.match(m):
        return "You're welcome! Ask for more on a topic, a new subject, or a question anytime."
    if _BYE.match(m):
        return "Bye! Your chats and library are saved on this PC."
    if _HELP.match(m):
        return HELP_TEXT
    return None


# ------------------------------------------------------------------ planning

class TopicPlan(BaseModel):
    name: str = Field(description="Short human-readable topic name, e.g. 'Quantum machine learning'")
    query: str = Field(description="Search query for academic APIs: the key technical terms, no filler words")
    include_courses: bool = Field(description="True when the topic is a subject one can study in a university course "
                                              "(e.g. machine learning, quantum computing, algorithms): then free "
                                              "course materials are downloaded too. False for narrow research questions.")
    count: int = Field(default=0, description="How many NEW documents the user asked for on this topic (0 = not said)")


class Plan(BaseModel):
    intent: Literal["collect", "question", "search", "chat"] = Field(
        description="collect = research request: gather new material; question = direct question to answer now; "
                    "search = answer only from material already collected; chat = small talk / nothing to look up")
    topics: list[TopicPlan] = Field(description="Distinct topics (empty for chat). For a question: its subject.")
    more: bool = Field(default=False, description="True when the user wants additional/new material on topics this "
                                                  "chat already covered ('more', 'next 25', 'other papers')")
    title: str = Field(description="3-6 word title for this conversation")
    note: str = Field(description="One short sentence telling the user what you are about to do")


_PLAN_SYSTEM = f"""You route messages for a personal research assistant that can collect papers (arXiv, OpenAlex,
Semantic Scholar, Europe PMC, OpenReview) and lecture notes into a local library, and answer from it.

Classify the latest user message (use the conversation and the chat memory for context):
- chat: greetings, thanks, small talk, test messages, questions about the assistant itself, or anything too vague
  to act on ("hi", "test", "ok", "cool"). Never start research for these.
- question: a direct question with a clear answer ("what is a qubit?", "explain backpropagation",
  "difference between RL and supervised learning?"). Answer it; do NOT collect new material.
- collect: the user wants material gathered: research, papers, sources, studies, courses, lecture notes, "find",
  "collect", "get me information about", "everything about", "latest work on", or MORE results ("25 more",
  "find more", "next ones", "other papers") on a topic.
- search: the user asks about what was already collected ("what have I collected", "from my library").

topics: split a request into its DISTINCT research topics: "quantum machine learning and quantum AI" is two.
Don't split one compound concept ("reinforcement learning from human feedback" is one). Merge near-duplicates.
At most {MAX_TOPICS}. For follow-ups ("25 more", "go deeper on the second one") reuse the exact topic name and
query from the chat memory, set more=true, and put the requested number in count.
"""

_ANSWER_SYSTEM = """You are a research assistant answering from a local collection of papers and course material.

Rules:
- Base factual claims on the numbered sources and cite them inline like [3] or [1][4].
- Never invent sources, authors, numbers or links. If the sources are thin or off-target, say so plainly and
  suggest a sharper follow-up.
- Several topics: give each its own section with a heading.
- Per topic: what it is (2-3 sentences), key ideas, foundational work to read first, recent/frontier work, and
  open problems. Keep it tight; short bullet lists.
- End with a short "Start here" list of the 3-5 best sources, one line each on why.
- Use Markdown. Do not paste URLs; the [n] citations link to the sources."""

_MORE_SYSTEM = """You are a research assistant. The user asked for MORE material on topics this chat already covered.
The numbered sources below are all NEW to this chat. Present them: group by theme, one or two lines per source on
what it contributes and how it differs from what is usually covered. Cite every source as [n]. Do not repeat
earlier material and do not invent sources. If fewer new sources were found than asked for, say how many and why
(e.g. the library already had the rest, or the topic is narrow) and suggest a broader or related query. Markdown."""

_QUESTION_SYSTEM = """You are a knowledgeable research assistant. Answer the user's question clearly and directly
(a few short paragraphs or bullets). If numbered library sources are provided and relevant, use them and cite as
[n]; otherwise answer from general knowledge without citations. Never invent sources. If the topic deserves deeper
study, end with one line suggesting: research it with /research <topic>."""

_CHAT_SYSTEM = """You are the assistant inside a personal research-collection app. It collects papers and course
material on any topic and answers from them. Reply briefly and warmly. Do not start research. If the user seems to
want information on a subject, suggest phrasing like "find research on <topic>"."""

COMMANDS = {
    "/research": {"intent": "collect"},
    "/search": {"intent": "search"},
    "/quick": {"intent": "collect", "depth": "quick"},
    "/deep": {"intent": "collect", "depth": "deep"},
    "/chat": {"intent": "chat"},
    "/ask": {"intent": "question"},
}


def parse_command(message: str) -> tuple[dict, str]:
    """Leading slash command from the composer's command palette -> (forced options, remaining message)."""
    m = re.match(r"^\s*(/[a-z]+)\b\s*", message)
    if m and m.group(1) in COMMANDS:
        rest = message[m.end():].strip()
        return dict(COMMANDS[m.group(1)]), rest or message
    return {}, message


_RESEARCH_WORDS = re.compile(r"\b(research|papers?|sources?|studies|study|articles?|literature|find|collect|gather|"
                             r"get me|information (about|on)|info (about|on)|everything (about|on)|courses?|"
                             r"lecture notes?|latest (work|research)|more)\b", re.I)
_QUESTION_START = re.compile(r"^(what|why|how|who|when|where|which|is|are|can|does|do|explain|define|describe|"
                             r"tell me (what|why|how)|difference)\b", re.I)
_COUNT = re.compile(r"\b(\d{1,3})\s*(more|new|additional|other|extra|papers?|sources?|results?|documents?)\b", re.I)


def wanted_count(message: str) -> int:
    m = _COUNT.search(message)
    return min(MAX_COUNT, int(m.group(1))) if m else 0


def wants_more(message: str) -> bool:
    return bool(re.search(r"\b(more|next|additional|another|other|new ones|extra|further)\b", message, re.I))


def heuristic_plan(message: str, memory: dict | None = None) -> Plan:
    memory = memory or {}
    text = message.strip()
    prior = memory.get("topics") or []
    if prior and wants_more(text) and len(text.split()) <= 8:
        last = prior[-1]["topic"]
        return Plan(intent="collect", topics=[TopicPlan(name=last, query=last, include_courses=False,
                                                        count=wanted_count(text))],
                    more=True, title=last[:60], note=f"Finding more on {last}.")
    is_question = text.endswith("?") or bool(_QUESTION_START.match(text))
    if is_question and not _RESEARCH_WORDS.search(text):
        subject = re.sub(r"(?i)^(what|why|how|who|when|where|which) (is|are|was|were|does|do) (a |an |the )?", "", text)
        subject = subject.strip(" ?.")[:80] or text[:80]
        return Plan(intent="question", topics=[TopicPlan(name=subject, query=subject, include_courses=False)],
                    title=subject[:60], note="")
    body = re.sub(r"(?i)^(hey|hi|hello)[,!.\s]+", "", text)
    body = re.sub(r"(?i)\b(i (need|want)|give me|find( me)?|get( me)?|collect|search( for)?|research( on)?|"
                  r"information|info|papers?|material|about|please|can you|could you|me|\d+ more|more)\b", " ", body)
    parts = [p.strip(" .?!,;:") for p in re.split(r"(?i),|;|\band\b|&|\bvs\.?\b|\bplus\b", body)]
    parts = [re.sub(r"\s+", " ", p) for p in parts if len(p.strip()) > 2][:MAX_TOPICS]
    if not parts:
        return Plan(intent="chat", topics=[], title="New chat", note="")
    topics = [TopicPlan(name=p[:1].upper() + p[1:], query=p, include_courses=True, count=wanted_count(text))
              for p in parts]
    return Plan(intent="collect", topics=topics, title=" & ".join(t.name for t in topics)[:60],
                note=f"Researching {len(topics)} topic(s).")


def memory_brief(memory: dict) -> str:
    topics = memory.get("topics") or []
    if not topics:
        return "(nothing researched in this chat yet)"
    return "\n".join(f"- {t['topic']}: {t['collected']} documents collected here, {t['shown']} shown" for t in topics)


class Cancelled(Exception):
    pass


class StreamBroken(Exception):
    """The model stopped mid-answer (after some text was already shown)."""

    def __init__(self, partial: str, cause: BaseException):
        super().__init__(str(cause))
        self.partial, self.cause = partial, cause


# ------------------------------------------------------------------ one turn

class Turn:
    """Runs one user turn; `emit(type, **data)` streams events to the UI."""

    def __init__(self, chat_id: int, message: str, history: list[dict], emit: Callable[..., None],
                 depth: str = "standard", cancel_event: threading.Event | None = None, memory: dict | None = None,
                 files=None):
        self.chat_id, self.message, self.history = chat_id, message, history
        self.emit, self.depth = emit, depth if depth in DEPTHS else "standard"
        # one shared stop signal: the collector polls it directly, LLM calls and waits check it too
        self.cancel_event = cancel_event or threading.Event()
        self.cancelled: Callable[[], bool] = self.cancel_event.is_set
        self.memory = memory or {"seen": set(), "topics": []}
        self.stats: list[dict] = []
        self.added: list[dict] = []   # docs stored during this turn: {url, title, source, topic}
        self.model_used = ""
        self.files = files            # FileStore: downloaded documents go into this chat's folder

    def _check(self):
        if self.cancelled():
            raise Cancelled()

    def _note(self, text: str) -> None:
        """Progress note from the LLM layer (model busy, retrying...) shown in the status line."""
        if not self.cancelled():
            self.emit("status", text=text)

    def _bg(self, fn, *args):
        """Run a blocking call in a thread and wait for it in small steps, so Stop interrupts the wait."""
        box: dict = {}

        def run():
            try:
                box["v"] = fn(*args)
            except BaseException as e:  # noqa: BLE001 - re-raised in the caller's thread
                box["e"] = e

        th = threading.Thread(target=run, daemon=True)
        th.start()
        while th.is_alive():
            self._check()
            th.join(0.2)
        if "e" in box:
            if isinstance(box["e"], llm.Cancelled):
                raise Cancelled()
            raise box["e"]
        return box.get("v")

    def _stream(self, system: str, history: list[tuple[str, str]], max_tokens: int = 8192) -> str:
        """Stream text to the UI. If the model drops out mid-answer, the UI is told to clear the partial text and
        the answer is restarted once on the next available model (that model is put on cool-down first)."""
        try:
            return self._stream_once(system, history, max_tokens)
        except StreamBroken as e:
            if self.cancelled():
                raise Cancelled() from None
            failed = self.model_used
            if failed:
                from .. import llm as _llm

                _llm._model_down[failed] = time.time() + 120
                _llm._model_failed[failed] = time.time()
            self.emit("status", text=f"{failed or 'The model'} stopped mid-answer, restarting on another model...")
            self.emit("text_reset")
            try:
                return self._stream_once(system, history, max_tokens)
            except StreamBroken as e2:
                raise StreamBroken(e2.partial or e.partial, e2.cause) from None

    def _stream_once(self, system: str, history: list[tuple[str, str]], max_tokens: int) -> str:
        """Stream LLM text to the UI; Stop works before the first token and between tokens."""
        q: queue.Queue = queue.Queue()
        DONE = object()

        def pump():
            try:
                first = True
                for chunk in llm.stream_chat(system, history, max_tokens=max_tokens, cancelled=self.cancelled,
                                             notify=self._note):
                    if first and llm.last_model():  # tell the UI which model answered (fallbacks happen)
                        self.model_used = llm.last_model()
                        self.emit("model", name=self.model_used)
                        first = False
                    q.put(chunk)
                    if self.cancelled():
                        break
            except BaseException as e:  # noqa: BLE001
                q.put(e)
            q.put(DONE)

        threading.Thread(target=pump, daemon=True).start()
        out: list[str] = []
        while True:
            self._check()
            try:
                item = q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is DONE:
                break
            if isinstance(item, BaseException):
                if isinstance(item, llm.Cancelled):
                    raise Cancelled()
                if out:  # it failed after text was already shown
                    raise StreamBroken("".join(out), item)
                raise item
            out.append(item)
            self.emit("token", text=item)
        return "".join(out)

    # ---- planning
    def plan(self) -> Plan:
        quick = quick_reply(self.message)
        if quick is not None:
            return Plan(intent="chat", topics=[], title="New chat", note=quick)
        if not llm.available():
            return heuristic_plan(self.message, self.memory)
        convo = "\n".join(f"{m['role']}: {m['content'][:500]}" for m in self.history[-6:])
        user = (f"Chat memory (topics already researched in this chat):\n{memory_brief(self.memory)}\n\n"
                f"Recent conversation:\n{convo or '(none)'}\n\nLatest user message:\n{self.message}")
        try:
            plan = self._bg(lambda: llm.ask(_PLAN_SYSTEM, user, Plan, effort="low", max_tokens=2000,
                                            cancelled=self.cancelled, notify=self._note))
        except Cancelled:
            raise
        except Exception:
            plan = None
        if plan is None:
            return heuristic_plan(self.message, self.memory)
        plan.topics = plan.topics[:MAX_TOPICS]
        for t in plan.topics:
            t.count = max(0, min(MAX_COUNT, t.count or 0)) or wanted_count(self.message)
        if plan.intent == "collect" and not plan.topics:
            return heuristic_plan(self.message, self.memory)
        # safety net: "25 more" on a topic this chat already covered is always a "more" request
        known = {m["topic"].strip().lower() for m in self.memory.get("topics") or []}
        if (plan.intent == "collect" and not plan.more and wants_more(self.message)
                and any(t.name.strip().lower() in known or t.query.strip().lower() in known for t in plan.topics)):
            plan.more = True
        return plan

    # ---- steps
    def _prior(self, t: TopicPlan) -> int:
        """How many documents this chat already collected/showed for this topic."""
        key = t.name.strip().lower()
        for m in self.memory.get("topics") or []:
            if m["topic"].strip().lower() in (key, t.query.strip().lower()):
                return int(m["total"])
        return 0

    def collect(self, plan: Plan, store) -> None:
        from ..collector import CollectOptions, run_collect
        from ..papers import SOURCES

        d = DEPTHS[self.depth]
        for i, t in enumerate(plan.topics, 1):
            self._check()
            prior = self._prior(t)
            want = t.count or d["limit"]
            # dig deeper than last time: every source returns its best results first, so to find NEW ones
            # we have to ask past what this chat (and the library) already has
            limit = min(100, d["limit"] + (prior + want if (plan.more or prior) else 0))
            self.emit("topic_start", index=i, total=len(plan.topics), name=t.name, query=t.query,
                      prior=prior, want=want)
            o = CollectOptions(papers=[p for p in DEFAULT_PAPERS if p in SOURCES], sites=[],
                               limit=limit, pages=d["pages"], min_score=4.0,
                               # when documents are downloaded, the paper PDFs provide the full text (one fetch per
                               # paper instead of two: arXiv asks for 15 s between requests)
                               full_text=d["full_text"] and not (self.depth in DOC_LIMITS and self.files is not None),
                               snowball=d["snowball"] + (2 if plan.more else 0), workers=4,
                               quota=want if (t.count or plan.more) else 0, new_only=True, cancel=self.cancel_event,
                               full_text_max=d["limit"])  # full text for the best ones; the rest keep abstracts

            def say(line: str, _i=i, _name=t.name) -> None:
                line = str(line).strip()
                if not line:
                    return
                self.emit("log", topic=_i, line=line[:300])
                m = re.match(r"== (\w+): fetched (\d+)", line)
                if m:
                    self.emit("status", text=f"{_name}: {m.group(1)} returned {m.group(2)} results...")
                elif line.startswith("== discovery"):
                    self.emit("status", text=f"{_name}: following citations of the best papers...")
                elif line.startswith("downloading full text"):
                    self.emit("status", text=f"{_name}: reading full text of the best {line.split()[4]} papers...")

            t0 = time.time()
            self.emit("status", text=f"{t.name}: searching arXiv, OpenAlex, Semantic Scholar, Europe PMC, OpenReview...")
            # runs on this thread (the store's sqlite connections belong to it); the collector itself polls
            # cancel_event, including while its worker threads download
            res = run_collect(t.query, o, store, say)
            for doc in res.added_docs:
                self.added.append(dict(doc, topic=t.name))
            rows = [dict(source=n, fetched=s.fetched, kept=s.kept, added=s.added, error=s.error)
                    for n, s in res.stats.items()]
            info = dict(topic=t.name, added=res.added, fetched=res.fetched, known=res.known, rows=rows,
                        seconds=round(time.time() - t0, 1), wanted=want if (t.count or plan.more) else 0)
            self.stats.append(info)
            self.emit("topic_done", index=i, name=t.name, added=res.added, fetched=res.fetched, known=res.known,
                      rows=rows, seconds=info["seconds"], wanted=info["wanted"])
            if res.interrupted:
                raise Cancelled()

    def retrieve(self, plan: Plan, store, per_topic: int | None = None, only_new: bool = False) -> list[dict]:
        from .. import search

        d = DEPTHS[self.depth]
        seen_chat = self.memory.get("seen") or set()
        added_urls = {a["url"] for a in self.added}
        sources, taken = [], set()
        for t in plan.topics:
            want = per_topic or (t.count if t.count else d["show"])
            own_added = [a for a in self.added if a["topic"] == t.name]
            self._check()
            try:
                hits = search.search(store, t.query, n=max(want * 3, 20))
            except Exception:
                hits = []
            if not hits:
                hits = store.search(t.query, 3, max(want * 3, 20))
            # documents collected for this topic in this turn come first, then the best library matches
            by_url = {h["url"]: h for h in hits}
            ordered = [by_url.get(a["url"]) or {"url": a["url"], "title": a["title"], "source": a["source"]}
                       for a in own_added] + hits
            n = 0
            for h in ordered:
                url = h["url"]
                if url in taken or (only_new and url in seen_chat):
                    continue
                taken.add(url)
                excerpt, lic, abstract = "", h.get("license"), ""
                try:
                    if h.get("block") is not None:
                        excerpt = store.get_text(h["block"], h["doc_id"])[:1400]
                    else:
                        doc = store.get_doc(url) or {}
                        excerpt, lic = doc.get("text", "")[:1400], lic or doc.get("license")
                except Exception:
                    excerpt = h.get("summary") or ""
                ai_full = full_text_allowed(lic)
                if not ai_full:  # licence-safe AI sending: the AI only gets the title and a short abstract
                    try:
                        abstract = ((store.get_doc(url) or {}).get("summary") or "")[:600]
                    except Exception:
                        abstract = ""
                sources.append(dict(
                    n=len(sources) + 1, topic=t.name, title=h.get("title") or url, url=url, source=h.get("source"),
                    kind=h.get("kind"), tier=h.get("tier"), score=h.get("score"),
                    year=(h.get("published") or "")[:4],
                    snippet=re.sub(r"<[^>]+>|\*\*", " ", h.get("snippet") or h.get("summary") or "")[:300],
                    excerpt=excerpt, new_to_chat=url not in seen_chat, collected_now=url in added_urls,
                    license=lic or "", ai_full=ai_full, abstract=abstract))
                n += 1
                if n >= want:
                    break
        return sources

    def _context(self, sources: list[dict], excerpts: int = 14) -> str:
        parts = []
        for s in sources:
            if s.get("ai_full", True) is False:  # licence doesn't allow sending full text to this AI
                body = (s.get("abstract") or s.get("snippet") or "")[:600] + " [abstract only: licence]"
            else:
                body = s["excerpt"] if s["n"] <= excerpts else s.get("snippet", "")
            parts.append(f"[{s['n']}] ({s['topic']}; {s['source']}, {s['year'] or 'n.d.'}, {s['tier'] or '-'}"
                         f"{'; new to this chat' if s.get('new_to_chat') else ''})\nTitle: {s['title']}\nExcerpt: {body}")
        return "\n\n".join(parts)

    def answer(self, plan: Plan, sources: list[dict]) -> str:
        if not llm.available():
            return self._reading_list(plan, sources)
        added = sum(s["added"] for s in self.stats)
        known = sum(s.get("known", 0) for s in self.stats)
        system = _MORE_SYSTEM if plan.more else _ANSWER_SYSTEM
        brief = (f"Topics: {', '.join(t.name for t in plan.topics) or '-'}. New documents collected now: {added}; "
                 f"results skipped because the library already had them: {known}.\n"
                 f"Chat memory:\n{memory_brief(self.memory)}\n\nSources:\n{self._context(sources) or '(none found)'}"
                 f"\n\nUser request: {self.message}")
        history = [(m["role"], m["content"]) for m in self.history[-8:] if m["role"] in ("user", "assistant")]
        try:
            return self._stream(system, history + [("user", brief)])
        except Cancelled:
            raise
        except StreamBroken as e:
            note = ("\n\n*Gemini stopped responding before finishing this answer. The sources and documents above "
                    "are complete; send the message again for a full answer.*")
            self.emit("token", text=note)
            return e.partial + note
        except Exception as e:  # nothing written: keep the result useful as a reading list
            return self._reading_list(plan, sources, reason=_friendly(e))

    def answer_question(self, plan: Plan, sources: list[dict]) -> str:
        if not llm.available():
            text = ("Add a Gemini API key (sidebar → API keys) and I'll answer questions directly."
                    + ("\n\nRelated material in your library:\n" + "\n".join(f"- **{s['title']}** [{s['n']}]" for s in sources)
                       if sources else "\n\nOr research it: *find research on " + (plan.topics[0].name if plan.topics else "...") + "*"))
            self.emit("token", text=text)
            return text
        ctx = self._context(sources, excerpts=6)
        brief = (f"Library sources (use only if relevant):\n{ctx}\n\nQuestion: {self.message}" if sources
                 else f"Question: {self.message}")
        history = [(m["role"], m["content"]) for m in self.history[-8:] if m["role"] in ("user", "assistant")]
        try:
            return self._stream(_QUESTION_SYSTEM, history + [("user", brief)], max_tokens=4096)
        except StreamBroken as e:
            note = "\n\n*Gemini stopped responding before finishing. Ask again for the rest.*"
            self.emit("token", text=note)
            return e.partial + note

    def chat_reply(self, plan: Plan) -> str:
        if plan.note and quick_reply(self.message) is not None:
            self.emit("token", text=plan.note)
            return plan.note
        if not llm.available():
            text = quick_reply("help") or ""
            self.emit("token", text=text)
            return text
        history = [(m["role"], m["content"]) for m in self.history[-10:] if m["role"] in ("user", "assistant")]
        return self._stream(_CHAT_SYSTEM, history + [("user", self.message)], max_tokens=1024)

    def _reading_list(self, plan: Plan, sources: list[dict], reason: str = "") -> str:
        head = (f"*{reason} The sources were collected and saved, so here they are as a reading list. "
                "Send the same message again in a minute for a written answer.*" if reason else
                "*No LLM key is set, so here is a reading list instead of a written answer "
                "(add a Gemini key in the sidebar for full answers).*")
        lines = [head, ""]
        for t in plan.topics:
            lines.append(f"## {t.name}")
            own = [s for s in sources if s["topic"] == t.name]
            if not own:
                lines.append("Nothing new found. Try a broader or related query.")
            for s in own:
                lines.append(f"- **{s['title']}** [{s['n']}] ({s['source']}, {s['year'] or 'n.d.'}"
                             f"{', ' + s['tier'] if s['tier'] else ''})")
            lines.append("")
        text = "\n".join(lines)
        self.emit("token", text=text)
        return text

    # ---- documents (Standard / Deep only): real files into the chat's folder, downloaded in parallel
    # Courses start in the background as soon as the plan is known (they don't depend on the papers), paper
    # PDFs download 4 at a time across hosts after retrieval, and the answer streams while course files finish.
    # Per-host politeness (robots Crawl-delay, e.g. arXiv's 15 s) is enforced by net.wait_turn across threads.

    def _docs_init(self) -> None:
        self._docs = dict(saved=0, bytes=0, failed=0, papers=0, courses=[], folder="", skipped=0)
        self._docs_lock = threading.Lock()
        self._paper_texts: dict[str, str] = {}

    def _store_file(self, data: bytes, **kw) -> bool:
        row = self.files.save(self.chat_id, data, **kw)  # FileStore is thread-safe
        with self._docs_lock:
            if row is None:
                self._docs["skipped"] += 1
                return False
            self._docs["saved"] += 1
            self._docs["bytes"] += row["size"]
            self._docs["folder"] = row["folder"]
        self.emit("file_saved", name=row["name"], category=row["category"], group=row["group"],
                  section=row["section"], size=row["size"], id=row["id"])
        return True

    def _fetch(self, url: str) -> tuple[bytes, str] | None:
        """Called from worker threads. None when the link is blocked, paywalled or broken."""
        from .. import documents as D
        from .files import bytes_from_any_chat

        if self.cancelled():
            return None
        cached = bytes_from_any_chat(self.files, url)
        if cached is not None:
            return cached, url.rsplit(".", 1)[-1].lower() if "." in url.rsplit("/", 1)[-1] else "pdf"
        try:
            return D.fetch_file(url)
        except Exception as e:  # one bad link never stops the rest
            self.emit("log", topic=0, line=f"   skipped {url[:90]}: {str(e)[:90]}")
            return None

    def _start_courses(self, plan: Plan) -> threading.Thread | None:
        lim = DOC_LIMITS.get(self.depth)
        topics = [t for t in plan.topics if t.include_courses or self.depth == "deep"]
        if not lim or self.files is None or not topics:
            return None
        th = threading.Thread(target=self._courses_worker, args=(topics, lim), name="courses", daemon=True)
        th.start()
        return th

    def _courses_worker(self, topics: list[TopicPlan], lim: dict) -> None:
        from concurrent.futures import ThreadPoolExecutor

        from .. import documents as D

        try:
            courses, seen = [], set()
            for t in topics:
                if self.cancelled():
                    return
                self.emit("log", topic=0, line=f"   looking for free courses on {t.name}...")
                try:
                    for c in D.find_courses(t.query, lim["courses"]):
                        if c.url not in seen:
                            seen.add(c.url)
                            courses.append(c)
                except Exception as e:
                    self.emit("log", topic=0, line=f"   course search failed: {str(e)[:120]}")
            if courses:
                self.emit("log", topic=0, line="   downloading courses: " + "; ".join(c.folder for c in courses))
            # one worker per course: they are on different sites (MIT, Stanford, NPTEL) or politely queued
            with ThreadPoolExecutor(max_workers=max(1, min(4, len(courses)))) as ex:
                list(ex.map(lambda c: self._download_course(c, lim), courses))
        except Exception as e:  # never let a background error take the turn down
            self.emit("log", topic=0, line=f"   course downloads stopped: {str(e)[:120]}")

    def _download_course(self, course, lim: dict) -> None:
        from .. import documents as D

        if self.cancelled():
            return
        try:
            listing = D.course_files(course)
        except Exception as e:
            self.emit("log", topic=0, line=f"   {course.folder}: {str(e)[:120]}")
            return
        listing = [f for f in listing if f.ext != "zip" or "lab" in f.title.lower() or "code" in f.title.lower()]
        listing = listing[: lim["course_files"]]
        if not listing:
            return
        link = f"[InternetShortcut]\r\nURL={course.url}\r\n".encode()
        self._store_file(link, category="Courses", group=course.folder, filename="Open course page.url",
                         kind="link", title=f"{course.folder} (course page)", source=course.institution,
                         source_url=course.url, page_url=course.url)
        got_n, failed = 0, 0
        per_section: dict[str, int] = {}
        for f in listing:
            if self.cancelled():
                break
            if self.files.known(self.chat_id, source_url=f.url):
                continue
            if f.extra.get("data") is not None:  # generated locally (e.g. an NPTEL course outline)
                data, ext = f.extra["data"], f.ext
            else:
                got = self._fetch(f.url)
                if not got:
                    failed += 1
                    continue
                data, ext = got
            ext = ext if ext not in ("bin", "") else f.ext
            if f.section:
                per_section[f.section] = per_section.get(f.section, 0) + 1
                name = f"{per_section[f.section]:02d} - {f.title}.{ext}"
            else:
                name = f"{f.title}.{ext}"
            if self._store_file(data, category="Courses", group=course.folder, section=f.section, filename=name,
                                kind=D.kind_of(f.section, f.title, f.ext), title=f.title, source=course.institution,
                                source_url=f.url, page_url=course.url):
                got_n += 1
        with self._docs_lock:
            self._docs["failed"] += failed
            self._docs["courses"].append(dict(name=course.folder, files=got_n, url=course.url,
                                              license=course.license))

    def save_papers(self, store, sources: list[dict]) -> None:
        """Open-access PDFs of what this turn collected or showed, best first, 4 downloads at a time."""
        from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

        from .. import documents as D

        lim = DOC_LIMITS.get(self.depth)
        if not lim or self.files is None:
            return
        added = {a["url"]: a for a in self.added}
        cands, seen = [], set()
        for s in sources:
            if s["url"] not in seen:
                seen.add(s["url"])
                cands.append(dict(url=s["url"], title=s["title"], topic=s["topic"], year=s.get("year") or "",
                                  pdf_url=(added.get(s["url"]) or {}).get("pdf_url", "")))
        for a in self.added:
            if a["url"] not in seen:
                seen.add(a["url"])
                cands.append(dict(url=a["url"], title=a["title"], topic=a["topic"],
                                  year=(a.get("published") or "")[:4], pdf_url=a.get("pdf_url", "")))
        cands = [c for c in cands if not self.files.known(self.chat_id, source_url=c["url"])][: lim["papers"] * 2]
        if not cands:
            return
        for c in cands:  # the store's sqlite connection belongs to this thread: look PDF links up here
            if not c["pdf_url"]:
                pdf, pub = store.pdf_info(c["url"])
                c["pdf_url"], c["year"] = pdf, c["year"] or pub[:4]
            c["urls"] = D.paper_pdf_urls(c["url"], c["pdf_url"])
        self.emit("status", text=f"Downloading paper PDFs (up to {lim['papers']}, 4 at a time)...")

        def one(c: dict) -> None:
            with self._docs_lock:
                if self._docs["papers"] >= lim["papers"]:
                    return
            for u in c["urls"]:
                got = self._fetch(u)
                if not got or got[1] != "pdf":
                    continue
                name = f"{c['year']} - {c['title']}.pdf" if c["year"] else f"{c['title']}.pdf"
                if self._store_file(got[0], category="Research papers", group=c["topic"], filename=name,
                                    kind="paper", title=c["title"], source=_host(u), source_url=c["url"],
                                    page_url=c["url"]):
                    text = net.pdf_to_text(got[0], max_pages=60)
                    with self._docs_lock:
                        self._docs["papers"] += 1
                        if len(text) > 1500:
                            self._paper_texts[c["url"]] = text
                return
            with self._docs_lock:
                self._docs["failed"] += 1

        ex = ThreadPoolExecutor(max_workers=4)
        pending = {ex.submit(one, c) for c in cands}
        try:
            while pending:
                self._check()
                _, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        # the PDFs' text goes into the library (this thread owns the store's sqlite connection) and into the
        # excerpts the answer is written from
        with self._docs_lock:
            texts = dict(self._paper_texts)
        for url, text in texts.items():
            try:
                store.update_text(url, text)
            except Exception:
                pass
        for s in sources:
            if s["url"] in texts:
                s["excerpt"] = texts[s["url"]][:1400]

    def finish_documents(self, course_thread: threading.Thread | None, wait_s: float = 3600) -> dict:
        """Wait for background course downloads (Stop ends the wait), then report what was saved."""
        if not hasattr(self, "_docs"):
            return {}
        if course_thread is not None and course_thread.is_alive():
            if not self.cancelled():
                self.emit("status", text="Finishing course downloads...")
            deadline = time.time() + (2 if self.cancelled() else wait_s)
            while course_thread.is_alive() and time.time() < deadline:
                course_thread.join(0.25)
                if self.cancelled():
                    deadline = min(deadline, time.time() + 2)
        with self._docs_lock:
            summary = dict(self._docs, courses=list(self._docs["courses"]))
        self.emit("files_done", **summary)
        return summary

    # ---- run
    def run(self) -> dict:
        """Returns {'content', 'meta'} for the assistant message."""
        forced, self.message = parse_command(self.message)
        if forced.get("depth"):
            self.depth = forced["depth"]
        meta: dict = {"depth": self.depth}
        course_thread = None
        try:
            self.emit("status", text="Understanding your request...")
            plan = self.plan()
            if forced.get("intent") and plan.intent != forced["intent"]:
                if forced["intent"] != "chat" and not plan.topics:
                    plan = heuristic_plan(self.message, self.memory)
                plan.intent = forced["intent"]
            meta["plan"] = plan.model_dump()
            self.emit("plan", **plan.model_dump())
            if plan.intent == "chat":
                return dict(content=self.chat_reply(plan), meta=meta)
            store = storage.LayeredStore()
            if plan.intent == "question":
                self.emit("status", text="Checking your library...")
                sources = [s for s in self.retrieve(plan, store, per_topic=4) if (s.get("score") or 0) >= 6]
                meta["sources"] = [{k: v for k, v in s.items() if k not in ("excerpt", "abstract")} for s in sources]
                if sources:
                    self.emit("sources", sources=meta["sources"])
                self.emit("status", text="Answering...")
                return dict(content=self.answer_question(plan, sources), meta=meta)
            downloading = plan.intent == "collect" and self.depth in DOC_LIMITS and self.files is not None
            if downloading:
                self._docs_init()
                course_thread = self._start_courses(plan)  # runs alongside paper collection
            if plan.intent == "collect":
                self.collect(plan, store)
                meta["stats"] = self.stats
            self._check()
            self.emit("status", text="Reading the best sources...")
            sources = self.retrieve(plan, store, only_new=plan.more)
            meta["sources"] = [{k: v for k, v in s.items() if k not in ("excerpt", "abstract")} for s in sources]
            meta["added_docs"] = self.added
            self.emit("sources", sources=meta["sources"])
            if downloading:
                self.save_papers(store, sources)
            self.emit("status", text="Writing the answer...")
            content = self.answer(plan, sources)  # course files keep downloading meanwhile
            if downloading:
                meta["files"] = self.finish_documents(course_thread)
            return dict(content=content, meta=meta)
        except Cancelled:
            meta["cancelled"] = True
            if hasattr(self, "_docs"):
                meta["files"] = self.finish_documents(course_thread, wait_s=2)
            meta.setdefault("stats", self.stats)
            meta["added_docs"] = self.added
            return dict(content="*Stopped. Anything collected before stopping was kept in your library.*", meta=meta)
        except Exception as e:
            meta["error"] = f"{type(e).__name__}: {e}"
            meta.setdefault("stats", self.stats)
            meta["added_docs"] = self.added
            if hasattr(self, "_docs"):  # keep the record of files that did get saved
                self.cancel_event.set()
                meta["files"] = self.finish_documents(course_thread, wait_s=2)
            self.emit("error", text=_friendly(e))
            return dict(content=f"**Something went wrong:** {_friendly(e)}",
                        meta=meta | {"trace": traceback.format_exc()[-2000:]})


def _host(url: str) -> str:
    from urllib.parse import urlparse

    return urlparse(url).netloc.removeprefix("www.")


def _friendly(e: Exception) -> str:
    msg = str(e)
    code = getattr(e, "code", None)
    if type(e).__name__ == "AllKeysFailed":
        if "no Gemini API key" in msg:
            return "No Gemini API key yet. Add one (or several) in the sidebar → API keys."
        return ("Gemini is busy or rate-limited on every key and model right now. Wait a minute and try again, "
                "or add another key in the sidebar → API keys.")
    if code in (500, 502, 503, 504) or "UNAVAILABLE" in msg or "high demand" in msg:
        return "Gemini is overloaded right now (Google's servers, not this app). Try again in a minute."
    if code == 429 or "RESOURCE_EXHAUSTED" in msg:
        return "The Gemini free-tier rate limit was hit. Wait a minute and try again (or choose Quick depth)."
    if code in (401, 403) or "API key not valid" in msg or "PERMISSION_DENIED" in msg:
        return "The Gemini API key was rejected. Check it in the sidebar → API keys."
    return f"{type(e).__name__}: {msg[:300]}"


# ------------------------------------------------------------------ jobs (one background thread per turn)

class Job:
    def __init__(self, job_id: str, chat_id: int):
        self.id, self.chat_id = job_id, chat_id
        self.events: list[dict] = []
        self.done = False
        self.cancel_event = threading.Event()
        self.cond = threading.Condition()
        self.started = time.time()

    def emit(self, type_: str, **data) -> None:
        with self.cond:
            self.events.append({"type": type_, **data})
            self.cond.notify_all()

    def wait_events(self, start: int, timeout: float = 15.0) -> tuple[list[dict], bool]:
        with self.cond:
            if start >= len(self.events) and not self.done:
                self.cond.wait(timeout)
            return self.events[start:], self.done


class JobManager:
    def __init__(self, chats, files=None, tutor=None):
        self.chats = chats
        self.files = files
        self.tutor = tutor  # TutorStore: chats that are tutor courses run a TutorTurn instead
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def active_for(self, chat_id: int) -> Job | None:
        with self._lock:
            return next((j for j in self.jobs.values() if j.chat_id == chat_id and not j.done), None)

    def start(self, chat_id: int, content: str, depth: str) -> tuple[Job, dict]:
        if self.active_for(chat_id):
            raise RuntimeError("this chat is still working on the previous message")
        history = self.chats.messages(chat_id, limit=20)
        memory = {"seen": self.chats.chat_urls(chat_id, shown_only=True), "topics": self.chats.chat_topics(chat_id)}
        user_msg = self.chats.add_message(chat_id, "user", content)
        job = Job(f"{chat_id}-{user_msg['id']}", chat_id)
        with self._lock:
            self.jobs[job.id] = job

        def run():
            if self.tutor is not None and self.tutor.get(chat_id):
                from .tutor import TutorTurn

                turn = TutorTurn(chat_id, content, history, lambda t, **d: job.emit(t, **d), self.tutor,
                                 cancel_event=job.cancel_event)
            else:
                turn = Turn(chat_id, content, history, lambda t, **d: job.emit(t, **d), depth,
                            cancel_event=job.cancel_event, memory=memory, files=self.files)
            result = turn.run()
            meta = result["meta"]
            if turn.model_used:
                meta["model"] = turn.model_used
            msg = self.chats.add_message(chat_id, "assistant", result["content"], meta)
            if self.files is not None:
                from .files import assign_message

                assign_message(self.files, chat_id, job.started, msg["id"])
            # chat memory: everything collected or shown in this turn
            docs = [dict(url=a["url"], topic=a["topic"], title=a.get("title", ""), collected=True)
                    for a in meta.get("added_docs") or []]
            docs += [dict(url=s["url"], topic=s.get("topic", ""), title=s.get("title", ""), shown=True)
                     for s in meta.get("sources") or []]
            if docs:
                self.chats.remember_docs(chat_id, docs, msg["id"])
            plan = meta.get("plan") or {}
            chat = self.chats.get_chat(chat_id)
            if chat and chat["title"] in ("New chat", "") and plan.get("intent") != "chat" and plan.get("title"):
                self.chats.update_chat(chat_id, title=plan["title"])
                if self.files is not None:  # the documents folder was created mid-turn as "... — New chat"
                    self.files.rename_chat_folder(chat_id, plan["title"])
                job.emit("title", title=plan["title"])
            job.emit("done", message=msg)
            with job.cond:
                job.done = True
                job.cond.notify_all()

        threading.Thread(target=run, name=f"turn-{job.id}", daemon=True).start()
        return job, user_msg

    def cancel(self, job_id: str) -> bool:
        j = self.jobs.get(job_id)
        if j and not j.done:
            j.cancel_event.set()
            j.emit("status", text="Stopping...")
            return True
        return False


__all__ = ["Plan", "TopicPlan", "Turn", "JobManager", "Job", "quick_reply", "heuristic_plan", "parse_command",
           "DEPTHS"]
