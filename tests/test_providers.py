import asyncio

import httpx
import pytest

from nr import inference
from nr.contracts import Generation


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_provider_accounting(provider, monkeypatch):
    prefix = provider.upper()
    for key, value in {"API_KEY": "test-only", "MODEL": "sample", "INPUT_PER_M": "1", "OUTPUT_PER_M": "2"}.items():
        monkeypatch.setenv(prefix + "_" + key, value)

    def reply(request):
        if provider == "groq":
            assert request.headers["Authorization"] == "Bearer test-only"
            data = {"choices": [{"message": {"content": "Hello"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
        else:
            assert request.headers["x-goog-api-key"] == "test-only"
            data = {"candidates": [{"content": {"parts": [{"text": "Hello"}]}}],
                    "usageMetadata": {"promptTokenCount": 10, "totalTokenCount": 15}}
        return httpx.Response(200, json=data)

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(inference.httpx, "AsyncClient", lambda **kwargs: client)
    r = asyncio.run(inference.generate(Generation(provider=provider, prompt="Hi")))
    assert (r.text, r.input_tokens, r.output_tokens, r.cost_usd) == ("Hello", 10, 5, .00002)
