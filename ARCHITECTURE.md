# Architecture

```
            +-------------------+      +-------------------+
 sources -> | collector.py      | ---> | ranker.py         |
 (papers.py | fetch (threads),  |      | score + tier,     |
  + sites/  | date filter       |      | cache, budget     |
  browser)  +---------+---------+      +---------+---------+
                      |                          |
                      v                          v
              +-------+--------------------------+-------+
              | storage.py  LayeredStore (SQLite blocks) |
              | normalize -> dedupe (id/sha/title) ->    |
              | quality + lang -> zstd body + FTS5       |
              +-------------------+----------------------+
                                  | iter_docs / get_text
                                  v
                    corpus.py  build_corpus
        clean -> filter (score, license, lang, quality) -> MinHash/LSH dedup
        -> split by document -> chunk -> train/val(/test).jsonl + card + manifest
```

## Modules

| Module | Role |
|---|---|
| `net.py` | polite HTTP: per-host rate limit (thread-safe), robots + crawl-delay, retries with jitter, circuit breaker, on-disk cache |
| `papers.py` | 11 API sources + `enrich` (arXiv license, Unpaywall PDF, Europe PMC full text) + `SOURCE_INFO` |
| `browser.py`, `crawlutil.py`, `sites.py` | Playwright crawler: priority frontier, sitemaps, feeds, checkpoints, decision cache, user sites (`sites.toml`) |
| `extract.py` | PDF, HTML (markdown-ish), DOCX/PPTX/IPYNB, subtitles, language detection, boilerplate/reference stripping |
| `ranker.py`, `quality.py` | heuristic and Claude ranking with cache and call budget; text quality score |
| `storage.py`, `normalize.py` | layered store, migrations, merge-on-duplicate, maintenance (verify/compact/backup/prune), run + topic history, lock |
| `collector.py` | the collect workflow shared by `collect` and `update` |
| `corpus.py` | the training-corpus pipeline |
| `cli.py`, `cmds/` | commands; `cmds/*.py` self-register through `register(sub)` |

## Data directory (`INFOCOLLECTOR_HOME`, default `./data`)

```
store/router.sqlite   gate: block profiles, seen keys, failed URLs, checkpoints, topics, runs
store/layers/<layer>/<topic>.sqlite
cache/http/           HTTP cache      cache/rank.sqlite  ranker cache     cache/decisions.sqlite
profiles/<site>/      browser logins  config.toml        settings         sites.toml  extra sites
```

## Design rules

* Light: stdlib first; numpy/tiktoken/langdetect are optional extras, never required.
* Safe by default: robots.txt, rate limits, `--dry-run`, destructive store commands need `--apply`.
* Additive interfaces: `LayeredStore.iter_docs` and `build_corpus` only gain optional arguments.
* Everything offline-testable: `pytest` never touches the network or a real browser.
