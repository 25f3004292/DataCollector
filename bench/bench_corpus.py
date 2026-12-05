"""Benchmark the corpus pipeline on synthetic documents in a temporary store.

    python bench/bench_corpus.py --docs 300 [--words 600]
"""

from __future__ import annotations

import argparse
import importlib
import os
import random
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

VOCAB = ("agent policy planning reward model world latent state action learning gradient network layer attention "
         "memory search tree value function training data loss optimizer benchmark evaluation robot vision "
         "language reasoning symbolic theorem proof graph kernel sample distribution entropy inference prior "
         "the of and to in a is that for it as with was on are by this be or from at an which we can").split()


def make_text(seed: int, n_words: int) -> str:
    rng = random.Random(seed)
    words = [rng.choice(VOCAB) for _ in range(n_words)]
    sents = [" ".join(words[i:i + 12]) for i in range(0, n_words, 12)]
    return " ".join(s.capitalize() + "." for s in sents)


def timed(label: str, fn, n: int) -> None:
    t = time.perf_counter()
    fn()
    dt = time.perf_counter() - t
    print(f"{label:<12} {n / dt:>10.1f} docs/s   ({dt:.2f}s for {n})")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=300)
    ap.add_argument("--words", type=int, default=600)
    ap.add_argument("--fast-minhash", action="store_true", help="also time the numpy MinHash")
    a = ap.parse_args(argv)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["INFOCOLLECTOR_HOME"] = str(Path(tmp) / "home")
        from infocollector import config, corpus, storage

        importlib.reload(config)
        importlib.reload(storage)
        from infocollector.models import Document

        st = storage.LayeredStore()
        for i in range(a.docs):
            st.add(Document(url=f"https://example.org/{i}", title=f"Doc {i}", source="arxiv", license="CC BY 4.0",
                            score=7.0, tier="fundamental", text=make_text(i, a.words)), "agi")
        texts = [make_text(i, a.words) for i in range(a.docs)]
        cleaned: list[str] = []

        timed("clean", lambda: cleaned.extend(corpus.clean_text(t) for t in texts), a.docs)
        timed("minhash", lambda: [corpus.minhash(t) for t in cleaned], a.docs)
        if a.fast_minhash:
            timed("minhash-np", lambda: [corpus.minhash(t, fast=True) for t in cleaned], a.docs)
        timed("chunk", lambda: [corpus.chunk_text(t) for t in cleaned], a.docs)
        timed("end-to-end", lambda: corpus.build_corpus(Path(tmp) / "out", val_fraction=0.02), a.docs)


if __name__ == "__main__":
    main()
