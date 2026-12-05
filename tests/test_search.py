"""search.py: filter syntax, boolean -> FTS5 compilation, snippets, end-to-end hybrid search, similar, saved
searches, result export."""

from __future__ import annotations

import importlib
import json

import pytest

from infocollector.models import Document


@pytest.fixture
def S(home):
    from infocollector import search

    importlib.reload(search)
    return search


@pytest.fixture
def store(home):
    from infocollector import storage

    st = storage.LayeredStore()
    rows = [
        ("https://arxiv.org/abs/2001.00001", "Policy gradient methods for robotics", "arxiv", "2020-02-01", 8.0,
         "CC BY 4.0", "policy gradient robot control reinforcement learning"),
        ("https://arxiv.org/abs/2301.00002", "World models and latent planning", "arxiv", "2023-03-01", 7.0,
         "CC BY-NC-SA 4.0", "world model latent imagination planning agent"),
        ("https://openalex.org/W3", "Value iteration lecture notes", "openalex", "2018-09-01", 5.0, "",
         "value iteration dynamic programming bellman equation"),
        ("https://openalex.org/W4", "Graph neural networks for chemistry", "openalex", "2022-06-01", 3.0, "CC BY 4.0",
         "molecules graph neural network message passing"),
    ]
    for url, title, src, pub, score, lic, words in rows:
        st.add(Document(url=url, title=title, source=src, published=pub, score=score, license=lic, tier="fundamental",
                        summary=(words + ". ") * 6, text=(words + " details. ") * 80), "machine learning")
    return st


def test_parse_query_filters_and_ranges(S):
    text, f = S.parse_query('"world model" planning source:arxiv year:2020..2023 score:>5 bogus:x year:abc')
    assert f["source"] == "arxiv"
    assert f["year"] == [(">=", 2020.0), ("<=", 2023.0)] and f["score"] == [(">", 5.0)]
    assert '"world model"' in text and "planning" in text and "bogus:x" in text and "year:abc" in text


def test_parse_boolean_and_compile_fts(S):
    groups = S.parse_boolean('policy AND gradient OR "world model" NOT chemistry')
    assert groups[0][0] == ["policy", "gradient"]
    assert "world model" in groups[1][0] and "chemistry" in groups[1][1]
    fts = S.compile_fts('policy "world model" NOT chemistry')
    assert fts and '"policy"' in fts and '"world model"' in fts and "NOT" in fts
    assert S.compile_fts("NOT chemistry") is None and S.compile_fts("") is None
    # quotes and FTS syntax in user input must never break the query
    assert S.compile_fts('a"b) OR (c* NEAR') is not None


def test_highlight_and_snippet(S):
    snip = S.make_snippet("Lots of filler text here. The policy gradient theorem is central. More filler after.",
                          ["policy", "gradient"], width=60)
    assert "policy" in snip.lower() and len(snip) <= 80
    assert "**" in S.highlight("policy gradient", ["policy"]) or "[" in S.highlight("policy gradient", ["policy"])


def test_search_end_to_end_with_filters(S, store):
    res = S.search(store, "policy gradient", n=5)
    assert res and res[0]["url"] == "https://arxiv.org/abs/2001.00001"
    assert all(r["source"] == "openalex" for r in S.search(store, "networks source:openalex", n=5))
    years = [r["published"][:4] for r in S.search(store, "planning OR gradient year:>2021", n=5)]
    assert years == ["2023"]
    only_filters = S.search(store, "source:arxiv", n=10)
    assert {r["source"] for r in only_filters} == {"arxiv"} and len(only_filters) == 2
    assert [r["title"] for r in S.search(store, "policy NOT robotics", n=5)] == []


def test_pagination_and_cache(S, store):
    a = S.search(store, "source:arxiv", n=1, offset=0)
    b = S.search(store, "source:arxiv", n=1, offset=1)
    assert len(a) == len(b) == 1 and a[0]["url"] != b[0]["url"]
    r1, cached1 = S.cached_search(store, "value iteration", n=3)
    r2, cached2 = S.cached_search(store, "value iteration", n=3)
    assert not cached1 and cached2 and r1 == r2


def test_saved_searches_and_export(S, store, tmp_path):
    S.save_search("rl", "policy gradient", titles=False)
    assert S.load_saved()["rl"]["query"] == "policy gradient"
    res = S.search(store, "policy gradient", n=3)
    p = S.export_results(res, tmp_path / "out.jsonl")
    rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
    assert rows and set(rows[0]) == set(S.EXPORT_FIELDS)
    c = S.export_results(res, tmp_path / "out.csv").read_text(encoding="utf-8")
    assert c.splitlines()[0].startswith("title,url")


def test_similar_uses_embeddings(S, store):
    from infocollector import embed

    for d in store.iter_docs():
        store.put_embedding(d["block"], d["id"], embed.pack(embed.embed_doc(d)))
    res = S.similar(store, "https://arxiv.org/abs/2001.00001", n=3)
    assert res and all(r["url"] != "https://arxiv.org/abs/2001.00001" for r in res)
    with pytest.raises(LookupError):
        S.similar(store, "https://nope.example/x")
