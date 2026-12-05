import importlib
import json
import random

import pytest

from infocollector import corpus

STOP = "the of and to in a is that for it as with was on are by this be or from at an which we can".split()
CONTENT = ("agent policy planning reward model world latent state action learning gradient network layer "
           "attention memory search tree value function training data loss optimizer benchmark "
           "evaluation robot vision language reasoning symbolic theorem proof graph kernel sample "
           "distribution entropy inference prior posterior variance bias scaling compute").split()


def make_text(seed: int, n_words: int = 400) -> str:
    rng = random.Random(seed)
    words = [rng.choice(STOP) if rng.random() < 0.45 else rng.choice(CONTENT) for _ in range(n_words)]
    sents = []
    for i in range(0, len(words), 12):
        s = " ".join(words[i:i + 12])
        sents.append(s[0].upper() + s[1:] + ".")
    return " ".join(sents)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("INFOCOLLECTOR_HOME", str(tmp_path / "home"))
    from infocollector import config, storage

    importlib.reload(config)
    importlib.reload(storage)
    from infocollector.models import Document

    st = storage.LayeredStore()

    def add(i, text=None, **kw):
        kw.setdefault("license", "CC BY 4.0")
        kw.setdefault("score", 7.0)
        kw.setdefault("tier", "fundamental")
        d = Document(url=f"https://example.org/doc/{i}", title=f"Doc {i}", source="arxiv",
                     text=text if text is not None else make_text(i), **kw)
        assert st.add(d, "agi")

    return add


def read(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]


# ---------------------------------------------------------------- cleaning

def test_clean_text_fixes_pdf_artifacts():
    pages = ["Journal of Imaginary Results 2024\nThe e\ufb03cient ﬁnder uses informa-\ntion about\n"
             "the world   and   more\ntext here.\n1\nPage 1 of 4\n"]
    for n in range(2, 5):
        pages.append(f"Journal of Imaginary Results {2023 + n}\nUnique body line number {n} goes here.\n"
                     f"{n}\nPage {n} of 4\n")
    out = corpus.clean_text("\n".join(pages))
    assert "Journal of Imaginary Results" not in out
    assert "ﬁ" not in out and "\ufb03" not in out
    assert "efficient finder" in out
    assert "information about the world and more text here." in out
    assert "Page 3" not in out
    assert "  " not in out
    assert "\n1\n" not in f"\n{out}\n"


def test_clean_keeps_paragraph_breaks():
    out = corpus.clean_text("First paragraph ends here.\n\n\n\nSecond one.")
    assert out == "First paragraph ends here.\n\nSecond one."


def test_english_heuristic():
    assert corpus.is_english(make_text(1))
    assert not corpus.is_english("Это просто длинный русский текст без английских слов. " * 50)
    assert not corpus.is_english("el perro corre por la casa y los niños juegan con una pelota roja " * 40)


# ---------------------------------------------------------------- licenses

@pytest.mark.parametrize("raw,want", [
    ("cc-by", "cc-by"),
    ("CC BY 4.0", "cc-by"),
    ("http://creativecommons.org/licenses/by/4.0/", "cc-by"),
    ("https://creativecommons.org/licenses/by-sa/3.0", "cc-by-sa"),
    ("CC BY-NC-SA 4.0", "cc-by-nc-sa"),
    ("cc_by_nc", "cc-by-nc"),
    ("CC-BY-ND", "cc-by-nd"),
    ("CC0 1.0", "cc0"),
    ("http://creativecommons.org/publicdomain/zero/1.0/", "cc0"),
    ("Public Domain", "public-domain"),
    ("", "unknown"),
    (None, "unknown"),
    ("arXiv non-exclusive license", "unknown"),
])
def test_normalize_license(raw, want):
    assert corpus.normalize_license(raw) == want


def test_license_presets():
    assert corpus.resolve_licenses(None) is None
    assert corpus.resolve_licenses("commercial-ok") == {"cc-by", "cc-by-sa", "cc0", "public-domain"}
    any_open = corpus.resolve_licenses("any-open")
    assert {"cc-by-nc", "cc-by-nc-sa"} <= any_open and "cc-by-nd" not in any_open
    assert corpus.resolve_licenses("CC BY 4.0,cc0") == {"cc-by", "cc0"}


def test_license_filter_in_pipeline(store, tmp_path):
    store(1, license="CC BY 4.0")
    store(2, license="CC BY-NC 4.0")
    store(3, license="")
    out = tmp_path / "out"
    corpus.build_corpus(out, licenses="commercial-ok", val_fraction=0)
    assert {r["doc_url"] for r in read(out / "train.jsonl")} == {"https://example.org/doc/1"}
    corpus.build_corpus(out, licenses="any-open", val_fraction=0)
    assert len({r["doc_url"] for r in read(out / "train.jsonl")}) == 2
    corpus.build_corpus(out, licenses=None, val_fraction=0)
    assert len({r["doc_url"] for r in read(out / "train.jsonl")}) == 3


# ---------------------------------------------------------------- dedup & filters

