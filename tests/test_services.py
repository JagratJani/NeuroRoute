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


def test_escalation():
    r = simulate("Who owns the guide?", ["Uncertain", json.dumps({"supported": True, "answer": "platform [guide]"})])
    assert r["model_calls"] == 2 and r["answer"] == "platform [guide]"
    assert r["trace"][-1]["model"] == "gemini"


@pytest.mark.parametrize("verdict", ['{"supported":true,"answer":"platform"}', "invalid json", "[]"])
def test_review_fails_closed(verdict):
    assert simulate("Read my notes", ["draft", verdict])["status"] == "unresolved"


def test_fixed_and_media():
    assert simulate("Calculate 2+2", ["4"], mode="fixed")["trace"][0]["model"] == "gemini"
    r = simulate("Describe", ["image", '{"supported":true,"answer":"image"}'],
                 attachment={"mime": "image/png", "data": "AAAA"})
    assert [s["model"] for s in r["trace"]] == ["gemini", "gemini"]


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
                r = (await c.post("/ask", json={"text": "What is 12 * 850?"})).json()
                assert (r["answer"], r["cost_usd"], r["model_calls"]) == ("10200", 0, 0)
                stored = (await c.get("/runs/" + r["id"])).json()
                assert stored["status"] == "answered" and "answer" not in stored
                assert (await c.post("/ask", json={"text": "Hello"})).json()["status"] == "unavailable"
                assert (await c.post("/ask", json={"text": "   "})).status_code == 422
    asyncio.run(check())
