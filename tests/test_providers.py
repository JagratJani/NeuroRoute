import asyncio
import json

import httpx
import pytest

from nr import inference
from nr.contracts import Generation, Question
from nr.planning import Workflow, step
from nr.routing import execute


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_provider_accounting(provider, monkeypatch):
    prefix = provider.upper()
    model = "gemini-3.8-flash" if provider == "gemini" else "sample"
    for key, value in {"API_KEY": "test-only", "MODEL": model, "INPUT_PER_M": "1", "OUTPUT_PER_M": "2"}.items():
        monkeypatch.setenv(prefix + "_" + key, value)

    def reply(request):
        body = json.loads(request.content)
        if provider == "groq":
            assert request.headers["Authorization"] == "Bearer test-only"
            history = body["messages"]
            assert [m["role"] for m in history] == ["system", "user", "assistant", "user"]
            assert [m["content"] for m in history[1:]] == ["[Earlier image attachment]\nDescribe it.", "A cricket bat.", "Hi"]
            assert "[REATTACH]" in history[0]["content"]
            data = {"model": "served-snapshot", "choices": [{"message": {"content": "Hello"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
        else:
            assert request.headers["x-goog-api-key"] == "test-only"
            history = body["contents"]
            assert [m["role"] for m in history] == ["user", "model", "user"]
            assert [m["parts"][0]["text"] for m in history] == ["[Earlier image attachment]\nDescribe it.", "A cricket bat.", "Hi"]
            assert "[REATTACH]" in body["systemInstruction"]["parts"][0]["text"]
            assert history[-1]["parts"][1]["inline_data"] == {"mime_type": "image/jpeg", "data": "AAAA"}
            assert body["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "low"
            data = {"modelVersion": "served-snapshot", "candidates": [{"content": {"parts": [{"text": "Hello"}]}}],
                    "usageMetadata": {"promptTokenCount": 10, "totalTokenCount": 15}}
        return httpx.Response(200, json=data)

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(inference.httpx, "AsyncClient", lambda **kwargs: client)
    attachment = {"mime": "image/jpeg", "data": "AAAA"} if provider == "gemini" else None
    r = asyncio.run(inference.generate(Generation(provider=provider, prompt="Hi", attachment=attachment,
                    history=[{"role":"user","text":"Describe it.","media":"image"}, {"role":"assistant","text":"A cricket bat."}])))
    assert (r.text, r.input_tokens, r.output_tokens, r.cost_usd) == ("Hello", 10, 5, .00002)
    assert r.model == "served-snapshot"


@pytest.mark.parametrize("content,finish,reason", [
    (None, "stop", "empty content"),
    ("PRIVATE-MALFORMED", "stop", "malformed JSON"),
    (Workflow(steps=[step("a", "answer", "PRIVATE-TRUNCATED")]).model_dump_json(), "length", "token limit"),
    ('{"steps":[{"id":"x","op":"answer","input":"PRIVATE-CYCLE","depends_on":["x"]}]}', "stop", "dependency validation"),
    ('{"steps":[]}', "stop", "validation"),
])
def test_rejected_groq_plan_is_metered_and_falls_back(monkeypatch, content, finish, reason):
    model = "openai/gpt-oss-20b"
    for key, val in {"API_KEY":"test-only", "MODEL":model, "INPUT_PER_M":"1", "OUTPUT_PER_M":"2"}.items():
        monkeypatch.setenv("GROQ_" + key, val)
    requests = []
    async def reply(request):
        body = json.loads(request.content)
        requests.append(body)
        # Leave a measurable latency on the rejected planner call.
        await asyncio.sleep(.002)
        planner = len(requests) == 1
        if planner:
            fmt = body["response_format"]
            assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
            root = fmt["json_schema"]["schema"]
            item = root["properties"]["steps"]["items"]
            for obj in (root, item):
                assert obj["additionalProperties"] is False and set(obj["required"]) == set(obj["properties"])
            assert item["properties"]["op"]["enum"] == Workflow.model_json_schema()["$defs"]["Step"]["properties"]["op"]["enum"]
        else:
            assert "response_format" not in body
        return httpx.Response(200, json={"model": model, "usage": {"prompt_tokens":12, "completion_tokens":4},
                              "choices":[{"finish_reason":finish if planner else "stop",
                                          "message":{"content":content if planner else "Indigo is deep blue."}}]})
    factory = httpx.AsyncClient
    monkeypatch.setattr(inference.httpx, "AsyncClient", lambda **kw: factory(transport=httpx.MockTransport(reply)))
    async def invoke(service, path, body):
        assert (service, path) == ("inference", "/generate")
        return (await inference.generate(Generation(**body))).model_dump()
    result = asyncio.run(execute(Question(text="Name a pigment then explain its appearance."), invoke))
    event, answer = result["trace"]
    assert event["provider_status"] == "completed" and event["plan_status"] == "rejected" and not event["ok"]
    assert reason in event["reason"] and event["ms"] > 0 and event["model"] == model
    assert event["input_tokens"] == 12 and event["output_tokens"] == 4
    assert result["cost_usd"] == pytest.approx(.00004) and result["budget"]["charged_tokens"] == 32
    assert (result["model_calls"], result["input_tokens"], result["output_tokens"]) == (2, 24, 8)
    assert answer["ok"] and result["answer"] == "Indigo is deep blue." and "PRIVATE-" not in json.dumps(result)