def test_dedupe_keeps_higher_score():
    base = make_text(5, 500)
    words = base.split()
    words[100] = "zebra"
    words[300] = "giraffe"
    docs = [
        dict(url="a", text=base, score=6.0),
        dict(url="b", text=" ".join(words), score=9.0),
        dict(url="c", text=make_text(6, 500), score=5.0),
    ]
    kept, dropped = corpus.dedupe(docs)
    assert dropped == 1
    assert {d["url"] for d in kept} == {"b", "c"}


def test_pipeline_filters(store, tmp_path):
    store(1, score=9.0)
    store(2, score=2.0)                       # below min score
    store(3, text="too short to keep " * 5)   # under 200 words
    store(4, text="Это русский текст про агентов и обучение. " * 60)  # non-English
    base = make_text(5, 500).split()
    store(5, text=" ".join(base), score=6.0)
    base[250] = "zebra"
    store(6, text=" ".join(base), score=8.0)   # near-dup of 5, higher score
    out = tmp_path / "out"
    res = corpus.build_corpus(out, val_fraction=0)
    urls = {r["doc_url"] for r in read(out / "train.jsonl")}
    assert urls == {"https://example.org/doc/1", "https://example.org/doc/6"}
    assert res["dropped"]["near_duplicate"] == 1
    assert res["dropped"]["low_score"] == 1
    assert res["dropped"]["too_short"] == 1
    assert res["dropped"]["non_english"] == 1


# ---------------------------------------------------------------- chunking

def test_chunk_sizes_and_overlap():
    text = make_text(11, 3000)
    chunk_tokens, overlap = 260, 52   # 200 words, 40 words overlap
    chunks = corpus.chunk_text(text, chunk_tokens, overlap)
    assert len(chunks) > 5
    for c in chunks:
        assert corpus.est_tokens(c) <= chunk_tokens
    for c in chunks[:-1]:
        assert corpus.est_tokens(c) >= chunk_tokens * 0.5   # reasonably full
    for prev, nxt in zip(chunks, chunks[1:]):
        shared = [n for n in range(1, 41) if prev.split()[-n:] == nxt.split()[:n]]
        assert shared, "consecutive chunks should overlap"
        assert max(shared) <= 40 and max(shared) >= 12
    # sentence boundaries respected: every chunk ends at a full stop
    assert all(c.rstrip().endswith(".") for c in chunks)
    # nothing lost
    assert set(" ".join(chunks).split()) == set(text.split())
    assert chunks[0].split()[:5] == text.split()[:5] and chunks[-1].split()[-5:] == text.split()[-5:]


def test_chunk_short_text_single_chunk_and_hard_split():
    assert corpus.chunk_text("One short doc.", 1024, 128) == ["One short doc."]
    long_sentence = " ".join(["word"] * 1000)  # no punctuation
    chunks = corpus.chunk_text(long_sentence, 130, 26)
    assert len(chunks) > 1 and all(len(c.split()) <= 100 for c in chunks)


# ---------------------------------------------------------------- split & outputs

def test_train_val_no_leakage_and_outputs(store, tmp_path):
    for i in range(30):
        store(i, text=make_text(i, 900))
    kwargs = dict(chunk_tokens=300, overlap=40, val_fraction=0.2, seed=3)
    out = tmp_path / "out"
    res = corpus.build_corpus(out, **kwargs)

    train, val = read(out / "train.jsonl"), read(out / "val.jsonl")
    tu, vu = {r["doc_url"] for r in train}, {r["doc_url"] for r in val}
    assert tu and vu and not (tu & vu)
    assert len(tu) + len(vu) == 30 and len(vu) == 6
    assert res["train_chunks"] == len(train) and res["val_chunks"] == len(val)

    row = train[0]
    assert set(row) == {"text", "doc_url", "title", "source", "kind", "tier", "score", "license", "chunk_index"}
    assert row["license"] == "cc-by"
    by_doc = {}
    for r in train + val:
        by_doc.setdefault(r["doc_url"], []).append(r["chunk_index"])
    assert all(v == list(range(len(v))) for v in by_doc.values())

    card = (out / "dataset_card.md").read_text(encoding="utf-8")
    for needle in ("By source", "By kind", "By tier", "By license", "arxiv", "cc-by", "Minimum score", "est. tokens"):
        assert needle in card

    # deterministic for a given seed, different for another
    out2 = tmp_path / "out2"
    corpus.build_corpus(out2, **kwargs)
    assert (out2 / "train.jsonl").read_bytes() == (out / "train.jsonl").read_bytes()
    out3 = tmp_path / "out3"
    corpus.build_corpus(out3, **{**kwargs, "seed": 4})
    assert {r["doc_url"] for r in read(out3 / "val.jsonl")} != vu


# ---------------------------------------------------------------- v2 smoke

def test_build_corpus_writes_manifest_and_keeps_defaults(store, tmp_path):
    for i in range(3):
        store(i)
    out = tmp_path / "out"
    res = corpus.build_corpus(out, val_fraction=0)
    assert (out / "train.jsonl").exists() and (out / "val.jsonl").exists() and not (out / "test.jsonl").exists()
    assert json.loads((out / "manifest.json").read_text(encoding="utf-8"))["counts"]["docs"] == 3
    assert res["manifest"].endswith("manifest.json")


def test_chunk_text_count_param_and_empty():
    assert corpus.chunk_text("") == []
    assert corpus.chunk_text("Some words here.", 1024, 128, count=lambda t: len(t.split())) == ["Some words here."]
