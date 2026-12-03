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
    fast_image = (
        req.fast_image and req.provider == "gemini" and req.attachment is not None
        and req.attachment.mime.startswith("image/")
    )
    if fast_image:
        model = os.getenv("GEMINI_IMAGE_MODEL") or "gemini-3.5-flash-lite"
    if req.provider == "groq":
        if req.attachment:
            raise HTTPException(422, "Use Gemini for media")
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {"Authorization": "Bearer " + key}
        body = {"model": model, "messages": [{"role": "user", "content": req.prompt}],
                "max_completion_tokens": req.max_output_tokens or 700}
        if model == "openai/gpt-oss-20b" and req.max_output_tokens:
            body["reasoning_effort"] = "low"
    else:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {"x-goog-api-key": key}
        parts = [{"text": req.prompt}]
        if req.attachment:
            parts.append({"inline_data": {"mime_type": req.attachment.mime, "data": req.attachment.data}})
        config = {"maxOutputTokens": req.max_output_tokens or 4096}
        if model == "gemini-3.8-flash":
            config["thinkingConfig"] = {"thinkingLevel": "low"}
        elif model == "gemini-3.5-flash-lite":
            config["thinkingConfig"] = {"thinkingLevel": "minimal"}
        body = {"contents": [{"parts": parts}], "generationConfig": config}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5)) as client:
            response = await client.post(url, headers=headers, json=body)
            response.raise_for_status()
            data = response.json()
        if req.provider == "groq":
            answer = data["choices"][0]["message"]["content"]
            usage = data.get("usage", {})
            inp, out = usage.get("prompt_tokens"), usage.get("completion_tokens")
        else:
            candidate = next(iter(data.get("candidates", [])), {})
            answer = "".join(p.get("text", "") for p in candidate.get("content", {}).get("parts", [])
                             if not p.get("thought"))
            if not answer.strip():
                if candidate.get("finishReason") == "MAX_TOKENS":
                    raise HTTPException(502, "Gemini exhausted its output budget before returning an answer.")
                if candidate.get("finishReason") == "SAFETY" or data.get("promptFeedback", {}).get("blockReason"):
                    raise HTTPException(422, "Gemini blocked this request.")
            usage = data.get("usageMetadata", {})
            inp, total = usage.get("promptTokenCount"), usage.get("totalTokenCount")
            out = total - inp if inp is not None and total is not None else None
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("Empty response")
    except httpx.TimeoutException as exc:
        stage = {"ConnectTimeout": "connecting", "ReadTimeout": "waiting for a response",
                 "WriteTimeout": "sending the request"}.get(type(exc).__name__, "making the request")
        raise HTTPException(504, f"{model} timed out while {stage}.") from exc
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        raise HTTPException(502, f"{req.provider} API returned HTTP {code}.") from exc
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, f"{req.provider} did not return a usable completion") from exc
    rate_prefix = "GEMINI_IMAGE" if fast_image else prefix
    rates = [os.getenv(rate_prefix + suffix) for suffix in ("_INPUT_PER_M", "_OUTPUT_PER_M")]
    cost = None
    if all(rates) and inp is not None and out is not None:
        cost = (inp * float(rates[0]) + out * float(rates[1])) / 1_000_000
    return Completion(text=answer, model=model, input_tokens=inp, output_tokens=out, cost_usd=cost)


@app.get("/health")
def health():
    return {"status": "ok"}
