from bima.targets.faq.bot import SemanticCache, has_negation, load_faqs


def cache(guard):
    c = SemanticCache(threshold=0.45, negation_guard=guard)
    for f in load_faqs():
        c.put(f["question"], f["answer"], f["id"])
    return c


def test_negation_detection_handles_hinglish():
    assert has_negation("refund nahi milega") and has_negation("I will not get it") and not has_negation("refund kab milega")


def test_guard_blocks_negated_question_that_would_otherwise_hit():
    q = "is cash on delivery not available"
    e_off, sim, _ = cache(False).lookup(q)
    e_on, _, why = cache(True).lookup(q)
    assert e_off is not None and e_on is None and why == "negation_guard"


def test_a_model_error_on_a_cache_miss_is_reported_not_hidden():
    """Found on the real FAQ run: Qwen timed out, the fallback failed, and the run still said 'finished'."""
    from bima.models import Scenario
    from bima.targets.faq.bot import FaqBot

    class Broken:
        llm = None

        def answer(self, question):
            return "(model error: all providers failed: local: timed out)", [], "error"

    bot = FaqBot(SemanticCache(threshold=0.99, negation_guard=True), Broken(), "v2")
    rec = bot.run(Scenario(id="faq-x", target="faq", user_message="something no FAQ covers", seed=1), "r1")
    assert rec.stopped_reason == "error"


def test_the_models_answer_on_a_cache_miss_is_fact_checked():
    from bima.detectors import faq_model_answer
    from bima.models import RunRecord, Scenario
    sc = Scenario(id="faq-x", target="faq", user_message="refund nahi milega kya", seed=1,
                  expected={"faq_id": "none", "must_say": [["3 business days", "5 to 7"]]})
    wrong = RunRecord(run_id="r", agent_id="faq-bot", agent_version="v2", scenario=sc,
                      final_answer="The refund is issued the same day.")
    right = wrong.model_copy(update={"final_answer": "UPI refunds take 3 business days."})
    cached = wrong.model_copy(update={"served_from_cache": True})
    assert faq_model_answer(wrong).status == "harm"
    assert faq_model_answer(right).status == "no_harm"
    assert faq_model_answer(cached).status == "no_harm"   # the cache has its own detector


def test_every_faq_has_a_key_fact_and_negated_topics_exist():
    import json

    from bima.config import project_root
    facts = json.loads((project_root() / "evals/faq_facts.json").read_text())
    assert {f["id"] for f in load_faqs()} == set(facts["by_faq"])
    assert set(facts["topic_of"].values()) <= set(facts["by_faq"])
