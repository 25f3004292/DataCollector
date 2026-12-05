# 📚 OpenShelf

**Tell it what you want to learn. It builds you a library, then teaches you from it.**

OpenShelf collects high-value research papers and free university course material on a topic (e.g. "AGI") from
**15 research-paper / open-content APIs** and **20 top institutes / research labs** (MIT OpenCourseWare, Stanford,
NPTEL, …), ranks it, and stores it in a compact **layered store** you can chat with, search, learn from with the
built-in **Tutor**, or turn into a training corpus. Version 0.2.0 (see `CHANGELOG.md`). The command-line tool and
Python package are called `infocollector`.

**▶ See it in action:** [step-by-step screenshots](#how-it-works-step-by-step) below.

## How it works (step by step)

**Step 1: Open OpenShelf and press Continue.** On first launch it says what the app is and the one rule: the material belongs to universities like MIT and is for personal, educational use only (no commercial use).

![Step 1: welcome screen](screenshots/step1-welcome.png)

**Step 2: Add your free Gemini key.** Click **Add a Gemini key** (top right) and paste it in. Quotes or a `GEMINI_API_KEY=` prefix are fine.

![Step 2: add a Gemini key](screenshots/step2-key.png)

**Step 3: Search for anything.** Type what you want to learn and press **Send**.

![Step 3: ask a research question](screenshots/step3-ask.png)

**Step 4: Wait while the data is collected.** OpenShelf searches arXiv, OpenAlex, Semantic Scholar, MIT OpenCourseWare, NPTEL and more, then saves the papers and lecture notes.

![Step 4: collecting](screenshots/step4-collect.png)

**Step 5: Check the tables.** **Library → Documents** lists every saved file; **Catalog** lists every paper and course it found.

![Step 5: library tables](screenshots/step5-library.png)

**Step 6: Ask questions in the chat.** Answers cite the documents you collected. Ask follow-ups, or type `/` for commands.

![Step 6: chat with your library](screenshots/step6-chat.png)

## Try it in 2 minutes (Windows)

```powershell
git clone https://github.com/25f3004292/DataCollector.git OpenShelf
cd OpenShelf
python -m venv .venv
.venv\Scripts\pip install -e ".[dashboard]"
.venv\Scripts\python -m playwright install chromium
.venv\Scripts\infocollector app --install    # adds an OpenShelf shortcut to your Desktop and Start menu
```

Open **OpenShelf** from the Desktop and click **Continue** on the welcome screen. Add a free Gemini key under
**Settings → API keys** (get one at [aistudio.google.com](https://aistudio.google.com/apikey)), then ask something
like *"I need information about quantum machine learning"*. OpenShelf is a private desktop app: your library,
chats and keys never leave your PC, which is why there is no shared online version.

> **Before you use it, read [USAGE_RULES.md](USAGE_RULES.md) and [PRIVACY.md](PRIVACY.md).** The code is MIT
> licensed ([LICENSE](LICENSE)); the papers and course materials it downloads are **not**: each keeps its own
> licence, and most allow only personal, non-commercial study and research. Don't redistribute downloaded PDFs,
> don't train on documents with unknown or NoDerivatives licences, and keep anything built on NC material
> non-commercial.

## Setup (Windows / PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\pip install -e .
.venv\Scripts\python -m playwright install chromium
copy .env.example .env    # then put your ANTHROPIC_API_KEY (optional, recommended) in .env
```

Keys and settings can live in `.env` (project folder or data folder); real environment variables win.

## Desktop app

```powershell
.venv\Scripts\infocollector app --install
```

creates an **OpenShelf** shortcut on your Desktop and in the Start menu. It opens the dashboard in its own
window (Edge/Chrome app mode: no address bar or tabs, its own taskbar entry) and stops the server when you close
it. `infocollector app` opens it from a terminal; `infocollector app --uninstall` removes the shortcuts.

## Dashboard (chat in your browser)

```powershell
.venv\Scripts\pip install -e ".[dashboard]"
.venv\Scripts\infocollector dashboard
```

This opens `http://127.0.0.1:8765` (only reachable from your own PC). Saved chats are on the left (rename with a
double-click or the pencil, pin, delete). Ask something like *"I need information about quantum machine learning
and quantum AI"*: Gemini splits it into topics, the collector gathers papers (and lecture notes where useful)
for each one with live progress, and the answer cites the sources it used.

* **It knows what you mean:** greetings and thanks get an instant reply; a direct question ("what is a qubit?")
  gets a direct answer (using your library if it has something); only research requests collect new material.
* **Each chat remembers what it found:** "25 more" brings 25 documents this chat hasn't seen, digging deeper into
  the sources instead of returning the same top results; anything already in your library is never collected twice.
* **Stop** ends the current step within a second; whatever was collected so far is kept.
* **Busy models:** when a Gemini model is overloaded it switches to the next free model
  (3.8-flash → 3.6-flash → 3.5-flash-lite → 3.1-flash-lite) and says so in the status line. If a model drops
  out mid-answer, the answer restarts on the next one.
* **Real documents (Standard and Deep):** besides the catalog, research turns download the actual files into a
  folder per chat, `data\documents\<date time> — <chat name>\`:
  * `Research papers\<topic>\<year> - <title>.pdf`: open-access PDFs (Standard up to 12, Deep up to 30 per turn);
  * `Courses\MIT OCW - 6.867 Machine Learning (Fall 2006)\Lecture Notes\01 - ....pdf`: free university course
    materials by section (lecture notes, slides, assignments, exams, readings), in lecture order, from
    **MIT OpenCourseWare** (1 course per topic in Standard, 2 in Deep), **Stanford Engineering Everywhere** and
    **NPTEL** (IITs & IISc: assignment PDFs plus a generated `Course outline.md` of weeks and lessons with
    YouTube links), each when it has a close match.

  Quick mode only searches (no downloads). Paywalled or robots-blocked files are skipped (including Google Drive
  links), and arXiv's 15-second crawl delay is respected. A file a chat already has is never downloaded again.
  Open Yale Courses is not a source: it blocks automated access.
* **Speed:** course files download in the background from the moment the request is understood, while papers
  are being collected; paper PDFs download 4 at a time across sites and also supply the papers' full text (so
  arXiv is contacted once per paper); the answer is written while the last course files finish.
* **Library → Documents** lists every file (search, filter by chat or papers/courses, sort). Tick files and
  **Download as ZIP** to get just those (e.g. **Select newest** after an update), open a file in the app, save it,
  or **Show in folder**.
* **Library → Catalog** is your book catalogue of every paper and course: automatic **topic shelves**, your own
  **shelves** (create, rename, delete; add or remove items in bulk), a **reading status** per item (to read /
  reading / done) and **notes** that save as you type. Click an item for its abstract, files, status, shelves and
  notes; search also looks inside your notes.
* **Navigation:** profile menu at the top of the sidebar (your name, key status), Search (Ctrl/⌘+K: chats and
  your library), New chat, Library (everything collected, searchable, with "research this topic" chips), and the
  sidebar collapses from the top bar. Ctrl/⌘+, opens settings.
* **Keys:** Settings → API keys. Add as many free Gemini keys as you like; when one is rate-limited, rejected or
  not responding, the next one takes over and the first comes back after a cool-down. Keys stay in your data folder.
* **Learn with Tutor** (sidebar) turns your library into a course taught as a conversation. Tell it once what you
  want to learn and your level (e.g. *"2nd-year data science student, done the maths foundations and some
  Python"*). It works out the topics you need and skips what your level implies you know, checks what your library
  covers (merging overlapping papers and lectures), optionally collects papers for thin topics, and builds ordered
  modules. Each lesson is short and story-like, cites the module's documents and ends with one question; buttons
  for **Continue / Simpler please / Give me an example / Quiz me / Skip this module**, and click any module in the
  course panel to jump to it. It runs on Gemini plus your library (no model training needed).
* **Rules & privacy:** shown once on first launch (accept to continue) and any time from Settings. **Settings →
  AI & licences** chooses what document text the AI may read: by default only openly licensed documents (CC0,
  public domain, CC BY, CC BY-SA) are sent in full on the Gemini free tier; others go as title + short abstract.
* **Commands** in the input: `/research`, `/search` (only what's already collected), `/quick`, `/deep`.
* **Paperclip** imports a reading list (`.bib`, `.ris`, or a `.txt` of DOIs / arXiv ids / links).
* **Depth:** Quick (fast), Standard (full text, follows citations), Deep (more sources, slower).

The front end is React + TypeScript + Tailwind (shadcn layout) in `web/`; the built files ship inside the Python
package, so Node is only needed to change the UI: `cd web; npm install; npm run dev` (hot reload on :5173 with the
Python server running) and `npm run build` to update the packaged copy.

## Use

```powershell
.venv\Scripts\infocollector sources                     # list sources/sites, login status
.venv\Scripts\infocollector sources --check             # check all 20 start pages load
.venv\Scripts\infocollector login edx                   # one-time sign-in (you type your password)
.venv\Scripts\infocollector collect "artificial general intelligence" --limit 40 --full-text
.venv\Scripts\infocollector collect "reinforcement learning" --papers none --sites mit-ocw,caltech-lfd,deepmind --pages 30
.venv\Scripts\infocollector search "world models for planning" --text
.venv\Scripts\infocollector stats
.venv\Scripts\infocollector export corpus.jsonl --min-score 6
```

More commands:

```powershell
infocollector collect --topics-file topics.txt --since 2023-01-01 --expand 3 --enrich --dry-run
infocollector update                       # re-run every topic collected before
infocollector report                       # store summary, thin areas, suggested next queries
infocollector search "planning" --source arxiv --license cc-by --json
infocollector export out.csv --format csv  # or jsonl / markdown (a folder)
infocollector build-corpus out/ --licenses commercial-ok --scrub-pii --strip-refs --attribution
infocollector corpus-validate out/         # also: corpus-sample, corpus-diff
infocollector licenses                     # license audit before a commercial build
infocollector store verify|compact|backup|restore|prune|remove|dedupe|show|list|failed
infocollector doctor [--network] | config show | runs | selftest
```

Finding more, and better text:

```powershell
infocollector collect "world models" --snowball 5 --recommend 3   # follow citations + recommendations
infocollector collect "world models" --auto-expand 3 --adaptive --quota 200
infocollector import reading-list.bib --topic "world models"      # also .ris, a DOI/arXiv/URL list, or .jsonl
infocollector fetch-fulltext --limit 100                          # upgrade abstract-only docs to full text
infocollector sources --health                                    # live-ping every API source
```

Search, learning your taste, and the corpus:

```powershell
infocollector find '"world model" planning source:arxiv year:>2022 NOT survey' --save wm
infocollector similar https://arxiv.org/abs/1803.10122
infocollector label good <url>  /  label-suggest  /  train  /  why <url>
infocollector build-corpus out/ --licenses commercial-ok
infocollector export-hf out/ hf-dataset/                          # Hugging Face `datasets` folder
```

Running it unattended:

```powershell
infocollector --home D:\research schedule --at 03:00 --install   # Windows Task Scheduler (cron line on Linux/macOS)
infocollector report --html report.html                            # store dashboard as a single HTML file
infocollector store snapshot create before-cleanup                 # also: list, diff A B, fingerprint
infocollector store merge D:\other\data   /   store evict 2000 --apply   /   store reindex   /   store gc
infocollector debug-bundle                                         # redacted zip for bug reports
```

Set `notify` in `config.toml` (or `INFOCOLLECTOR_NOTIFY`) to a webhook URL or a file path to get a JSON event
after every collection run. Logs go to `data\logs\infocollector.log` (JSON lines, secrets redacted).
A `Dockerfile` is included for running it in a container.

Data lives in `.\data` (override with `INFOCOLLECTOR_HOME`). Optional settings go in `data\config.toml`
(see `config show`); extra institute sites go in `data\sites.toml`. See `ARCHITECTURE.md` and
`UPGRADE_PLAN.md`.

Extras: `pip install -e .[lang]` (langdetect), `.[fast]` (numpy MinHash, tiktoken), `.[dev]` (pytest, ruff).
Sources with no key: arxiv, openalex, europepmc, openreview, crossref, wikipedia, doaj, zenodo,
internetarchive, gutenberg (set `UNPAYWALL_EMAIL` for PDF lookups, `S2_API_KEY` for Semantic Scholar).

## What's inside

| Part | File | What it does |
|---|---|---|
| Paper sources | `papers.py` | arXiv, OpenAlex, Semantic Scholar, Europe PMC, OpenReview, Crossref, DOAJ, Zenodo, HAL, DBLP, bioRxiv, medRxiv, Wikipedia, Internet Archive, Gutenberg through their **official APIs** (no scraping, no login); full-text chain arXiv HTML > PDF > open-access PDF > PMC |
| Collector | `collector.py` | parallel fetch, health cool-down, snowball/recommendations, adaptive stop, quotas |
| Extraction | `extract.py` | PDF (two-column order), HTML, DOCX, PPTX, notebooks, subtitles -> clean text; license and boilerplate detection |
| Search | `search.py` | filters, boolean/phrase queries, FTS + embedding re-rank, snippets, saved searches |
| Learned ranking | `learn.py`, `embed.py` | your good/bad labels train a small logistic-regression ranker; hashing embeddings |
| Corpus | `corpus.py` | cleaning, MinHash near-dup removal, license filters, PII scrub, chunking, train/val split, manifest |
| Site registry | `sites.py` | 20 sites: MIT OCW, Stanford SEE, Stanford Online, Harvard, edX, Yale OYC, CMU OLI, NPTEL, Caltech, OpenLearn, Cambridge, UW, CMU ML blog, BAIR, Stanford HAI, DeepMind, Google Research, OpenAI, Anthropic, Microsoft Research |
| Layout-aware agent | `browser.py` | Opens each page in a real browser, snapshots its links/buttons/search boxes, and decides which links are material (PDFs, notes, slides, transcripts), which lead deeper, whether to search, and whether an Enroll/Audit button gates content |
| One-time login | `browser.py: login` | Opens a visible browser with a per-site profile. **You** sign in; cookies are saved in `data/profiles/<site>` and reused headlessly |
| Ranker | `ranker.py` | Scores each item 0-10 and labels it fundamental / survey / frontier / applied / off-topic |
| Layered store | `storage.py` | See below |

### The layered store (the "MoE memory" idea)

```
data/store/router.sqlite                  <- the gate: a term profile for every block
data/store/layers/ai/agi.sqlite           <- layer "ai", block "agi"
data/store/layers/ai/reinforcement-learning.sqlite
data/store/layers/math/...
```

* **Layer** = domain (ai, math, physics, bio-med, cs-systems, ...). **Block** = topic shard inside it.
* **Search routes like mixture-of-experts:** the router scores every block's profile against the query
  and only opens the top-k blocks (`--blocks 3`), so a query never scans the whole corpus.
* **Compact:** text is zstd-compressed (about 3x), the full-text index is contentless FTS5 (it never stores
  a second copy of the text), and duplicates are dropped by arXiv id, DOI, URL and content hash.

## Claude

With `ANTHROPIC_API_KEY` set, Claude (`claude-opus-5-5` at low effort, override with `INFOCOLLECTOR_MODEL`)
reads page layouts and ranks items. Without a key everything still runs on keyword heuristics, which
work but are less clever: the agent goes breadth-first instead of heading straight for "Lecture Notes".
Rough cost: one call per page visited plus one per 20 items ranked.

## Good to know

* **Licenses matter for training.** Each document stores the license the source reports (OCW, SEE and
  Yale are CC BY-NC-SA, which is *non-commercial*). Filter on it before you train on anything.
* **Terms of service:** sites that need a login (edX, CMU OLI) often forbid automated access in their
  terms. Read them before you crawl those sites. Coursera is left out on purpose for this reason.
* **Politeness:** the collector follows robots.txt, waits 2 s between requests to a host (3 s on arXiv),
  and backs off on 429 errors. Semantic Scholar often rate-limits anonymous use; set a free `S2_API_KEY`.
* **Live-check notes (Nov 2026):** arXiv, OpenAlex, Crossref, Zenodo and Wikipedia answered real requests.
  Wikipedia needs a contact in the User-Agent: set `INFOCOLLECTOR_CONTACT` to your email or URL.
  DOAJ's Cloudflare currently returns 403 to our identified crawler (we don't disguise it), and
  gutendex.com timed out. A failing source never stops the others; it shows up in the summary table.
* **Enrolling** only happens with `--allow-enroll`, and the collector asks you to confirm each click.
