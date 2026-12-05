"""Operations commands: `schedule` (181), `export-hf` (188), `debug-bundle` (198)."""

from __future__ import annotations

import json
import platform
import shlex
import subprocess
import sys
import time
import zipfile
from pathlib import Path

TASK_NAME = "infocollector-update"


# ------------------------------------------------------------------ schedule

def schedule_command(home: Path, extra: str = "") -> list[str]:
    cmd = [sys.executable, "-m", "infocollector.cli", "--home", str(home), "-q", "update"]
    return cmd + (shlex.split(extra) if extra else [])


def cron_line(cmd: list[str], at: str, every: str) -> str:
    hh, mm = (at.split(":") + ["0"])[:2]
    dow = "1" if every == "weekly" else "*"
    return f"{int(mm)} {int(hh)} * * {dow} {' '.join(shlex.quote(c) for c in cmd)}"


def schtasks_args(cmd: list[str], at: str, every: str) -> list[str]:
    tr = subprocess.list2cmdline(cmd)
    sc = ["/SC", "WEEKLY", "/D", "MON"] if every == "weekly" else ["/SC", "DAILY"]
    return ["schtasks", "/Create", "/F", "/TN", TASK_NAME, "/TR", tr, *sc, "/ST", at]


def cmd_schedule(a):
    from .. import config

    cmd = schedule_command(config.HOME, a.args or "")
    windows = platform.system() == "Windows"
    if a.remove:
        if not windows:
            print("Remove the infocollector line from `crontab -e`.")
            return 0
        r = subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME], capture_output=True, text=True)
        print(r.stdout.strip() or r.stderr.strip())
        return r.returncode
    if windows:
        args = schtasks_args(cmd, a.at, a.every)
        if not a.install:
            print("This would create a Windows scheduled task that runs `infocollector update` "
                  f"{a.every} at {a.at}:\n\n  {subprocess.list2cmdline(args)}\n\nRe-run with --install to create it.")
            return 0
        r = subprocess.run(args, capture_output=True, text=True)
        print(r.stdout.strip() or r.stderr.strip())
        return r.returncode
    line = cron_line(cmd, a.at, a.every)
    print("Add this line with `crontab -e`:\n\n  " + line)
    return 0


# ------------------------------------------------------------------ export-hf

def _hf_card(manifest: dict, counts: dict[str, int], name: str) -> str:
    lic = manifest.get("licenses") or manifest.get("params", {}).get("licenses") or "mixed"
    yaml = ["---", f"pretty_name: {json.dumps(name)}", "language:", "- en",
            f"license: {'other' if not isinstance(lic, str) or ',' in lic else lic}",
            "task_categories:", "- text-generation", "configs:", "- config_name: default", "  data_files:"]
    for split in counts:
        yaml += [f"  - split: {'validation' if split == 'val' else split}", f"    path: data/{split}-*.jsonl"]
    yaml.append("---")
    return "\n".join(yaml) + "\n"


def export_hf(corpus_dir, out_dir, name: str = "infocollector-corpus", shard_rows: int = 50_000) -> dict:
    """Re-lay a built corpus as a Hugging Face `datasets` folder: data/<split>-NNNNN.jsonl + README.md."""
    from ..corpus import iter_rows

    src, out = Path(corpus_dir), Path(out_dir)
    if not any(src.glob("*.jsonl*")) and not (src / "manifest.json").exists():
        raise FileNotFoundError(f"{src} does not look like a build-corpus output folder")
    (out / "data").mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    for split in ("train", "val", "test"):
        n, shard, f = 0, 0, None
        for row in iter_rows(src, split):
            if f is None or (n and n % shard_rows == 0):
                if f:
                    f.close()
                    shard += 1
                f = (out / "data" / f"{split}-{shard:05d}.jsonl").open("w", encoding="utf-8", newline="\n")
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
        if f:
            f.close()
        if n:
            counts[split] = n
    manifest = {}
    if (src / "manifest.json").exists():
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    card = _hf_card(manifest, counts, name)
    body = (src / "dataset_card.md").read_text(encoding="utf-8") if (src / "dataset_card.md").exists() else ""
    (out / "README.md").write_text(card + "\n" + (body or f"# {name}\n"), encoding="utf-8", newline="\n")
    if manifest:
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    return counts


