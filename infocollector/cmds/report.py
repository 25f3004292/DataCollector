"""`report`: what is in the store and where it is thin, with query suggestions for the thin spots."""

from __future__ import annotations

import json
from collections import Counter

from .. import storage

THIN_BLOCK_DOCS = 5


def analyze(store) -> dict:
    kinds, years, unknown_lic, total = Counter(), Counter(), 0, 0
    for d in store.iter_docs():
        total += 1
        kinds[d["kind"] or "-"] += 1
        if (d["published"] or "")[:4].isdigit():
            years[d["published"][:4]] += 1
        if not (d["license"] or "").strip():
            unknown_lic += 1
    blocks = store.router.execute("SELECT id, layer, topic, docs FROM blocks ORDER BY docs").fetchall()
    thin, suggestions = [], []
    for bid, layer, topic, n in blocks:
        if n >= THIN_BLOCK_DOCS:
            continue
        thin.append(dict(layer=layer, topic=topic, docs=n))
        words = set(topic.replace("-", " ").split())
        rows = store.router.execute(
            "SELECT term FROM block_terms WHERE block_id=? ORDER BY tf DESC LIMIT 12", (bid,)).fetchall()
        extra = [t for (t,) in rows if t not in words and not any(t in w or w in t for w in words)][:3]
        suggestions += [f"{topic.replace('-', ' ')} {t}" for t in extra]
        suggestions += [f"{topic.replace('-', ' ')} survey", f"{topic.replace('-', ' ')} lecture notes"]
    gaps = []
    if total and not kinds.get("lecture-notes") and not kinds.get("course"):
        gaps.append("no course material or lecture notes: try `collect --sites mit-ocw,stanford-see ...`")
    if total and years:
        newest = max(years)
        gaps.append(f"newest document year is {newest}") if int(newest) < _this_year() - 1 else None
    if total and unknown_lic / total > 0.5:
        gaps.append(f"{unknown_lic / total:.0%} of docs have no license: use `collect --enrich` and "
                    "`licenses` to audit before a commercial build")
    return dict(total=total, kinds=dict(kinds), years=dict(sorted(years.items())), thin_blocks=thin,
                gaps=[g for g in gaps if g], suggested_queries=list(dict.fromkeys(suggestions))[:15])


def _this_year() -> int:
    from datetime import date

    return date.today().year


_CSS = """
:root{color-scheme:light dark;--fg:#1d1d1f;--muted:#6b6b70;--bg:#fbfbfa;--card:#fff;--line:#e4e4e0;--bar:#3a6ea5}
@media (prefers-color-scheme:dark){:root{--fg:#ececec;--muted:#9a9aa0;--bg:#151517;--card:#1e1e21;--line:#2e2e33;--bar:#6fa0d8}}
body{font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--fg);margin:0}
main{max-width:980px;margin:0 auto;padding:32px 20px}h1{font-size:24px;margin:0 0 4px}
.sub{color:var(--muted);margin-bottom:24px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px}
.card h2{font-size:14px;margin:0 0 10px;color:var(--muted);font-weight:600;text-transform:uppercase;letter-spacing:.04em}
.kpis{display:flex;gap:28px;flex-wrap:wrap;margin-bottom:20px}.kpi b{display:block;font-size:26px;font-variant-numeric:tabular-nums}
.kpi span{color:var(--muted);font-size:13px}table{width:100%;border-collapse:collapse;font-size:13.5px}
td{padding:3px 0;vertical-align:middle}td.n{text-align:right;width:56px;font-variant-numeric:tabular-nums;color:var(--muted)}
.bar{height:8px;background:var(--bar);border-radius:4px;min-width:2px}td.b{width:45%;padding-left:10px}
ul{margin:0;padding-left:18px}code{font:12.5px ui-monospace,Consolas,monospace}
"""


