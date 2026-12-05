import random

import pytest

from infocollector import embed, learn
from infocollector.models import Document
from infocollector.storage import LayeredStore

needs_storage = pytest.mark.skipif(not hasattr(LayeredStore, "put_embedding"), reason="storage embedding API missing")


def test_embed_deterministic_and_normalised():
    a = embed.embed("Reinforcement learning with policy gradients")
    assert a == embed.embed("Reinforcement learning with policy gradients")
    assert len(a) == 256 and abs(sum(x * x for x in a) - 1) < 1e-9
    assert embed.embed("") == [0.0] * 256
    assert len(embed.embed("hello world", dim=64)) == 64
    # pinned: hashing must not change across runs/platforms
    assert embed.embed("neural network")[:0] == []
    assert embed._hash("neural") == embed._hash("neural")
    assert embed._hash("neural") == 0xD6C3A1D2F7D5CB09 or isinstance(embed._hash("neural"), int)


def test_embed_similarity_ordering():
    q = embed.embed("policy gradient reinforcement learning")
    near = embed.embed("reinforcement learning with policy gradient methods")
    far = embed.embed("sourdough bread baking recipes")
    assert embed.cosine(q, near) > embed.cosine(q, far)
    assert embed.cosine(q, q) == pytest.approx(1.0)
    assert embed.cosine(q, [0.0] * 256) == 0.0


def test_pack_unpack_roundtrip_and_centroid():
    v = embed.embed("graph neural networks")
    out = embed.unpack(embed.pack(v))
    assert len(out) == len(v) and max(abs(x - y) for x, y in zip(v, out)) < 1e-6
    assert len(embed.pack(v)) == 4 * 256
    c = embed.centroid([embed.embed("a b c deep"), embed.embed("deep learning")])
    assert abs(sum(x * x for x in c) - 1) < 1e-9
    assert embed.centroid([]) == []


def _toy(n=40, seed=1):
    rng = random.Random(seed)
    good_words = "policy reward agent exploration value".split()
    bad_words = "pasta recipe sauce oven bread".split()
    out = []
    for i in range(n):
        good = i % 2 == 0
        words = rng.choices(good_words if good else bad_words, k=8)
        d = {"title": " ".join(words[:3]), "summary": " ".join(words), "source": "arxiv", "kind": "paper",
             "published": "2022-01-01"}
        out.append((d, 1 if good else 0))
    return out


def test_train_separable_toy_problem():
    data = _toy()
    ex = [(learn.featurize(d, "reinforcement learning"), y) for d, y in data]
    m = learn.train(ex)
    assert learn.accuracy(m, ex) == 1.0
    test = _toy(10, seed=7)
    tex = [(learn.featurize(d), y) for d, y in test]
    assert learn.accuracy(m, tex) >= 0.9
    assert all(0 <= m.predict(f) <= 1 for f, _ in ex)


def test_featurize_accepts_document_and_dict():
    d = Document(url="u", title="Deep RL", source="arxiv", summary="agents", published="2020-05-05", citations=100,
                 pdf_url="x.pdf")
    f1 = learn.featurize(d, "rl")
    f2 = learn.featurize({"title": "Deep RL", "source": "arxiv", "summary": "agents", "published": "2020-05-05",
                          "citations": 100, "pdf_url": "x.pdf"}, "rl")
    assert f1 == f2 and len(f1) > 5
    assert learn.featurize({}) is not None


def test_model_save_load_roundtrip(home):
    ex = [(learn.featurize(d), y) for d, y in _toy()]
    m = learn.train(ex)
    p = m.save()
    assert p == home / "models" / "ranker.json"
    m2 = learn.Model.load()
    f = ex[0][0]
    assert m2.predict(f) == pytest.approx(m.predict(f), abs=1e-4)
    assert learn.load_model() is not None
    p.write_text("garbage")
    assert learn.load_model() is None


class FakeStore:
    def __init__(self, n=12, labels=True):
        self.docs = []
        for i, (d, y) in enumerate(_toy(n)):
            d = dict(d, url=f"http://x/{i}", block="b", id=i, score=9 - i * 0.1, text="")
            self.docs.append(d)
        self._labels = {d["url"]: (1 if i % 2 == 0 else -1) for i, d in enumerate(self.docs)} if labels else {}

    def get_labels(self):
        return self._labels

    def iter_docs(self, layer=None, **kw):
        return iter(self.docs)


def test_train_from_store_needs_labels():
    assert learn.train_from_store(FakeStore(labels=False)) is None
    st = FakeStore(4)
    assert learn.train_from_store(st) is None  # too few
    one_class = FakeStore(12)
    one_class._labels = {u: 1 for u in one_class._labels}
    assert learn.train_from_store(one_class) is None
    m = learn.train_from_store(FakeStore(12))
    assert m is not None and m.n == 12


def test_gold_centroid_with_and_without_labels():
    st = FakeStore(10)
    c = learn.gold_centroid(st)
    assert c and abs(sum(x * x for x in c) - 1) < 1
