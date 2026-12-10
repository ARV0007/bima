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