def _bars(data: dict) -> str:
    import html

    if not data:
        return "<p class=sub>none</p>"
    rows, top = sorted(data.items(), key=lambda kv: -kv[1])[:12], max(data.values()) or 1
    return "<table>" + "".join(
        f"<tr><td>{html.escape(str(k) or '-')}</td><td class=n>{v}</td>"
        f"<td class=b><div class=bar style='width:{100 * v / top:.1f}%'></div></td></tr>" for k, v in rows) + "</table>"


def render_html(s: dict, r: dict) -> str:
    import html
    from datetime import datetime

    raw, comp = s.get("raw_text_bytes", 0), s.get("compressed_text_bytes", 0)
    kpis = [("documents", f"{s['total_docs']:,}"), ("blocks", len(s["blocks"])),
            ("text", f"{raw / 1e6:.1f} MB"), ("compression", f"{raw / comp:.1f}x" if comp else "-")]
    cards = [("Sources", _bars(s.get("by_source", {}))), ("Kinds", _bars(r["kinds"])),
             ("Tiers", _bars(s.get("by_tier", {}))), ("Licenses", _bars(s.get("by_license", {}))),
             ("Years", _bars(dict(list(r["years"].items())[-12:]))),
             ("Layers / blocks", _bars({f"{b['layer']}/{b['topic']}": b["docs"] for b in s["blocks"]}))]
    gaps = "".join(f"<li>{html.escape(g)}</li>" for g in r["gaps"]) or "<li>none</li>"
    sugg = "".join(f"<li><code>infocollector collect \"{html.escape(q)}\"</code></li>" for q in r["suggested_queries"])
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>infocollector report</title><style>{_CSS}</style></head><body><main>"
            f"<h1>Knowledge store report</h1><div class=sub>Generated {datetime.now():%Y-%m-%d %H:%M}</div>"
            "<div class=kpis>" + "".join(f"<div class=kpi><b>{v}</b><span>{k}</span></div>" for k, v in kpis) + "</div>"
            "<div class=grid>" + "".join(f"<section class=card><h2>{t}</h2>{b}</section>" for t, b in cards)
            + f"<section class=card><h2>Gaps</h2><ul>{gaps}</ul></section>"
            + (f"<section class=card><h2>Suggested next queries</h2><ul>{sugg}</ul></section>" if sugg else "")
            + "</div></main></body></html>")


def run(a):
    store = storage.LayeredStore()
    s, r = store.stats(), analyze(store)
    if getattr(a, "html", None):
        from pathlib import Path

        Path(a.html).write_text(render_html(s, r), encoding="utf-8")
        print(f"Wrote {a.html}")
        return
    if a.json:
        print(json.dumps(dict(stats=s, **r), indent=2))
        return
    print(f"Store: {s['total_docs']} docs in {len(s['blocks'])} blocks, "
          f"{s['raw_text_bytes'] / 1e6:.2f} MB text\n")
    for key, label in (("by_source", "Source"), ("kinds", "Kind"), ("by_tier", "Tier"), ("by_license", "License"),
                       ("by_lang", "Language")):
        data = s.get(key) if key != "kinds" else r["kinds"]
        if data:
            print(f"{label:9}" + "  ".join(f"{k or '-'}={v}" for k, v in sorted(data.items(), key=lambda kv: -kv[1])))
    if r["years"]:
        print("Years    " + "  ".join(f"{y}={n}" for y, n in list(r["years"].items())[-8:]))
    if r["thin_blocks"]:
        print(f"\nThin blocks (< {THIN_BLOCK_DOCS} docs):")
        for b in r["thin_blocks"][:15]:
            print(f"  {b['layer']}/{b['topic']}: {b['docs']}")
    for g in r["gaps"]:
        print(f"\n! {g}")
    if r["suggested_queries"]:
        print("\nSuggested next queries:")
        for q in r["suggested_queries"]:
            print(f'  infocollector collect "{q}"')


def register(sub):
    s = sub.add_parser("report", help="summarise the store, show thin areas and suggest queries")
    s.add_argument("--json", action="store_true")
    s.add_argument("--html", metavar="FILE", help="write a self-contained HTML report to FILE")
    s.set_defaults(fn=run)
