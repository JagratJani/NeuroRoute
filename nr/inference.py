import os

import httpx
from fastapi import FastAPI, HTTPException

from nr.contracts import Completion, Generation

app = FastAPI(title="NeuroRoute inference")


@app.post("/generate", response_model=Completion)
async def generate(req: Generation):
    prefix = req.provider.upper()
    key = os.getenv(prefix + "_API_KEY")
    model = os.getenv(prefix + "_MODEL")
    if not key or not model:
        raise HTTPException(503, f"Configure {prefix}_API_KEY and {prefix}_MODEL")
    if req.provider == "groq":
        if req.attachment:
            raise HTTPException(422, "Use Gemini for media")
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {"Authorization": "Bearer " + key}
        body = {"model": model, "messages": [{"role": "user", "content": req.prompt}],
                "max_completion_tokens": 700}
    else:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {"x-goog-api-key": key}
        parts = [{"text": req.prompt}]
        if req.attachment:
            parts.append({"inline_data": {"mime_type": req.attachment.mime, "data": req.attachment.data}})
        body = {"contents": [{"parts": parts}], "generationConfig": {"maxOutputTokens": 1800}}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(url, headers=headers, json=body)
            response.raise_for_status()
            data = response.json()
        if req.provider == "groq":
            answer = data["choices"][0]["message"]["content"]
            usage = data.get("usage", {})
            inp, out = usage.get("prompt_tokens"), usage.get("completion_tokens")
        else:
            answer = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]
                             if not p.get("thought"))
            usage = data.get("usageMetadata", {})
            inp, total = usage.get("promptTokenCount"), usage.get("totalTokenCount")
            out = total - inp if inp is not None and total is not None else None
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("Empty response")
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, f"{req.provider} did not return a usable completion") from exc
    rates = [os.getenv(prefix + suffix) for suffix in ("_INPUT_PER_M", "_OUTPUT_PER_M")]
    cost = None
    if all(rates) and inp is not None and out is not None:
        cost = (inp * float(rates[0]) + out * float(rates[1])) / 1_000_000
    return Completion(text=answer, model=model, input_tokens=inp, output_tokens=out, cost_usd=cost)


@app.get("/health")
def health():
    return {"status": "ok"}
