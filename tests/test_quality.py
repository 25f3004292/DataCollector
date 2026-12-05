from infocollector.quality import quality_report, quality_score

CLEAN = ("Reinforcement learning studies how agents learn to act by trial and error. "
         "An agent observes a state, takes an action, and receives a reward from the environment. "
         "The goal is to maximise the expected cumulative reward over time. "
         "Value-based methods estimate how good each state is, while policy gradient methods "
         "optimise the policy directly. Modern systems combine both with deep networks.\n"
         "Exploration remains difficult because rewards are often sparse and delayed. Researchers "
         "therefore design intrinsic motivation signals that encourage visiting unfamiliar states.\n"
         "Another challenge is sample efficiency: simulators are cheap, but real robots are slow, "
         "fragile and expensive, so model-based planning and offline datasets are increasingly popular.\n"
         "Evaluation is subtle too. Results vary widely between random seeds, so careful statistical "
         "reporting matters when comparing algorithms across benchmark suites and hardware platforms.\n")


def test_clean_beats_garbage():
    pdf_garbage = "\n".join(["a", "1.2", "f(x)", "—", "ii", "3"] * 40)
    symbols = "#$%^&*()_+{}|<>?~ 123 456 789 @@@ ### " * 40
    ctrl = ("ab\x00\x01\x02 cd\x03\x04 " * 80)
    repeat = "Click here to subscribe.\n" * 60
    good = quality_score(CLEAN)
    assert good > 0.8
    for bad in (pdf_garbage, symbols, ctrl, repeat):
        assert quality_score(bad) < 0.5 < good


def test_empty_and_short():
    assert quality_score("") == 0.0
    assert quality_score("Hello world.") <= 0.3


def test_report_components():
    r = quality_report(CLEAN)
    assert 0 <= r["score"] <= 1
    assert {"length", "alpha", "repetition", "printable", "short_lines"} <= set(r)
