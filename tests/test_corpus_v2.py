import gzip
import importlib
import json
import random

import pytest
from test_corpus import make_text, read  # noqa: F401  (same helpers as the v1 tests)

from infocollector import corpus
from infocollector.cmds import corpus_cmds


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
        kw.setdefault("source", "arxiv")
        d = Document(url=f"https://example.org/doc/{i}", title=f"Doc {i}",
                     text=text if text is not None else make_text(i, 500), **kw)
        assert st.add(d, "agi")

    return add


def urls(path):
    return {r["doc_url"] for r in read(path)}


def build(tmp_path, name="out", **kw):
    out = tmp_path / name
    kw.setdefault("val_fraction", 0)
    res = corpus.build_corpus(out, **kw)
    return out, res


# ---------------------------------------------------------------- 51 memory

def test_text_is_reread_lazily(store, tmp_path, monkeypatch):
    for i in range(6):
        store(i)
    from infocollector import storage

    calls = []
    orig = storage.LayeredStore.get_text
    monkeypatch.setattr(storage.LayeredStore, "get_text", lambda s, b, i: calls.append(i) or orig(s, b, i))
    out, res = build(tmp_path)
    assert len(calls) == res["docs"] == 6
    assert len(read(out / "train.jsonl")) >= 6


# ---------------------------------------------------------------- filters

def test_min_quality(store, tmp_path, monkeypatch):
    for i in range(3):
        store(i)
    from infocollector import storage

    orig = storage.LayeredStore.iter_docs

    def with_quality(self, *a, **k):
        for d in orig(self, *a, **k):
            d["quality"] = {"https://example.org/doc/0": 0.1, "https://example.org/doc/1": 0.9}.get(d["url"])
            yield d

    monkeypatch.setattr(storage.LayeredStore, "iter_docs", with_quality)
    out, res = build(tmp_path, min_quality=0.5)
    assert urls(out / "train.jsonl") == {"https://example.org/doc/1", "https://example.org/doc/2"}
    assert res["dropped"]["low_quality"] == 1


def test_strip_refs():
    body = make_text(1, 300) + "\n\nReferences\n\n[1] Smith. A paper. 2020.\n[2] Jones. Another. 2021."
    assert "Smith" not in corpus.strip_refs_text(body)
    assert "Smith" in body
    assert corpus.strip_refs_text("No refs here.") == "No refs here."


def test_strip_refs_pipeline(store, tmp_path):
    store(1, text=make_text(1, 400) + "\n\nReferences\n\n[1] Zzyzx. A paper. 2020.")
    out, _ = build(tmp_path, strip_refs=True)
    assert "Zzyzx" not in (out / "train.jsonl").read_text(encoding="utf-8")
    out, _ = build(tmp_path, "out2")
    assert "Zzyzx" in (out / "train.jsonl").read_text(encoding="utf-8")


# ---------------------------------------------------------------- PII

def test_scrub_pii():
    s = ("Mail bob.smith+x@example.co.uk or call +1 415 555 2671, (415) 555-2671, 415-555-2671. "
         "Server 192.168.1.10 and key sk-abcdefghijklmnopqrstuvwx, ghp_abcdefghijklmnopqrstuvwxyz0123, "
         "AKIAIOSFODNN7EXAMPLE, password = 'a1b2c3d4e5f6a7b8c9d0e1f2'.")
    out = corpus.scrub_pii(s)
    for needle in ("@example", "415", "192.168", "sk-abc", "ghp_", "AKIA", "a1b2c3"):
        assert needle not in out
    for tag in ("[EMAIL]", "[PHONE]", "[IP]", "[API_KEY]", "[SECRET]"):
        assert tag in out


def test_scrub_pii_leaves_normal_text():
    s = "In 2019-2020 we ran 1000 trials, version 1.2.3, pages 123-456, Table 3.14 shows 0.95 accuracy."
    assert corpus.scrub_pii(s) == s


