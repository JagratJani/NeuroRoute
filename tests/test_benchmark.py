from scripts.benchmark import score


def result(answer, sources=()):
    return dict(answer=answer, sources=sources, status="answered", trace=[])


def test_numeric_scoring_checks_final_result_and_expression():
    q = "What is 12 * 850?"
    assert score(result("12 * 850 = **10,200**"), "10200", q)["correct"]
    assert not score(result("2 + 2 = 10200"), "10200", q)["correct"]
    assert not score(result("Maybe 10200 would work"), "10200", q)["correct"]


def test_abstention_without_access_does_not_establish_document_correctness():
    scores = score(result("The time is not specified."), "time", "What is the guide's exact failover time?")
    assert scores["missing_handled"] and not scores["correct"]


def test_source_name_and_expected_team_are_insufficient():
    r = result("The platform team asked who owns the project [guide].",
               [{"source": "guide", "text": "Project Cedar. Its owner is the platform team."}])
    scores = score(r, "owner", "Who owns Cedar?")
    assert not scores["correct"] and not scores["source_supported"]

