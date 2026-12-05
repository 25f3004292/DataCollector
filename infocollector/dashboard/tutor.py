"""Tutor mode: turns the documents in your library into a short, interactive course.

Setup (asked once per course): the learner's goal, level / background, what they already know, preferred style.

Planning (first turn of a tutor chat):
  1. topics     - the LLM breaks the goal into the topics this learner needs, skipping what their level implies
                  they already know ("2nd-year data science student" -> basic Python and maths are assumed)
  2. coverage   - each topic is searched in the library; overlapping documents (same URL, same or near-same
                  title) are merged so one paper / lecture is used once
  3. collect    - optional: topics the library barely covers get new papers collected first
  4. syllabus   - the LLM groups the documents into ordered modules with learning objectives

Lessons (every later turn): the tutor teaches the current module in a conversational, story-like way, one idea
at a time, ending each turn with a single question; it adapts to the learner's answers. When a module's
objectives are covered it ends its message with MODULE_DONE and the course moves on. "skip" moves on too.

Document text sent to the AI follows the licence policy in policy.py (open licences in full, others title +
abstract on the Gemini free tier).
"""

from __future__ import annotations

import difflib
import json
import re
import threading
import time

from pydantic import BaseModel, Field

from .. import llm, storage
from .agent import Cancelled, Plan, StreamBroken, TopicPlan, Turn, _friendly
from .policy import full_text_allowed

MODULE_DONE = "[[module complete]]"
_DONE_RE = re.compile(r"\s*\[\[\s*module complete\s*\]\]\s*", re.I)
SKIP_WORDS = {"skip", "/skip", "skip this module", "next module", "skip module"}
MAX_TOPICS = 7
MAX_MODULES = 8
MAX_INTAKE_TOPICS = 40     # a pasted roadmap or a whole week of notes keeps every topic, up to this
MAX_OBJECTIVES = 12
MATERIAL_EXCERPT = 2500
DOCS_PER_TOPIC = 6
THIN = 2  # a topic with fewer library documents than this is "thin"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor(
    chat_id INTEGER PRIMARY KEY REFERENCES chats(id) ON DELETE CASCADE,
    profile TEXT NOT NULL, syllabus TEXT NOT NULL DEFAULT '', module INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL);
