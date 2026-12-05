from datetime import date

import pytest

from infocollector import llm, ranker
from infocollector.models import Document


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setenv("INFOCOLLECTOR_NO_LLM", "1")
    ranker.set_llm_budget(None)
    yield
    ranker.set_llm_budget(None)


def doc(title="Reinforcement learning basics", **kw):
    kw.setdefault("summary", "A study of reinforcement learning agents. " * 6)
    kw.setdefault("authors", ["A"])
    return Document(url=kw.pop("url", "u:" + title), title=title, source=kw.pop("source", "arxiv"), **kw)


def test_rank_heuristic_sets_fields(home):
    docs = [doc(), doc("Cooking pasta", summary="recipes")]
    out = ranker.rank(docs, "reinforcement learning")
    assert out is docs
    assert all(d.score is not None and 0 <= d.score <= 10 for d in out)
    assert out[0].score > out[1].score
    assert out[1].tier == "off-topic"
    assert out[0].tier in {"fundamental", "frontier", "applied"}


def test_tiers():
    old_cited = doc(published="2000-01-01", citations=5000)
    assert ranker._heuristic(old_cited, "reinforcement learning")[1] == "fundamental"
    new = doc(published=f"{date.today().year}-01-01")
    assert ranker._heuristic(new, "reinforcement learning")[1] == "frontier"
    old = doc(published="2005-01-01")
    assert ranker._heuristic(old, "reinforcement learning")[1] == "applied"


def test_heuristic_adjustments():
    base = ranker._heuristic(doc(), "reinforcement learning")[0]
    assert ranker._heuristic(doc("Retracted: Reinforcement learning basics"), "reinforcement learning")[0] < base
    assert ranker._heuristic(doc(authors=[]), "reinforcement learning")[0] < base
    assert ranker._heuristic(doc(categories=["NeurIPS"]), "reinforcement learning")[0] > base
    assert ranker._heuristic(doc(kind="lecture-notes"), "reinforcement learning")[0] > base


def test_velocity():
    today = date(2026, 1, 1)
    fast = doc(published="2025-01-01", citations=100)
    slow = doc(published="2005-01-01", citations=100)
    assert ranker.citation_velocity(fast, today) > ranker.citation_velocity(slow, today)
    assert ranker.citation_velocity(doc(published="2026-01-01", citations=5), today) == 10  # min age 0.5y
    assert ranker.citation_velocity(doc(citations=6)) == 2  # missing date -> 3y
    assert ranker._heuristic(fast, "reinforcement learning")[0] > ranker._heuristic(slow, "reinforcement learning")[0]


def test_idf_downweights_common_words():
    docs = [doc(f"learning {i}", summary="learning learning") for i in range(5)] + [doc("rare", summary="reinforcement")]
    idf = ranker._idf_table(docs, {"learning", "reinforcement"})
    assert idf["reinforcement"] > idf["learning"]


def test_calibrate_preserves_order_and_skips_small():
    docs = [doc(f"t{i}", source="a") for i in range(10)]
    for i, d in enumerate(docs):
        d.score = 5 + i * 0.1
    small = [doc("s", source="b")]
    small[0].score = 3.3
    ranker.calibrate(docs + small)
    scores = [d.score for d in docs]
    assert scores == sorted(scores) and scores[0] < scores[-1]
    assert small[0].score == 3.3


def test_expand_topic_heuristics():
    r = ranker.expand_topic("RL")
    assert r[0] == "RL" and "reinforcement learning" in r and len(r) <= 5
    r = ranker.expand_topic("graph-neural networks", n=10)
    assert "graph neural networks" in r and any(x.endswith("survey") for x in r)
    assert len(set(x.lower() for x in r)) == len(r)
    assert ranker.expand_topic("LLM", n=0) == ["LLM"]


def _fake_llm(monkeypatch):
    calls = []
    monkeypatch.setattr(llm, "available", lambda: True)

    def ask(system, user, schema, effort="low", max_tokens=16000):
        calls.append(1)
        if schema is ranker.Ratings:
            n = user.count("\n[") + 1
            return ranker.Ratings(ratings=[ranker.Rating(index=i, score=9, tier="survey") for i in range(n)])
        return schema(synonyms=["RL methods"])

    monkeypatch.setattr(llm, "ask", ask)
    return calls


def test_cache_hit_avoids_second_call(home, monkeypatch):
    calls = _fake_llm(monkeypatch)
    ranker.rank([doc()], "reinforcement learning")
    assert len(calls) == 1
    d2 = doc()
    ranker.rank([d2], "reinforcement learning")
    assert len(calls) == 1
    assert d2.score == 9 and d2.tier == "survey"
    assert (home / "cache" / "rank.sqlite").exists()


