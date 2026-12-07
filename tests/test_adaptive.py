import asyncio
import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from nr.budget import Limits
from nr.contracts import Expression, Question
from nr.planning import Workflow, estimate, knowledge_terms, step
from nr.routing import execute
from nr.tools import calculate

ROOT = Path(__file__).resolve().parents[1]


def completion(text, **fields):
    return dict({"text": text, "model": "mock-model", "input_tokens": 5, "output_tokens": 3, "cost_usd": None}, **fields)


@pytest.mark.parametrize("question", ["What is Docker?", "Compare Docker and Podman.",
                                      "What is the difference between Docker and a VM?", "Share an example."])
def test_single_text_task_bypasses_planner(question):
    async def invoke(service, path, body):
        assert (service, path) == ("inference", "/generate")
        assert body["prompt"] == question and not body.get("workflow_plan")
        return completion("A text answer.")
    r = asyncio.run(execute(Question(text=question), invoke))
    assert r["model_calls"] == 1 and [e["step"] for e in r["trace"]] == ["groq answer"]


def test_standalone_arithmetic_never_dispatches_to_inference():
    async def invoke(service, path, body):
        assert (service, path) == ("tools", "/calculate")
        return calculate(Expression(**body))
    r = asyncio.run(execute(Question(text="What is 12 * 850?"), invoke))
    assert r["answer"] == "10200" and r["model_calls"] == 0


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    directory = tmp_path / "knowledge"
    directory.mkdir()
    monkeypatch.chdir(tmp_path)
    knowledge_terms.cache_clear()
    def install(variant):
        passage = (ROOT / "evaluation/fixtures" / variant / "capacity-test.txt").read_text(encoding="utf-8-sig").strip()
        (directory / "capacity-test.txt").write_text(passage, encoding="utf8")
        knowledge_terms.cache_clear()
        return passage
    yield install
    knowledge_terms.cache_clear()


def run_tools(question, passage, **kwargs):
    async def invoke(service, path, body):
        assert service == "tools"
        if path == "/retrieve":
            return [dict(source="fixture", text=passage, score=.65)]
        assert path == "/calculate"
        return calculate(Expression(**body))
    return asyncio.run(execute(Question(text=question, **kwargs), invoke))


@pytest.mark.parametrize("question", [
    "What percentage of primary capacity is available in standby, and what does that mean?",
    "What fraction of our primary capacity is in standby?",
    "Show standby capacity as a percentage of primary capacity.",
])
def test_supported_percentage(corpus, question):
    r = run_tools(question, corpus("complete"))
    assert "25% of primary capacity" in r["answer"] and r["status"] == "answered"
    assert r["model_calls"] == 0 and r["tool_calls"] == 2 and r["cost_usd"] == 0
    assert len(r["evidence"]) == 2 and all(e["quote"] in r["sources"][0]["text"] for e in r["evidence"])
    assert [s["op"] for s in r["executed_steps"]] == ["retrieve", "quantity", "quantity", "calculate", "interpret"]


def test_partial_input_preserved(corpus):
    r = run_tools("What fraction of primary capacity is in standby?", corpus("missing"))
    assert r["stop_reason"] == "missing_evidence" and r["tool_calls"] == 1
    assert "standby capacity" in r["reason"] and "200 units" in r["answer"] and "[" in r["answer"]
    assert all(s["step"] != "calculator" for s in r["trace"])


def test_project_alias_and_unstated_time():
    passage = "The exercise is called Project Cedar. Its owner is the platform team."
    r = run_tools("Who owns Cedar?", passage)
    assert r["evidence"] == [{"source": "fixture", "quote": passage}]
    assert r["confidence"] == "high" and r["model_calls"] == 0
    r = run_tools("According to the guide, what is the exact failover time?", "During failover scale up the 5 nodes.")
    assert r["stop_reason"] == "missing_evidence" and "5" not in r["answer"]


@pytest.mark.parametrize("steps", [
    [step("x", "evidence", "owner", "x")],
    [step("x", "answer", "hello"), step("x", "answer", "hello")],
    [step("x", "answer", "a", "y"), step("y", "answer", "b", "x")],
    [step(f"s{i}", "answer", "hello") for i in range(9)],
    [step("x", "count", "count"), step("y", "calculate", "v1 + 100", "x")],
    [{"id": "x", "op": "unsupported", "input": "anything"}],
])
def test_invalid_graphs(steps):
    with pytest.raises(ValidationError):
        Workflow(steps=steps)


