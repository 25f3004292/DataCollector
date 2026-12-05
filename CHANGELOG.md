# Changelog

## 0.3.0 (unreleased)

### Added
- **Tutor mode:** goal + level asked once per course; topic plan that skips assumed knowledge; library coverage
  check with overlap merging (same URL / near-identical titles) and topic relevance filtering; optional collection
  for thin topics; LLM-built modules with objectives; conversational lessons with one check question per turn,
  automatic module completion, skip / jump, quick-reply buttons, course panel with progress (`/api/tutor`).
- **Open-source readiness:** `LICENSE` (MIT, code only), `USAGE_RULES.md`, `PRIVACY.md`; in-app Rules & privacy
  screen with first-run acceptance (`/api/consent`).
- **Licence-safe AI:** `ai_text_policy` (`open-only` default | `all`), Settings → AI & licences.

### Changed
- `build-corpus` defaults to the `noncommercial-training` preset (no ND / unknown licences) and writes
  `ATTRIBUTION.md` unless `--no-attribution`.
- Licence labels: Stanford SEE is CC BY-NC-SA 4.0; NPTEL shows "not stated".

## 0.2.0 — 2026-11-22

Round 2 (upgrades 101–200, see `UPGRADE_PLAN_2.md`).

### Added
- **Full text:** `resolve_fulltext` chain (arXiv HTML → PDF → open-access PDF → Europe PMC), `text_status` per
  document, `fetch-fulltext` backfill command, two-column PDF reading order, caption/footnote stripping.
- **Sources:** bioRxiv, medRxiv, HAL, DBLP (15 API sources in total), source health tracking with automatic
  cool-down, `sources --health` live ping.
- **Discovery:** `collect --snowball N` (references + citing works), `--recommend N` (Semantic Scholar),
  `--auto-expand N` (queries from thin areas of the store), `--adaptive` stop, `--quota N` per topic,
  `import` for DOI/arXiv/URL lists, BibTeX, RIS and exported JSONL.
- **Ranking without an API key:** labels (`label`, `label-suggest`), logistic-regression ranker (`train`),
  hashing embeddings (`embed-index`), venue/author reputation (`reputation.toml`), `why` explanations.
- **Search:** `find` with filters (`source:arxiv year:>2022 license:cc-by`), boolean/phrase queries,
  highlighted snippets, saved searches, result export, `similar`.
- **Corpus:** parallel workers, incremental cache, faster MinHash, chunk-level dedupe, quality filters (code ratio,
  gibberish, web boilerplate), language allowlist, resumable builds, `export-hf` dataset folders.
- **Store:** version history, `store snapshot create|list|diff`, `store fingerprint`, `store import|merge|reindex|gc`,
  `store evict` size budget, read-only open mode.
- **Ops:** global `--home`, `.env` loading, JSON logs + rotating log file with secret redaction, webhook/file
  notifications (`notify` setting), `schedule` (Task Scheduler / cron), `report --html`, `debug-bundle`,
  Dockerfile, CI on Python 3.11–3.14.
- **Safety:** prompt-injection hardening for the LLM crawler, sanitised element text, validated model decisions,
  SSRF guard, decompression-bomb and size guards.

### Fixed
- Survey/tutorial detection never matched (the regex contained literal backspace bytes instead of `\b`).
- `learn.featurize` gave different features for a dict and the equivalent `Document`.
- Zip-bomb guard test counted the fixture's own write calls.

## 0.1.0

Initial collector: 5 paper APIs, 20 institute/lab sites with a layout-aware browser agent, one-time logins,
ranking, layered compressed store with routed search, export.