def test_budget_exhaustion(home, monkeypatch, capsys):
    calls = _fake_llm(monkeypatch)
    ranker.set_llm_budget(1)
    docs = [doc(f"Reinforcement {i}") for i in range(45)]  # 3 batches
    ranker.rank(docs, "reinforcement learning")
    assert len(calls) == 1 and ranker.llm_calls_used() == 1
    assert capsys.readouterr().out.count("budget") == 1
    assert all(d.score is not None for d in docs)
    assert ranker.expand_topic("RL")[0] == "RL"
    assert "RL methods" not in ranker.expand_topic("RL")
    assert len(calls) == 1


def test_expand_topic_uses_llm(home, monkeypatch):
    _fake_llm(monkeypatch)
    assert "RL methods" in ranker.expand_topic("RL")
    assert ranker.llm_calls_used() == 1


# ---------------------------------------------------------------- round 2: survey, reputation, explain, learned, gold

def test_survey_detection_and_offtopic():
    s = doc("A Survey of reinforcement learning")
    assert ranker._heuristic(s, "reinforcement learning")[1] == "survey"
    t = doc("Introduction to reinforcement learning tutorial")
    assert ranker._heuristic(t, "reinforcement learning")[1] == "survey"
    off = doc("A survey of pasta recipes", summary="cooking")
    assert ranker._heuristic(off, "reinforcement learning")[1] == "off-topic"


def test_reputation_defaults_and_toml_clipping(home):
    rep = ranker.load_reputation()
    assert rep["venues"]["neurips"] > 0
    (home / "reputation.toml").write_text(
        '[venues]\nfancyconf = 9\nbadconf = -7\n[authors]\n"jane doe" = 1.0\n', encoding="utf-8")
    rep = ranker.load_reputation()
    assert rep["venues"]["fancyconf"] == 1.5 and rep["venues"]["badconf"] == -1.5
    d = doc(categories=["FancyConf", "NeurIPS"], authors=["Jane Doe"])
    assert ranker.reputation_boost(d, rep) == 1.5  # total also clipped
    assert ranker.reputation_boost(doc(categories=["badconf"]), rep) == -1.5
    assert ranker.reputation_boost(doc(), rep) == 0


def test_reputation_bad_toml_is_ignored(home):
    (home / "reputation.toml").write_text("not [valid", encoding="utf-8")
    assert ranker.load_reputation()["venues"]["icml"] > 0


def test_explain_components_sum_to_score(home):
    docs = [doc(f"Reinforcement learning {i}", source="arxiv") for i in range(9)]
    for d in docs:
        d.summary += str(d.title)
    r = ranker.explain(docs[0], "reinforcement learning", docs=docs)
    assert r["tier"] in {"frontier", "fundamental", "applied", "survey"}
    for key in ("overlap", "bm25", "citation_velocity", "recency", "kind_bonus", "venue_boost", "survey",
                "learned", "calibration"):
        assert key in r["components"]
    assert abs(sum(r["components"].values()) - r["score"]) < 0.02
    single = ranker.explain(doc(), "reinforcement learning")
    assert abs(sum(single["components"].values()) - single["score"]) < 0.02
    assert single["score"] == ranker._heuristic(doc(), "reinforcement learning")[0]


def test_learned_model_blends_into_rank(home):
    from infocollector import learn

    docs = [doc(), doc("Reinforcement learning other", url="u2")]
    base = [d.score for d in ranker.rank(docs, "reinforcement learning")]
    # a model that always says "bad" pulls scores down by weight 0.3
    learn.Model(bias=-20.0).save()
    low = [d.score for d in ranker.rank(docs, "reinforcement learning")]
    assert all(lo < b for lo, b in zip(low, base))
    assert low[0] == pytest.approx(round(0.7 * base[0], 2), abs=0.02)
    learn.model_path().unlink()
    again = [d.score for d in ranker.rank(docs, "reinforcement learning")]
    assert again == base


def test_gold_centroid_term_raises_similar_docs(home):
    from infocollector import embed

    on = doc("Policy gradient agents", summary="policy gradient reinforcement learning agents reward " * 5)
    other = doc("Reinforcement learning cooking", summary="reinforcement learning pasta recipes sauce " * 5)
    cen = embed.centroid([embed.embed(on.title + " " + on.summary)])
    s_plain = ranker._heuristic(on, "reinforcement learning")[0]
    s_gold = ranker._heuristic(on, "reinforcement learning", gold=cen)[0]
    assert s_gold >= s_plain
    out = ranker.rank([on, other], "reinforcement learning", gold=cen)
    assert out[0].score >= out[1].score