def test_generated_plan_and_invalid_plan_fallback():
    plan = Workflow(steps=[step("first", "answer", "Name a blue pigment."),
                           step("next", "answer", "Explain how it looks.", "first")])
    async def check(valid):
        responses = iter([plan.model_dump_json() if valid else "invalid", "Indigo", "It looks deep blue."])
        async def invoke(service, path, body):
            if body["prompt"].startswith("Preceding answer"):
                assert "Indigo" in body["prompt"]
            return completion(next(responses))
        return await execute(Question(text="Name a pigment then explain its appearance."), invoke)
    good = asyncio.run(check(True))
    assert good["model_calls"] == 3 and good["planned_steps"][1]["depends_on"] == ["first"]
    assert good["input_tokens"] == 15 and good["trace"][0]["step"] == "plan workflow"
    assert good["trace"][0]["plan_status"] == "accepted"
    fallback = asyncio.run(check(False))
    assert fallback["model_calls"] == 2 and "fallback" in fallback["decisions"][0]


@pytest.mark.parametrize("limits", [Limits(0, 500, 10), Limits(2, 20, 10), Limits(2, 500, 0)])
def test_exhaustion_blocks_dispatch(limits):
    async def never(*args):
        pytest.fail("Exceeded budget")
    r = asyncio.run(execute(Question(text="Hello"), never, limits=limits))
    assert r["stop_reason"] == "budget_exhausted" and r["model_calls"] == 0


def test_budget_preserves_completed_definition():
    async def invoke(service, path, body):
        return completion("A cloud platform.")
    r = asyncio.run(execute(Question(text="Define AWS and explain Docker in detail"), invoke, limits=Limits(1, 1500, 10)))
    assert r["model_calls"] == 1 and r["stop_reason"] == "budget_exhausted" and "A cloud platform." in r["answer"]


def test_deadline_during_dispatch():
    async def slow(*args):
        await asyncio.sleep(1)
    r = asyncio.run(execute(Question(text="Hello"), slow, limits=Limits(3, 2000, .02)))
    assert r["stop_reason"] == "budget_exhausted" and r["model_calls"] == 1


def test_failed_attempt_reserves_tokens_and_blocks_retry():
    async def fail(service, path, body):
        assert 32 <= body["max_output_tokens"] < 100
        raise httpx.ConnectError("offline")
    r = asyncio.run(execute(Question(text="Hello"), fail, limits=Limits(3, 130, 10)))
    assert r["stop_reason"] == "budget_exhausted" and r["model_calls"] == 1
    assert r["cost_usd"] is None and r["input_tokens"] is None and r["budget"]["charged_tokens"] == 130


def test_audio_and_depth_are_independent_of_verification():
    async def invoke(service, path, body):
        assert body["provider"] == "gemini" and body["attachment"]["mime"] == "audio/wav"
        return completion("Silence.")
    r = asyncio.run(execute(Question(text="Listen", attachment={"data": "AAAA", "mime": "audio/wav"}), invoke))
    assert r["needs"]["media"] == "audio" and r["model_calls"] == 1
    d = estimate(Question(text="Explain electrons in detail."))
    assert d.needs.depth == "detailed" and not d.needs.verification and not d.needs.retrieval


def test_reviewer_cannot_invent_a_quote():
    async def invoke(service, path, body):
        if path == "/retrieve":
            return [dict(source="field", text="Owner: platform", score=.8)]
        return completion(json.dumps({"supported": True, "claims": [{"source": "field", "quote": "Owner: security"}]}))
    r = asyncio.run(execute(Question(text="Who owns the guide?"), invoke))
    assert r["model_calls"] == 2 and r["stop_reason"] == "missing_evidence"
    assert "security" not in r["answer"] and not r["evidence"]


def test_planner_composes_new_grounded_sum():
    plan = Workflow(steps=[step("files", "retrieve", "January and February volume"),
                           step("jan", "quantity", "January volume", "files"),
                           step("feb", "quantity", "February volume", "files"),
                           step("total", "calculate", "v0 + v1", "jan", "feb")])
    async def invoke(service, path, body):
        if path == "/generate":
            assert "Plan this request" in body["prompt"]
            return completion(plan.model_dump_json())
        if path == "/retrieve":
            return [dict(source="report", text="January volume: 8 liters. February volume: 12 liters.", score=.78)]
        return calculate(Expression(**body))
    r = asyncio.run(execute(Question(text="Sum January and February volume from our notes."), invoke))
    assert r["status"] == "answered" and "8 + 12 = 20" in r["answer"] and len(r["evidence"]) == 2
    assert (r["model_calls"], r["tool_calls"]) == (1, 2)


def test_topical_quote_is_rejected_by_targeted_review():
    async def invoke(service, path, body):
        if path == "/retrieve":
            return [dict(source="book", text="A pilot light keeps core services running.", score=.7)]
        if body["provider"] == "groq":
            return completion(json.dumps({"supported": True, "claims": [
                {"source": "book", "quote": "A pilot light keeps core services running."}]}))
        assert "Reject a topical mention" in body["prompt"]
        return completion('{"supported":false,"claims":[]}')
    r = asyncio.run(execute(Question(text="Which server runs the pilot light in the guide?"), invoke))
    assert r["model_calls"] == 2 and r["stop_reason"] == "missing_evidence" and not r["evidence"]