def cmd_export_hf(a):
    counts = export_hf(a.corpus_dir, a.out_dir, a.name, a.shard_rows)
    print(f"Wrote Hugging Face dataset folder {a.out_dir}: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    print("Upload later with:  huggingface-cli upload <user>/<name> " + a.out_dir + " --repo-type dataset")


# ------------------------------------------------------------------ debug-bundle

def debug_bundle(dest) -> Path:
    """Zip of environment facts for bug reports. Contains NO documents, NO browser profiles (cookies), and
    every text file is passed through the secret redactor."""
    from .. import config, health, log
    from ..storage import LayeredStore

    dest = Path(dest)
    info: dict = {"python": sys.version, "platform": platform.platform(), "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        from importlib.metadata import version

        for pkg in ("infocollector", "anthropic", "playwright", "httpx", "pypdf", "pydantic"):
            try:
                info[pkg] = version(pkg)
            except Exception:
                info[pkg] = "not installed"
    except Exception:
        pass
    cfg = {k: config.get(k) for k in ("delay", "model", "http_cache_ttl_hours", "max_pdf_pages", "source_timeout",
                                      "log_json", "index_body")}
    cfg["proxy_set"] = bool(config.get("proxy"))
    cfg["notify_set"] = bool(config.get("notify"))
    files: dict[str, str] = {"environment.json": json.dumps(info, indent=2), "config.json": json.dumps(cfg, indent=2)}
    try:
        st = LayeredStore()
        s = st.stats()
        files["store_stats.json"] = json.dumps({k: v for k, v in s.items() if k != "blocks"} | {
            "blocks": len(s.get("blocks", []))}, indent=2, default=str)
        files["store_verify.txt"] = "\n".join(st.verify()) or "ok"
        files["runs.json"] = json.dumps(st.list_runs(20), indent=2, default=str)
    except Exception as e:
        files["store_error.txt"] = f"{type(e).__name__}: {e}"
    try:
        files["health.json"] = json.dumps(health.stats(), indent=2, default=str)
    except Exception:
        pass
    logf = config.HOME / "logs" / "infocollector.log"
    if logf.exists():
        files["log_tail.jsonl"] = "\n".join(logf.read_text(encoding="utf-8", errors="replace").splitlines()[-500:])
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, log.redact(text))
    return dest


def cmd_debug_bundle(a):
    p = debug_bundle(a.out)
    print(f"Wrote {p} (no documents, no cookies; secrets redacted). Review it before sharing.")


def register(sub) -> None:
    s = sub.add_parser("schedule", help="run `update` automatically (Windows Task Scheduler / cron)")
    s.add_argument("--at", default="03:00", help="time of day HH:MM (default 03:00)")
    s.add_argument("--every", choices=["daily", "weekly"], default="daily")
    s.add_argument("--args", help="extra arguments for `update`, quoted")
    s.add_argument("--install", action="store_true", help="actually create the scheduled task (Windows)")
    s.add_argument("--remove", action="store_true", help="delete the scheduled task")
    s.set_defaults(fn=cmd_schedule)

    s = sub.add_parser("export-hf", help="turn a build-corpus folder into a Hugging Face dataset folder")
    s.add_argument("corpus_dir")
    s.add_argument("out_dir")
    s.add_argument("--name", default="infocollector-corpus")
    s.add_argument("--shard-rows", type=int, default=50_000)
    s.set_defaults(fn=cmd_export_hf)

    s = sub.add_parser("debug-bundle", help="zip of environment/store/health facts for bug reports (redacted)")
    s.add_argument("out", nargs="?", default="infocollector-debug.zip")
    s.set_defaults(fn=cmd_debug_bundle)
