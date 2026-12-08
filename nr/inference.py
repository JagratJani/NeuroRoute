import json
import os

import httpx
from fastapi import FastAPI, HTTPException

from nr.contracts import HISTORY_INSTRUCTION, Completion, Generation
from nr.planning import workflow_output_schema

# https://console.groq.com/docs/structured-outputs#supported-models
STRICT_MODELS = {"openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b", "meta-models/muse-spark-open"}
BEST_EFFORT_MODELS = {"openai/gpt-oss-safeguard-20b"}

app = FastAPI(title="NeuroRoute inference")


@app.post("/generate", response_model=Completion)
async def generate(req: Generation):
    prefix = req.provider.upper()
    key = os.getenv(prefix + "_API_KEY")
    model = os.getenv(prefix + "_MODEL")
    if req.grounded:
        if req.provider != "gemini" or req.attachment:
            raise HTTPException(422, "Search accepts Gemini text requests only.")
        model = os.getenv("GEMINI_SEARCH_MODEL", "gemini-3.5-flash-lite")
        if not model:
            raise HTTPException(503, "Google Search is disabled.")
    if not key or not model:
        raise HTTPException(503, f"Configure {prefix}_API_KEY and {prefix}_MODEL")
    fast_image = (
        req.fast_image and req.provider == "gemini" and req.attachment is not None
        and req.attachment.mime.startswith("image/")
    )
    if fast_image:
        model = os.getenv("GEMINI_IMAGE_MODEL") or "gemini-3.5-flash-lite"
    system = HISTORY_INSTRUCTION + ("\n" + req.file_context if req.file_context else "")
    if req.provider == "groq":
        if req.attachment:
            raise HTTPException(422, "Use Gemini for media")
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {"Authorization": "Bearer " + key}
        messages = []
        if req.history:
            messages.append({"role": "system", "content": system})
            messages.extend({"role": m.role, "content": m.content} for m in req.history)
        messages.append({"role": "user", "content": req.prompt})
        body = {"model": model, "messages": messages,
                "max_completion_tokens": req.max_output_tokens or 700}
        if req.workflow_plan:
            if model in STRICT_MODELS or model in BEST_EFFORT_MODELS:
                body["response_format"] = {"type": "json_schema", "json_schema": {
                    "name": "workflow", "schema": workflow_output_schema(), "strict": model in STRICT_MODELS}}
            else:
                body["response_format"] = {"type": "json_object"}
                messages[-1]["content"] += "\nJSON schema: " + json.dumps(workflow_output_schema())
        if model == "openai/gpt-oss-20b" and req.max_output_tokens:
            body["reasoning_effort"] = "low"
    else:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {"x-goog-api-key": key}
        parts = [{"text": req.prompt}]
        if req.attachment:
            parts.append({"inline_data": {"mime_type": req.attachment.mime, "data": req.attachment.data}})
        config = {"maxOutputTokens": req.max_output_tokens or 4096}
        if req.audio_clues:
            config.update(responseMimeType="application/json", responseSchema={
                "type": "OBJECT", "properties": {"heard": {"type": "STRING"}, "query": {"type": "STRING"},
                                                 "video": {"type": "BOOLEAN"}}, "required": ["heard", "query", "video"]})
        if model == "gemini-3.8-flash":
            config["thinkingConfig"] = {"thinkingLevel": "low"}
        elif model == "gemini-3.5-flash-lite":
            config["thinkingConfig"] = {"thinkingLevel": "minimal"}
        contents = [{"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
                    for m in req.history]
        contents.append({"role": "user", "parts": parts})
        body = {"contents": contents, "generationConfig": config}
        if req.grounded:
            body["tools"] = [{"google_search": {}}]
        if req.history:
            body["systemInstruction"] = {"parts": [{"text": system}]}
    error_headers = {"X-NeuroRoute-Model": model}
    finish_reason = None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5)) as client:
            response = await client.post(url, headers=headers, json=body)
            response.raise_for_status()
            data = response.json()
        if req.provider == "groq":
            reported_model = data.get("model") or model
            usage = data.get("usage", {})
            inp, out = usage.get("prompt_tokens"), usage.get("completion_tokens")
        else:
            reported_model = data.get("modelVersion") or model
            usage = data.get("usageMetadata", {})
            inp, total = usage.get("promptTokenCount"), usage.get("totalTokenCount")
            out = total - inp if inp is not None and total is not None else None
        rate_prefix = "GEMINI_IMAGE" if fast_image else prefix
        rates = [os.getenv(rate_prefix + suffix) for suffix in ("_INPUT_PER_M", "_OUTPUT_PER_M")]
        cost = None
        if all(rates) and inp is not None and out is not None:
            cost = (inp * float(rates[0]) + out * float(rates[1])) / 1_000_000
        error_headers.update({f"X-NeuroRoute-{key}": str(val) for key, val in
                              (("Model", reported_model), ("Input", inp), ("Output", out), ("Cost", cost)) if val is not None})
        if req.provider == "groq":
            choice = data["choices"][0]
            answer = choice["message"].get("content")
            if req.workflow_plan:
                finish_reason = choice.get("finish_reason")
                # Empty content is a completed, metered request. The planner
                # rejects the output after the ledger has recorded its usage.
                answer = answer if isinstance(answer, str) else ""
        else:
            candidate = next(iter(data.get("candidates", [])), {})
            answer = "".join(p.get("text", "") for p in candidate.get("content", {}).get("parts", [])
                             if not p.get("thought"))
            if not answer.strip():
                if candidate.get("finishReason") == "MAX_TOKENS":
                    raise HTTPException(502, "Gemini exhausted its output budget before returning an answer.", headers=error_headers)
                if candidate.get("finishReason") == "SAFETY" or data.get("promptFeedback", {}).get("blockReason"):
                    raise HTTPException(422, "Gemini blocked this request.", headers=error_headers)
        if not (req.workflow_plan and req.provider == "groq") and (not isinstance(answer, str) or not answer.strip()):
            raise ValueError("Empty response")
    except httpx.TimeoutException as exc:
        stage = {"ConnectTimeout": "connecting", "ReadTimeout": "waiting for a response",
                 "WriteTimeout": "sending the request"}.get(type(exc).__name__, "making the request")
        raise HTTPException(504, f"{model} timed out while {stage}.", headers={"X-NeuroRoute-Model": model}) from exc
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        error_headers["X-NeuroRoute-Upstream-Status"] = str(code)
        raise HTTPException(502, f"{req.provider} API returned HTTP {code}.", headers=error_headers) from exc
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, f"{req.provider} did not return a usable completion", headers=error_headers) from exc
    return Completion(text=answer, model=reported_model, input_tokens=inp, output_tokens=out, cost_usd=None if req.grounded else cost,
                      grounding=candidate.get("groundingMetadata", {}) if req.grounded else None,
                      finish_reason=finish_reason)


@app.get("/health")
def health():
    return {"status": "ok"}