"""


class TutorStore:
    """Tutor state, kept next to the chats (same sqlite file; deleting the chat deletes the course)."""

    def __init__(self, chats):
        self.chats = chats
        with chats._lock:
            chats.con.executescript(_SCHEMA)

    def create(self, chat_id: int, profile: dict) -> None:
        with self.chats._lock:
            self.chats.con.execute("INSERT OR REPLACE INTO tutor(chat_id, profile, created) VALUES(?,?,?)",
                                   (chat_id, json.dumps(profile, ensure_ascii=False), time.time()))
            self.chats.con.commit()

    def get(self, chat_id: int) -> dict | None:
        with self.chats._lock:
            r = self.chats.con.execute("SELECT profile, syllabus, module FROM tutor WHERE chat_id=?",
                                       (chat_id,)).fetchone()
        if not r:
            return None
        return dict(chat_id=chat_id, profile=json.loads(r[0]), syllabus=json.loads(r[1]) if r[1] else None,
                    module=r[2])

    def ids(self) -> set[int]:
        with self.chats._lock:
            return {r[0] for r in self.chats.con.execute("SELECT chat_id FROM tutor")}

    def save_profile(self, chat_id: int, profile: dict) -> None:
        with self.chats._lock:
            self.chats.con.execute("UPDATE tutor SET profile=? WHERE chat_id=?",
                                   (json.dumps(profile, ensure_ascii=False), chat_id))
            self.chats.con.commit()

    def save_syllabus(self, chat_id: int, syllabus: dict) -> None:
        with self.chats._lock:
            self.chats.con.execute("UPDATE tutor SET syllabus=?, module=0 WHERE chat_id=?",
                                   (json.dumps(syllabus, ensure_ascii=False), chat_id))
            self.chats.con.commit()

    def set_module(self, chat_id: int, module: int) -> None:
        with self.chats._lock:
            self.chats.con.execute("UPDATE tutor SET module=? WHERE chat_id=?", (module, chat_id))
            self.chats.con.commit()


# ------------------------------------------------------------------ LLM schemas

class LessonTopic(BaseModel):
    name: str = Field(description="Short topic name, e.g. 'Gradient descent'")
    query: str = Field(description="Search query to find documents on it: key technical terms only")
    why: str = Field(description="One short sentence: why this learner needs it for their goal")


class TopicDraft(BaseModel):
    assumed_known: list[str] = Field(description="What the learner's level/background implies they already know "
                                                 "(not taught), e.g. 'basic Python', 'linear algebra basics'")
    topics: list[LessonTopic] = Field(description="3-7 topics in teaching order, from foundations to the goal")


class Module(BaseModel):
    title: str
    summary: str = Field(description="One or two sentences: what the learner will be able to do after it")
    objectives: list[str] = Field(description="2-4 concrete learning objectives")
    docs: list[int] = Field(description="Numbers of the library documents this module teaches from (may be empty)")


class Syllabus(BaseModel):
    title: str = Field(description="Course title, 3-7 words")
    intro: str = Field(description="Two sentences that hook the learner: what they'll be able to do at the end")
    modules: list[Module] = Field(description="3-8 modules in order")


class IntakeTopic(BaseModel):
    name: str
    subtopics: list[str] = Field(default_factory=list)
    priority: str = "medium"
    why: str = ""


class IntakePlan(BaseModel):
    input_type: str = "question"
    subject: str = ""
    board: str | None = None
    class_or_level: str | None = None
    needs_clarification: bool = False
    clarifying_question: str | None = None
    assumed_known: list[str] = Field(default_factory=list)
    topics: list[IntakeTopic] = Field(default_factory=list)
    coverage_note: str = ""


# Same text as the fine-tuning data (training/seeds/lib.py reads it from here), so a local model can drop in.
INTAKE_SYSTEM = """You are the intake step of a study app. A learner sends whatever they have: a one-line question, a list of
topics, their notes, a roadmap, a question paper, or text extracted from a PDF or Word file (often with page numbers,
headers and broken lines). Turn it into a study plan.

Return ONLY valid JSON, no prose and no code fences:
{"input_type": "question" | "problem" | "topic_list" | "notes" | "roadmap" | "question_paper" | "chapter_text" | "syllabus",
 "subject": str, "board": str or null, "class_or_level": str or null,
 "needs_clarification": bool, "clarifying_question": str or null,
 "assumed_known": [str],
 "topics": [{"name": str, "subtopics": [str], "priority": "high" | "medium" | "low", "why": str}],
 "coverage_note": str}

Rules:
- Keep EVERY topic and subtopic the input contains, in the input's order. Never drop, merge away or shorten a topic
  because it looks minor. coverage_note says how many topics and subtopics were found and that all are included.
- A one-line question: expand it into the standard topics needed to answer it well at the learner's level.
- A question paper: map every question to the topic it tests; topics with more marks or more questions get higher priority.
- Text from a file: ignore extraction noise (page numbers, running headers, hyphenation, repeated titles); use the
  chapter's own headings as topics.
- Respect the learner's board and class (CBSE, ICSE/ISC, state boards, university courses). Fix obvious typos silently.
- Ask ONE short clarifying question only when the board, class or level would change what is taught and you can't tell;
  still give a best-guess plan. Otherwise set needs_clarification to false and clarifying_question to null.
- Facts must be exactly right. Don't invent chapter numbers, marks or exam patterns that aren't in the input."""


def intake_input(profile: dict) -> str:
    """The user message for the intake step: the learner's profile plus whatever they brought."""
    material = (profile.get("material") or "").strip()
    if material:
        src = f"{profile.get('material_kind') or 'file'} '{profile.get('material_name') or 'material'}' (extracted text)" \
            if profile.get("material_name") else "pasted text"
        body = material
    else:
        src, body = "typed message", profile.get("goal") or ""
    return f"Learner profile:\n{profile_brief(profile)}\n\nLearner's input ({src}):\n{body}"