def test_scrub_pii_pipeline_counts(store, tmp_path):
    store(1, text=make_text(1, 400) + " Contact alice@example.org now.")
    out, res = build(tmp_path, scrub_pii=True)
    text = (out / "train.jsonl").read_text(encoding="utf-8")
    assert "alice@example.org" not in text and "[EMAIL]" in text
    assert res["pii"]["email"] == 1
    assert "email 1" in (out / "dataset_card.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- repeated paragraphs

def test_drop_repeated_paragraphs(store, tmp_path):
    boiler = "Subscribe to our newsletter for updates."
    for i in range(6):
        store(i, text=make_text(i, 300) + "\n\n" + boiler + "\n\n" + make_text(i + 100, 100))
    out, res = build(tmp_path, drop_repeated_paragraphs=True)
    assert "newsletter" not in (out / "train.jsonl").read_text(encoding="utf-8")
    assert res["paragraphs_removed"] == 6
    out, _ = build(tmp_path, "out2")
    assert "newsletter" in (out / "train.jsonl").read_text(encoding="utf-8")


# ---------------------------------------------------------------- decontamination

def test_decontaminate(store, tmp_path):
    text = make_text(1, 900)
    store(1, text=text)
    victim = " ".join(text.split()[100:130])
    ev = tmp_path / "eval.jsonl"
    ev.write_text(json.dumps({"text": victim}) + "\n", encoding="utf-8")
    base, _ = build(tmp_path, "base", chunk_tokens=300, overlap=0)
    out, res = build(tmp_path, chunk_tokens=300, overlap=0, decontaminate_paths=[str(ev)])
    assert 0 < res["chunks_decontaminated"] < len(read(base / "train.jsonl"))
    assert len(read(out / "train.jsonl")) == len(read(base / "train.jsonl")) - res["chunks_decontaminated"]
    idx = [r["chunk_index"] for r in read(out / "train.jsonl")]
    assert idx == list(range(len(idx)))


@pytest.mark.parametrize("name,content", [("a.txt", "line one\n{v}\n"), ("a.json", '["{v}"]')])
def test_eval_loader_formats(tmp_path, name, content):
    v = " ".join(f"w{i}" for i in range(20))
    p = tmp_path / name
    p.write_text(content.replace("{v}", v), encoding="utf-8")
    assert len(corpus.load_eval_shingles([p])) == 8


# ---------------------------------------------------------------- sharding / compression / manifest

def test_sharding_and_gzip(store, tmp_path):
    for i in range(8):
        store(i)
    out, res = build(tmp_path, shard_mb=0.01, compress="gzip", chunk_tokens=200, overlap=0, val_fraction=0.25)
    shards = sorted(p.name for p in out.glob("train-*.jsonl.gz"))
    assert len(shards) > 1 and shards[0] == "train-00000.jsonl.gz"
    assert list(out.glob("val-*.jsonl.gz"))
    rows = [r for _, r in corpus.iter_rows(out, "train")]
    assert len(rows) == res["train_chunks"]
    with gzip.open(out / shards[0], "rt", encoding="utf-8") as f:
        assert json.loads(f.readline())["doc_url"]


def test_zstd_falls_back_or_works(store, tmp_path):
    store(1)
    out, res = build(tmp_path, compress="zstd")
    assert list(out.glob("train.jsonl.*"))
    assert len(list(corpus.iter_rows(out, "train"))) == res["train_chunks"]


def test_manifest_deterministic_and_validates(store, tmp_path):
    for i in range(10):
        store(i)
    out, res = build(tmp_path, val_fraction=0.2, test_fraction=0.2, compress="gzip")
    out2, _ = build(tmp_path, "out2", val_fraction=0.2, test_fraction=0.2, compress="gzip")
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    m2 = json.loads((out2 / "manifest.json").read_text(encoding="utf-8"))
    assert res["manifest"] == str(out / "manifest.json")
    for x in (m, m2):
        x.pop("built_at")
    assert m == m2 or {k: v for k, v in m.items() if k != "config"} == {k: v for k, v in m2.items() if k != "config"}
    assert {f["split"] for f in m["files"]} >= {"train", "val", "test"}
    assert corpus_cmds.validate(out) == []
    # tamper
    p = out / [f["path"] for f in m["files"] if f["split"] == "train"][0]
    p.write_bytes(p.read_bytes() + b"x")
    assert any("sha256" in x for x in corpus_cmds.validate(out))


# ---------------------------------------------------------------- tokenizer

def test_tokenizer_fallback_and_count_param():
    with pytest.warns(UserWarning):
        count, _ = corpus._make_counter("nonsense")
    assert count is None
    text = make_text(2, 1500)
    chunks = corpus.chunk_text(text, 200, 20, count=lambda t: len(t.split()) * 2)
    assert all(len(c.split()) * 2 <= 200 for c in chunks)
    assert corpus.chunk_text(text, 200, 20) == corpus.chunk_text(text, 200, 20, count=None)


def test_tokenizer_option_runs(store, tmp_path):
    store(1)
    out, res = build(tmp_path, tokenizer="tiktoken")  # falls back with a warning if not installed
    assert res["tokens"] > 0


# ---------------------------------------------------------------- mixture

def test_max_source_share_and_weights(store, tmp_path):
    for i in range(9):
        store(i, source="arxiv", score=5 + i * 0.1)
    for i in range(9, 12):
        store(i, source="openalex")
    out, res = build(tmp_path, max_source_share=0.5)
    rows = read(out / "train.jsonl")
    arx = {r["doc_url"] for r in rows if r["source"] == "arxiv"}
    oa = {r["doc_url"] for r in rows if r["source"] == "openalex"}
    assert len(arx) == 3 and len(oa) == 3
    assert "https://example.org/doc/8" in arx  # highest scores kept
    out2, _ = build(tmp_path, "o2", max_source_share=0.5)
    assert urls(out / "train.jsonl") == urls(out2 / "train.jsonl")
    out3, _ = build(tmp_path, "o3", source_weights={"arxiv": 2, "openalex": 1})
    rows = read(out3 / "train.jsonl")
    assert len({r["doc_url"] for r in rows if r["source"] == "arxiv"}) == 6
    assert len({r["doc_url"] for r in rows if r["source"] == "openalex"}) == 3


# ---------------------------------------------------------------- splits

def test_stratified_and_test_split(store, tmp_path):
    for i in range(20):
        store(i, source="arxiv")
    for i in range(20, 24):
        store(i, source="openalex")
    out, _ = build(tmp_path, val_fraction=0.1, test_fraction=0.1, stratify=True)
    tr, va, te = (urls(out / f"{s}.jsonl") for s in ("train", "val", "test"))
    assert tr and va and te and not (tr & va) and not (tr & te) and not (va & te)
    assert len(tr | va | te) == 24
    src = {r["doc_url"]: r["source"] for r in read(out / "val.jsonl")}
    assert set(src.values()) == {"arxiv", "openalex"}
    out2, _ = build(tmp_path, "o2", val_fraction=0.1, test_fraction=0.1, stratify=True)
    assert (out / "val.jsonl").read_bytes() == (out2 / "val.jsonl").read_bytes()
    assert not (tmp_path / "base").exists()


def test_no_test_file_by_default(store, tmp_path):
    store(1)
    out, _ = build(tmp_path)
    assert not (out / "test.jsonl").exists()


# ---------------------------------------------------------------- attribution / extra fields / audit / card

def test_attribution_extra_fields_card(store, tmp_path):
    store(1, license="CC BY-SA 4.0")
    store(2, license="")
    out, _ = build(tmp_path, attribution=True, extra_fields=["doc_sha", "lang", "quality"], licenses=None)
    att = (out / "ATTRIBUTION.md").read_text(encoding="utf-8")
    assert "Doc 1" in att and "cc-by-sa" in att and "unknown" in att and "https://example.org/doc/2" in att
    row = read(out / "train.jsonl")[0]
    assert {"doc_sha", "lang", "quality"} <= set(row)
    card = (out / "dataset_card.md").read_text(encoding="utf-8")
    for needle in ("Chunk length", "Per-stage drops", "Languages", "Near-duplicate rate", "Average document length"):
        assert needle in card
    with pytest.raises(ValueError):
        corpus.build_corpus(tmp_path / "bad", extra_fields=["nope"])


def test_license_audit(store):
    store(1, license="CC BY 4.0")
    store(2, license="CC BY 4.0")
    store(3, license="weird thing")
    a = corpus.license_audit()
    assert a["total"] == 3 and a["counts"]["cc-by"] == 2 and a["counts"]["unknown"] == 1
    assert a["examples"]["unknown"][0]["raw_license"] == "weird thing"


def test_default_row_keys_unchanged(store, tmp_path):
    store(1)
    out, _ = build(tmp_path)
    assert set(read(out / "train.jsonl")[0]) == {"text", "doc_url", "title", "source", "kind", "tier", "score",
                                                 "license", "chunk_index"}


# ---------------------------------------------------------------- minhash

def test_minhash_deterministic():
    t = make_text(3, 300)
    assert corpus.minhash(t) == corpus.minhash(t)
    assert len(corpus.minhash(t)) == 128
    assert corpus.minhash(t) != corpus.minhash(make_text(4, 300))


def test_fast_minhash_numpy():
    pytest.importorskip("numpy")
    t = make_text(3, 300)
    assert corpus.minhash(t, fast=True) == corpus.minhash(t, fast=True)
    a, b = corpus.minhash(t, fast=True), corpus.minhash(t + " extra words", fast=True)
    assert sum(x == y for x, y in zip(a, b)) > 100


# ---------------------------------------------------------------- commands

def test_commands(store, tmp_path, capsys):
    import argparse

    for i in range(8):
        store(i)
    a, _ = build(tmp_path, "a", val_fraction=0.25)
    store(99)
    b, _ = build(tmp_path, "b", val_fraction=0.25)
    p = argparse.ArgumentParser()
    corpus_cmds.register(p.add_subparsers(dest="cmd"))
    ns = p.parse_args(["corpus-sample", str(a), "-n", "2", "--split", "train"])
    assert ns.fn(ns) == 0 and capsys.readouterr().out.count("---") == 2
    ns = p.parse_args(["corpus-diff", str(a), str(b)])
    assert ns.fn(ns) == 0
    out = capsys.readouterr().out
    assert "docs added: 1" in out and "doc/99" in out
    ns = p.parse_args(["corpus-validate", str(a)])
    assert ns.fn(ns) == 0 and "OK" in capsys.readouterr().out
    # leakage detected
    (b / "val.jsonl").write_text((b / "train.jsonl").read_text(encoding="utf-8").splitlines()[0] + "\n",
                                 encoding="utf-8")
    assert any("both" in x for x in corpus_cmds.validate(b))


def test_cli_options_match_build_corpus():
    import inspect

    params = set(inspect.signature(corpus.build_corpus).parameters)
    assert {o["param"] for o in corpus_cmds.CLI_OPTIONS} <= params
    assert all(o["flag"].startswith("--") for o in corpus_cmds.CLI_OPTIONS)


# ---------------------------------------------------------------- property-style tests

ALPHABET = list("abcdefgh ABC.,!?\n\n\t-\u00e9\u4e2d\u0416\ufb01\u00ad\x00\x0c\r 0123456789 ") + ["\n\n", "Page 3\n", "- \n"]


def rand_text(rng):
    return "".join(rng.choice(ALPHABET) for _ in range(rng.randrange(0, 400)))


def test_clean_text_idempotent_and_total():
    rng = random.Random(42)
    for _ in range(300):
        t = rand_text(rng)
        c = corpus.clean_text(t)
        assert corpus.clean_text(c) == c, repr(t)


def test_chunk_text_properties():
    rng = random.Random(7)
    for _ in range(150):
        t = corpus.clean_text(rand_text(rng) * rng.choice([1, 1, 5]))
        ct = rng.choice([1, 5, 20, 60, 300])
        ov = rng.choice([0, 3, 15, 500])
        chunks = corpus.chunk_text(t, ct, ov)
        words = t.split()
        assert (not words) == (not chunks)
        max_w = max(1, int(ct / corpus.TOKENS_PER_WORD))
        assert all(len(c.split()) <= max_w for c in chunks)
        # all words covered, in order (chunks may overlap): greedy subsequence match
        pos = 0
        for c in chunks:
            cw = c.split()
            # next chunk starts at or before the end of what is covered
            start = next((s for s in range(pos, max(0, pos - len(cw)) - 1, -1) if words[s:s + len(cw)] == cw), None)
            assert start is not None, (ct, ov)
            pos = max(pos, start + len(cw))
        assert pos == len(words)


@pytest.mark.parametrize("text", ["", "   ", "x" * 50000, " ".join(["word"] * 5000), "\u4e2d\u6587 " * 2000,
                                  "a.\n\n" * 3000, "!!!???...", "\n" * 100])
def test_chunk_text_weird_inputs_terminate(text):
    for ct, ov in ((1, 0), (10, 100), (1024, 128), (0, 0)):
        chunks = corpus.chunk_text(corpus.clean_text(text), ct, ov)
        assert len(chunks) <= max(1, len(text.split())) * 2 + 1
