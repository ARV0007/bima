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