def material_excerpt(material: str, topic: str, subtopics: list[str]) -> str:
    """The part of the learner's own material that a module is about: from where its name (or a subtopic) first
    appears, so each module teaches from the right section of an uploaded chapter or pasted notes."""
    if not material:
        return ""
    low = material.lower()
    for key in [topic, *subtopics]:
        k = re.sub(r"^(week|unit|chapter|topic)\s*\d+\s*[:.-]\s*", "", (key or "").strip(), flags=re.I).lower()
        if len(k) >= 4 and (i := low.find(k)) >= 0:
            start = low.rfind("\n", 0, i) + 1
            return material[start:start + MATERIAL_EXCERPT]
    return ""


_TOPICS_SYSTEM = """You design personal study plans. Given a learner's goal and background, list the topics they
must learn, in teaching order, from what they still lack up to the goal. Skip anything their level implies they
already know (e.g. a 2nd-year data-science student knows basic Python, school maths and intro statistics) and
anything they say they know; list those under assumed_known instead. Keep it focused: 3-7 topics."""

_SYLLABUS_SYSTEM = """You turn a learner's topics and the documents available in their personal library into a
short course. Group the topics into 3-8 ordered modules. For each module pick the documents (by number) that
teach it best; one document can serve more than one module but avoid near-duplicates. A module may have no
documents if the library lacks them; it is then taught from general knowledge. Only assign a document that
really teaches the module at this learner's level: a paper from a different field (e.g. quantum computing for a
classical machine-learning course) or a narrow research result for a foundations module is NOT a match; leave
the module without documents instead. Objectives must be concrete
("explain why...", "compute...", "choose between...")."""

TUTOR_SYSTEM = """You are a warm, sharp private tutor inside a study app. You teach one learner, one module at a
time, from their own library documents.

How you teach:
- Story-driven: teach each idea through a short story with characters, either people in everyday settings or the
  concepts themselves as characters (an enzyme as a busy locksmith, a variable as a labelled box). Vary the
  characters, settings and kinds of story; don't reuse the same ones. Keep every story concrete and easy to draw
  (people, objects, places, arrows), never vague. Use concrete numbers and tiny worked examples. Plain words first.
- The story must never bend the facts. In every teaching message, also state the exact exam-ready point (definition,
  rule, formula or date) on its own line as **Key fact:** ..., so the learner can use it without the story.
- Cover everything: teach every objective and every topic named in the module's sources, in order, giving each the
  same care. Never skip, merge or rush a topic because it looks minor. When you start a new topic, add a progress line
  like **Topic 2 of 5:** <topic>, so the learner always knows what's covered and what's left.
- One idea per message. Keep messages short (about 120-220 words) and readable: short paragraphs, the odd bullet
  list or formula (LaTeX inline with $...$), code only when it helps.
- End EVERY message with exactly one question for the learner: a quick check, a prediction, or a choice. Then stop
  and wait. Never answer your own question.
- When the learner answers: tell them honestly if it's right, fix misconceptions gently, and build on their answer.
  If they're struggling, slow down and use a simpler analogy; if they're breezing through, go faster and deeper.
- Ground what you teach in the module's sources and cite them like [1]; don't quote more than a sentence from any
  source. If the sources don't cover something, teach it from general knowledge and say so briefly.
- Learner requests: "simpler" -> re-explain more simply; "example" -> a fresh worked example; "quiz me" -> 2-3
  short questions one at a time; "continue" -> next idea.
- When every objective of the current module has been taught and the learner has answered a check question on
  it correctly, finish with a 2-3 line recap and then put the marker [[module complete]] on its own final line
  (instead of a question). Never use the marker before that."""


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()[:120]


def dedupe(docs: list[dict]) -> list[dict]:
    """Drop documents that repeat one already kept: same URL, same title, or a near-identical title
    (e.g. an arXiv preprint and its journal version; the same lecture listed twice)."""
    kept: list[dict] = []
    titles: list[str] = []
    urls: set[str] = set()
    for d in docs:
        nt = _norm_title(d.get("title", ""))
        if d["url"] in urls or (nt and any(nt == k or difflib.SequenceMatcher(None, nt, k).ratio() > 0.9
                                           for k in titles)):
            continue
        urls.add(d["url"])
        titles.append(nt)
        kept.append(d)
    return kept


_STOP = set("""a an and are as at be by for from how in into is it its of on or the to with using via what why
introduction basics basic fundamentals overview understand want learn know well enough read current papers paper
able get good better level myself own up""".split())


