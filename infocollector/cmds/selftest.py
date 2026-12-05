"""`selftest`: offline end-to-end smoke test (temp data dir, synthetic docs, no network, no LLM).

Runs in a child process because the data directory is fixed at import time via INFOCOLLECTOR_HOME.
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

_STOP = "the of and to in a is that for it as with was on are by this be or from at an which we can".split()
_WORDS = ("agent policy planning reward model world latent state action learning gradient network layer attention "
          "memory search tree value function training data loss optimizer benchmark evaluation robot vision "
          "language reasoning theorem proof graph kernel sample distribution entropy inference prior").split()


def _text(seed: int, n: int = 450) -> str:
    rng = random.Random(seed)
    w = [rng.choice(_STOP) if rng.random() < 0.45 else rng.choice(_WORDS) for _ in range(n)]
    return " ".join((" ".join(w[i:i + 12])).capitalize() + "." for i in range(0, n, 12))


def _child() -> int:
    from infocollector import corpus
    from infocollector.models import Document
    from infocollector.storage import LayeredStore

    store = LayeredStore()
    for i in range(12):
        lic = "CC BY 4.0" if i % 3 else "CC BY-NC 4.0"
        store.add(Document(url=f"https://example.org/p/{i}", title=f"Synthetic paper {i} on agents and planning",
                           source="arxiv", text=_text(i), license=lic, score=7.0, tier="fundamental",
                           published="2024-01-01"), "agents")
    assert store.verify() == [], store.verify()
    out = Path(os.environ["INFOCOLLECTOR_HOME"]) / "corpus"
    res = corpus.build_corpus(out, licenses="commercial-ok", val_fraction=0.2)
    for name in ("train.jsonl", "val.jsonl", "dataset_card.md", "manifest.json"):
        assert (out / name).exists(), f"missing {name}"
    assert res["docs"] == 8 and res["train_chunks"] > 0 and res["val_chunks"] > 0, res
    train = {json.loads(l)["doc_url"] for l in (out / "train.jsonl").read_text(encoding="utf-8").splitlines()}
    val = {json.loads(l)["doc_url"] for l in (out / "val.jsonl").read_text(encoding="utf-8").splitlines()}
    assert not train & val, "train/val leakage"
    assert corpus.normalize_license("http://creativecommons.org/licenses/by/4.0/") == "cc-by"
    print(f"selftest ok: {res['docs']} docs -> {res['train_chunks']} train / {res['val_chunks']} val chunks")
    return 0


def run(a):
    if a.child:
        return _child()
    with tempfile.TemporaryDirectory(prefix="infocollector-selftest-") as tmp:
        env = dict(os.environ, INFOCOLLECTOR_HOME=tmp, INFOCOLLECTOR_NO_LLM="1", INFOCOLLECTOR_NO_CACHE="1")
        r = subprocess.run([sys.executable, "-m", "infocollector.cli", "selftest", "--child"], env=env)
        print("SELFTEST PASSED" if r.returncode == 0 else "SELFTEST FAILED")
        return r.returncode


def register(sub):
    s = sub.add_parser("selftest", help="offline end-to-end smoke test of store + corpus pipeline")
    s.add_argument("--child", action="store_true", help=argparse_suppress())
    s.set_defaults(fn=run)


def argparse_suppress():
    import argparse

    return argparse.SUPPRESS
