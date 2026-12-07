import asyncio
import json

import httpx
import pytest
from fastapi import HTTPException

from nr import api, inference, tools
from nr.contracts import Expression, Question
from nr.routing import execute


@pytest.mark.parametrize("expression,expected", [("12 * 850", 10200), ("-(3+2)/2", -2.5)])
def test_arithmetic(expression, expected):
    assert tools.calculate(Expression(text=expression))["result"] == expected


@pytest.mark.parametrize("value", ["abs(2)", "2 ** 100000", "1/0", "1e20"])
def test_invalid_math(value):
    with pytest.raises(HTTPException):
        tools.calculate(Expression(text=value))


def simulate(text, answers, **kwargs):
    async def invoke(service, path, body):
        if path == "/retrieve":
            return [{"source": "guide", "text": "Owner: platform", "score": .7}]
        item = answers.pop(0)
        if isinstance(item, Exception):
            raise item
        return dict(text=item, model=body["provider"], input_tokens=3, output_tokens=2, cost_usd=None)
    result = asyncio.run(execute(Question(text=text, **kwargs), invoke))
    assert not answers
    return result


def test_direct():
    r = simulate("Define a server", ["A computer providing a service"])
    assert r["status"] == "answered" and r["trace"][0]["model"] == "groq"


def test_workflow_passes_lookup_result_to_calculator():
    async def invoke(service, path, body):
        if path == "/generate":
            assert body["provider"] == "groq" and body["max_output_tokens"] == 256
            assert "multiply" not in body["prompt"]
            return dict(text="42", model="small", input_tokens=20, output_tokens=2, cost_usd=0)
        assert (service, path, body) == ("tools", "/calculate", {"text": "42 * 6"})
        return tools.calculate(Expression(**body))

    q = Question(text="How many services AWS provides and multiply them by 6")
    r = asyncio.run(execute(q, invoke))
    assert r["route"] == "lookup_calculate" and r["status"] == "answered"
    assert "252" in r["answer"] and r["model_calls"] == 1


@pytest.mark.parametrize("answer", ["INSUFFICIENT", "Over 200", httpx.ConnectError("offline")])
def test_workflow_skips_calculator_when_count_missing(answer):
    r = simulate("How many services AWS provides and multiply them by 6", [answer])
    assert r["route"] == "lookup_calculate" and r["status"] != "answered"
    assert len(r["trace"]) == 1 and "skipped multiplication" in r["answer"]


def test_split_definition_and_detailed_explanation():
    r = simulate("Give me the definition of AWS and explain Docker in detail, including commands",
                 ["AWS is a cloud platform.", "Docker builds and runs containers."])
    assert r["route"] == "split_answer" and r["status"] == "answered"
    assert [step["model"] for step in r["trace"]] == ["groq", "gemini"]
    assert "### Short answer" in r["answer"] and "### Detailed explanation" in r["answer"]


def test_dependent_follow_up_keeps_context_after_gemini_timeout():
    providers = []

    async def invoke(service, path, body):
        assert (service, path) == ("inference", "/generate")
        providers.append(body["provider"])
        if len(providers) == 1:
            assert "describe" not in body["prompt"]
            answer = "The capital of India is New Delhi."
        else:
            assert "Preceding answer: The capital of India is New Delhi." in body["prompt"]
            assert "Follow-up: describe me everything about that city" in body["prompt"]
            if body["provider"] == "gemini":
                raise TimeoutError
            answer = "New Delhi is the seat of India's national government."
        return dict(text=answer, model=body["provider"], input_tokens=20, output_tokens=15, cost_usd=None)

    question = Question(text="What is the capital of inida, and describe me everything about that city in detailed manner")
    result = asyncio.run(execute(question, invoke))
    assert providers == ["groq", "gemini", "groq"]
    assert result["status"] == "answered" and result["model_calls"] == 3
    assert "seat of India's national government" in result["answer"]
    assert result["trace"][-1]["step"] == "groq detailed fallback"


def test_escalation():
    verdict = {"supported": True, "claims": [{"source": "guide", "quote": "Owner: platform"}]}
    r = simulate("Who owns the guide?", ["Security owns it [guide].", json.dumps(verdict)])
    assert r["model_calls"] == 2 and r["answer"] == "Owner: platform [guide]"
    assert r["trace"][-1]["model"] == "gemini"


@pytest.mark.parametrize("verdict", ['{"supported":true,"answer":"platform"}', "invalid json", "[]"])
def test_review_fails_closed(verdict):
    assert simulate("Read my notes", ["draft", verdict])["status"] == "unresolved"


def test_fixed_and_media():
    assert simulate("Calculate 2+2", ["4"], mode="fixed")["trace"][0]["model"] == "gemini"
    r = simulate("Describe", ["image"],
                 attachment={"mime": "image/png", "data": "AAAA"})
    assert r["answer"] == "image" and [s["model"] for s in r["trace"]] == ["gemini"]


def test_cited_guide_answer_skips_verification():
    draft = {"supported": True, "claims": [{"source": "guide", "quote": "Owner: platform"}]}
    r = simulate("Who owns the guide?", [json.dumps(draft)])
    assert r["status"] == "answered"
    assert [s["step"] for s in r["trace"]] == ["retrieve", "groq answer"]


def test_image_timeout_retries_with_original_attachment():
    attachment = {"mime": "image/jpeg", "data": "AAAA"}
    attempts = []

    async def invoke(service, path, body):
        assert service == "inference" and path == "/generate"
        assert body["attachment"] == attachment
        attempts.append(body["fast_image"])
        if body["fast_image"]:
            raise TimeoutError
        return dict(text="Inclusive education", model="gemini", input_tokens=3, output_tokens=2, cost_usd=None)

    r = asyncio.run(execute(Question(text="What is the problem statement?", attachment=attachment), invoke))
    assert attempts == [True, False]
    assert r["status"] == "answered" and r["answer"] == "Inclusive education"


def test_guide_verifier_timeout_has_clear_outcome():
    r = simulate("Who owns the guide?", ["Draft without citations", TimeoutError()])
    assert r["stop_reason"] == "provider_failure" and r["trace"][-1]["error"] == "TimeoutError"


def test_fallback():
    r = simulate("Define AWS", [httpx.ConnectError("offline"), "A cloud provider"])
    assert r["model_calls"] == 2 and r["cost_usd"] is None


def test_http_contract_and_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DB", str(tmp_path / "test.sqlite3"))
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    async def check():
        async with api.lifespan(api.app):
            async def dispatch(service, path, body):
                app = tools.app if service == "tools" else inference.app
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as c:
                    resp = await c.post(path, json=body)
                    resp.raise_for_status()
                    return resp.json()
            monkeypatch.setattr(api, "invoke", dispatch)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://local") as c:
                c.headers["X-NeuroRoute-CSRF"] = "1"
                assert (await c.post("/auth/register", json={"email":"service@example.com",
                                                             "password":"testing-password"})).status_code == 201
                r = (await c.post("/ask", json={"text": "What is 12 * 850?"})).json()
                assert (r["answer"], r["cost_usd"], r["model_calls"]) == ("10200", 0, 0)
                stored = (await c.get("/runs/" + r["id"])).json()
                assert stored["status"] == "answered" and "answer" not in stored
                assert (await c.post("/ask", json={"text": "Hello"})).json()["status"] == "unavailable"
                assert (await c.post("/ask", json={"text": "   "})).status_code == 422
    asyncio.run(check())