def _words(text: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-z][a-z0-9]+", (text or "").lower()) if len(w) > 2 and w not in _STOP}


def relevant(query: str, title: str, text: str) -> bool:
    """At least half the topic's key words (stem-ish: first 6 letters) appear in the document's title or summary,
    so a quantum-computing paper isn't offered for 'chain rule' just because the library has little else."""
    q = _words(query)
    if not q:
        return True
    return len(q & _words(f"{title} {text}")) / len(q) >= 0.5


def strip_marker(text: str) -> tuple[str, bool]:
    done = bool(_DONE_RE.search(text))
    return _DONE_RE.sub("\n", text).rstrip(), done


def profile_brief(p: dict) -> str:
    lines = [f"Goal: {p.get('goal') or '-'}", f"Level / background: {p.get('level') or 'not given (assume a beginner)'}"]
    if p.get("known"):
        lines.append(f"Already knows: {p['known']}")
    if p.get("style"):
        lines.append(f"Preferred style: {p['style']}")
    if p.get("board_or_class"):
        lines.append(f"Board / class: {p['board_or_class']}")
    if p.get("material_name") or p.get("material"):
        lines.append(f"Brought their own material: {p.get('material_name') or 'pasted text'}")
    return "\n".join(lines)


class TutorTurn(Turn):
    """One turn of a tutor chat: plans the course on the first turn, teaches on every later one."""

    def __init__(self, chat_id: int, message: str, history: list[dict], emit, tutor: TutorStore,
                 cancel_event: threading.Event | None = None):
        super().__init__(chat_id, message, history, emit, "standard", cancel_event=cancel_event)
        self.tutor = tutor
        self.state = tutor.get(chat_id) or {}
        self.sources: list[dict] = []

    # ---------------------------------------------------------------- planning
    def _topics(self, profile: dict) -> TopicDraft:
        goal = profile.get("goal", "")
        keywords = " ".join(w for w in re.findall(r"[A-Za-z][A-Za-z0-9+#-]+", goal) if w.lower() not in _STOP)
        fallback = TopicDraft(assumed_known=[], topics=[LessonTopic(name=(keywords or goal or "Topic")[:60],
                                                                     query=keywords or goal, why="")])
        if not llm.available():
            return fallback
        try:
            draft = self._bg(lambda: llm.ask(_TOPICS_SYSTEM, profile_brief(profile), TopicDraft, effort="low",
                                             max_tokens=2000, cancelled=self.cancelled, notify=self._note))
        except Cancelled:
            raise
        except Exception:
            draft = None
        if not draft or not draft.topics:
            return fallback
        draft.topics = draft.topics[:MAX_TOPICS]
        return draft

    def _library_docs(self, store, topics: list[LessonTopic]) -> dict[str, list[dict]]:
        from .. import search

        out: dict[str, list[dict]] = {}
        for t in topics:
            self._check()
            try:
                hits = search.search(store, t.query, n=DOCS_PER_TOPIC * 2)
            except Exception:
                hits = []
            docs = []
            for h in hits:
                title = h.get("title") or h["url"]
                snippet = re.sub(r"<[^>]+>|\*\*", " ", h.get("snippet") or h.get("summary") or "")
                if not relevant(t.query, title, snippet):
                    continue
                # on-topic by title (not just a passing mention in the text): the only ones used without the LLM
                docs.append(dict(url=h["url"], title=title, source=h.get("source") or "", kind=h.get("kind") or "",
                                 license=h.get("license") or "", topic=t.name, snippet=snippet[:240],
                                 strong=bool(_words(t.query) & _words(title))))
            out[t.name] = dedupe(docs)[:DOCS_PER_TOPIC]
        return out

    def _intake(self, profile: dict) -> IntakePlan | None:
        """Read whatever the learner brought (a one-liner, pasted notes, a roadmap, a question paper, an uploaded
        chapter) into a plan that keeps every topic. None if no AI is available or the call fails."""
        if not llm.available():
            return None
        try:
            plan = self._bg(lambda: llm.ask(INTAKE_SYSTEM, intake_input(profile), IntakePlan, effort="low",
                                            max_tokens=8000, cancelled=self.cancelled, notify=self._note))
        except Cancelled:
            raise
        except Exception:
            return None
        if not plan:
            return None
        plan.topics = [t for t in plan.topics if t.name.strip()][:MAX_INTAKE_TOPICS]
        return plan if plan.topics else None

    def plan_course(self) -> str:
        profile = self.state.get("profile") or {}
        material = (profile.get("material") or "").strip()
        self.emit("status", text="Reading what you brought..." if material else "Working out what you need to learn...")
        intake = self._intake(profile)
        question = ((intake.clarifying_question or "").strip() if intake and intake.needs_clarification else "")
        if question and not profile.get("clarified"):
            # ask once (board, class or level would change the course), then plan with the answer next turn
            profile.update(clarified=True, pending_question=question)
            self.tutor.save_profile(self.chat_id, profile)
            self.state["profile"] = profile
            text = f"Before I build your course, one quick question so I pitch it right:\n\n**{question}**"
            self.emit("token", text=text)
            return text
        if intake:
            draft = TopicDraft(assumed_known=intake.assumed_known, topics=[
                LessonTopic(name=t.name, query=" ".join([t.name, *t.subtopics[:3]])[:200], why=t.why) for t in intake.topics])
        else:
            draft = self._topics(profile)
        # a long plan or the learner's own material: one module per topic, so nothing is merged away
        keep_all = bool(intake) and (len(intake.topics) > MAX_TOPICS or bool(material))
        self.emit("tutor_topics", topics=[t.model_dump() for t in draft.topics], assumed_known=draft.assumed_known)
        store = storage.LayeredStore()
        self.emit("status", text="Checking what your library covers...")
        by_topic = self._library_docs(store, draft.topics)
        thin = [t for t in draft.topics if sum(d["strong"] for d in by_topic.get(t.name, [])) < THIN]
        collected = 0
        # the learner's own material is the main source; otherwise collect for a few thin topics, not dozens
        if thin and profile.get("collect", True) and not material and len(thin) <= MAX_TOPICS:
            plan = Plan(intent="collect", topics=[TopicPlan(name=t.name, query=t.query, include_courses=False,
                                                            count=6) for t in thin],
                        title="", note="")
            self.emit("status", text=f"Your library is thin on {len(thin)} topic(s); collecting material first...")
            try:
                self.collect(plan, store)
            except Cancelled:
                raise
            except Exception as e:  # collecting is a bonus: teach from what's there
                self.emit("status", text=f"Couldn't collect more ({_friendly(e)}); using what you have.")
            collected = len(self.added)
            by_topic = self._library_docs(store, draft.topics)

        # number the documents once across topics (overlaps merged)
        pool = dedupe([d for t in draft.topics for d in by_topic.get(t.name, [])])
        for i, d in enumerate(pool, 1):
            d["n"] = i
        coverage = [dict(topic=t.name, why=t.why, docs=sum(1 for d in pool if d["topic"] == t.name and d["strong"]))
                    for t in draft.topics]

        if keep_all:
            syllabus = self._syllabus_from_intake(intake, pool, coverage, collected, material)
        else:
            syllabus = self._syllabus_from_llm(profile, draft, pool, coverage, collected, material)
        self.tutor.save_syllabus(self.chat_id, syllabus)
        self.state.update(syllabus=syllabus, module=0)
        self.emit("syllabus", syllabus=syllabus, module=0)
        return self.teach(opening=True)

    @staticmethod
    def _doc_refs(docs: list[dict]) -> list[dict]:
        return [{k: d[k] for k in ("url", "title", "source", "kind", "license")} for d in docs]

    def _syllabus_from_intake(self, intake: IntakePlan, pool: list[dict], coverage: list[dict], collected: int,
                              material: str) -> dict:
        modules = []
        for t in intake.topics:
            docs = [d for d in pool if d["topic"] == t.name and d["strong"]][:6]
            modules.append(dict(title=t.name, summary=t.why, objectives=(t.subtopics or [t.name])[:MAX_OBJECTIVES],
                                docs=self._doc_refs(docs), done=False, priority=t.priority,
                                material=material_excerpt(material, t.name, t.subtopics)))
        title = (intake.subject or "Your course").strip()
        return dict(title=title if len(title) <= 60 else title[:57].rsplit(" ", 1)[0] + "...",
                    intro=intake.coverage_note, assumed_known=intake.assumed_known, coverage=coverage,
                    collected=collected, modules=modules)

    def _syllabus_from_llm(self, profile: dict, draft: TopicDraft, pool: list[dict], coverage: list[dict],
                           collected: int, material: str) -> dict:
        syl = None
        if llm.available():
            listing = "\n".join(f"[{d['n']}] ({d['topic']}; {d['kind'] or d['source']}) {d['title']} :: {d['snippet']}"
                                for d in pool) or "(the library has nothing on these topics)"
            user = (f"Learner:\n{profile_brief(profile)}\n\nAssumed known: {', '.join(draft.assumed_known) or '-'}"
                    f"\n\nTopics in order:\n" + "\n".join(f"- {t.name}: {t.why}" for t in draft.topics)
                    + f"\n\nLibrary documents:\n{listing}")
            self.emit("status", text="Designing your course...")
            try:
                syl = self._bg(lambda: llm.ask(_SYLLABUS_SYSTEM, user, Syllabus, effort="low", max_tokens=4000,
                                               cancelled=self.cancelled, notify=self._note))
            except Cancelled:
                raise
            except Exception:
                syl = None
        if not syl or not syl.modules:
            goal = profile.get("goal", "your topic")
            syl = Syllabus(title=goal if len(goal) <= 60 else goal[:57].rsplit(" ", 1)[0] + "...", intro="",
                           modules=[Module(title=t.name, summary=t.why, objectives=[],
                                           docs=[d["n"] for d in pool if d["topic"] == t.name and d["strong"]])
                                    for t in draft.topics])
        by_n = {d["n"]: d for d in pool}
        modules = []
        for m in syl.modules[:MAX_MODULES]:
            docs = [by_n[n] for n in dict.fromkeys(m.docs) if n in by_n][:6]
            modules.append(dict(title=m.title, summary=m.summary, objectives=m.objectives[:MAX_OBJECTIVES],
                                docs=self._doc_refs(docs), done=False,
                                material=material_excerpt(material, m.title, m.objectives)))
        return dict(title=syl.title, intro=syl.intro, assumed_known=draft.assumed_known, coverage=coverage,
                    collected=collected, modules=modules)

    # ---------------------------------------------------------------- teaching
    def _module_sources(self, module: dict) -> str:
        store = storage.LayeredStore()
        parts = []
        first = 1
        if module.get("material"):
            # the learner's own uploaded or pasted material comes first: it's what they asked to learn
            name = (self.state.get("profile") or {}).get("material_name") or "pasted notes"
            parts.append(f"[1] Your material: {name} (provided by the learner)\n{module['material']}")
            first = 2
        for i, d in enumerate(module.get("docs") or [], first):
            try:
                doc = store.get_doc(d["url"]) or {}
            except Exception:
                doc = {}
            if full_text_allowed(d.get("license") or doc.get("license")):
                body = (doc.get("text") or doc.get("summary") or "")[:2500]
            else:
                body = (doc.get("summary") or "")[:600] + " [abstract only: licence]"
            parts.append(f"[{i}] {d['title']} ({d.get('kind') or d.get('source') or ''})\n{body}")
        return "\n\n".join(parts) or "(no library documents for this module: teach from general knowledge)"

    def teach(self, opening: bool = False, note: str = "") -> str:
        syl = self.state["syllabus"]
        idx = self.state.get("module", 0)
        if idx >= len(syl["modules"]):
            text = ("**You've finished the course!** 🎉\n\nPick any module in the course panel to revisit it, ask me "
                    "anything about what we covered, or start a new course for your next goal.")
            self.emit("token", text=text)
            return text
        mod = syl["modules"][idx]
        # the module's documents become this message's numbered sources, so [1] in the lesson links to them
        self.sources = [dict(n=i, topic=mod["title"], title=d["title"], url=d["url"], source=d.get("source") or "",
                             kind=d.get("kind") or "", license=d.get("license") or "")
                        for i, d in enumerate(mod.get("docs") or [], 2 if mod.get("material") else 1)]
        if self.sources:
            self.emit("sources", sources=self.sources)
        outline = "\n".join(f"{'->' if i == idx else '  '} {i + 1}. {m['title']}{' (done)' if m.get('done') else ''}"
                            for i, m in enumerate(syl["modules"]))
        brief = (f"Learner:\n{profile_brief(self.state['profile'])}\nAssumed known: "
                 f"{', '.join(syl.get('assumed_known') or []) or '-'}\n\nCourse: {syl['title']}\n{outline}\n\n"
                 f"CURRENT MODULE {idx + 1}: {mod['title']}\n{mod.get('summary', '')}\nObjectives:\n"
                 + "\n".join(f"- {o}" for o in mod.get("objectives") or []) + "\n\nModule sources:\n"
                 + self._module_sources(mod))
        if opening and idx == 0:
            ask = ("Start the course: in 2-3 sentences welcome the learner, say what the course will get them to "
                   "(no list of modules, they can see it), then begin module 1 with a hook and its first idea.")
        elif opening:
            ask = f"{note}Begin module {idx + 1} with a short bridge from the previous module, a hook, and its first idea."
        else:
            ask = f"Learner's message: {self.message}"
        history = [(m["role"], strip_marker(m["content"])[0]) for m in self.history[-14:]
                   if m["role"] in ("user", "assistant")] if not opening or idx else []
        if not llm.available():
            text = ("Add a Gemini API key (Settings → API keys) and I'll teach this course.\n\n"
                    f"**Module {idx + 1}: {mod['title']}**\n{mod.get('summary', '')}\n\nRead:\n"
                    + "\n".join(f"- [{d['title']}]({d['url']})" for d in mod.get("docs") or []))
            self.emit("token", text=text)
            return text
        self.emit("status", text=f"Module {idx + 1}: {mod['title']}")
        try:
            return self._stream(TUTOR_SYSTEM, history + [("user", f"{brief}\n\n---\n{ask}")], max_tokens=2048)
        except StreamBroken as e:
            msg = "\n\n*The model stopped mid-message. Say “continue” to pick up from here.*"
            self.emit("token", text=msg)
            return e.partial + msg

    def advance(self) -> None:
        syl = self.state["syllabus"]
        idx = self.state.get("module", 0)
        if idx < len(syl["modules"]):
            syl["modules"][idx]["done"] = True
        self.state["module"] = idx + 1
        self.tutor.save_syllabus(self.chat_id, syl)  # also resets module; set it after
        self.tutor.set_module(self.chat_id, idx + 1)
        self.emit("syllabus", syllabus=syl, module=idx + 1)

    def run(self) -> dict:
        meta: dict = {"tutor": True}
        try:
            if not self.state:
                raise RuntimeError("this chat is not a tutor course")
            if not self.state.get("syllabus"):
                profile = self.state.get("profile") or {}
                if profile.pop("pending_question", None):
                    # this message answers the clarifying question asked before planning
                    profile["board_or_class"] = self.message.strip()[:300]
                    self.tutor.save_profile(self.chat_id, profile)
                    self.state["profile"] = profile
                content = self.plan_course()
                meta["added_docs"] = self.added
                meta["stats"] = self.stats
            elif self.message.strip().lower().rstrip(".!") in SKIP_WORDS:
                self.advance()
                content = self.teach(opening=True, note="The learner chose to skip the previous module. ")
            else:
                content = self.teach()
            content, done = strip_marker(content)
            syl = self.state.get("syllabus") or {}
            meta["module"] = self.state.get("module", 0)
            if done:
                meta["module_done"] = meta["module"]
                self.advance()
                if self.state["module"] >= len(syl.get("modules") or []):
                    meta["course_done"] = True
            meta["total"] = len(syl.get("modules") or [])
            if self.sources:
                meta["sources"] = self.sources
            return dict(content=content, meta=meta)
        except Cancelled:
            meta["cancelled"] = True
            return dict(content="*Stopped.*", meta=meta)
        except Exception as e:
            import traceback

            self.emit("error", text=_friendly(e))
            return dict(content=f"**Something went wrong:** {_friendly(e)}",
                        meta=meta | {"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-2000:]})


__all__ = ["TutorStore", "TutorTurn", "dedupe", "strip_marker", "MODULE_DONE", "TUTOR_SYSTEM"]
