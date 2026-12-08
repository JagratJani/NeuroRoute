"""Public routing entry point. The Fixed comparison policy always uses one Gemini call."""
import asyncio
import json
import re
from time import perf_counter

import httpx

from nr import adaptive
from nr.context import Context, clarification_reply, resolve
from nr.evidence import EXTRACTIVE_INSTRUCTION, cited_claims, render
from nr.planning import DOCUMENTS


async def fixed(q, invoke, context=None):
    start = perf_counter()
    context = context or Context()
    trace, sources = [], []

    async def step(service, path, payload, label):
        tick = perf_counter()
        event = {"step": label}
        trace.append(event)
        try:
            result = await asyncio.wait_for(invoke(service, path, payload), max(0, 90 - (tick - start)))
            event["ok"] = True
            if path == "/generate":
                event.update({k: result[k] for k in ("model", "input_tokens", "output_tokens", "cost_usd")})
            return result
        except (httpx.HTTPError, TimeoutError) as exc:
            event.update(ok=False, error=type(exc).__name__)
            if isinstance(exc, httpx.HTTPStatusError):
                event["http_status"] = exc.response.status_code
            raise
        finally:
            event["ms"] = round((perf_counter() - tick) * 1000, 1)

    confidence, status, calls = "low", "unresolved", 0
    try:
        docs = q.documents or bool(DOCUMENTS.search(q.text))
        prompt = q.text
        if docs:
            sources = await step("tools", "/retrieve", {"text": context.search(q.text)}, "retrieve")
            instruction = (EXTRACTIVE_INSTRUCTION if context.topic else
                           "Answer using only the supplied passages. Cite source names in square brackets. "
                           "If evidence is insufficient, say INSUFFICIENT.\n")
            prompt = instruction + "Passages: " + json.dumps(sources, ensure_ascii=False) + "\nQuestion: " + q.text
        if q.attachment:
            prompt = ("Use the attached media as evidence. Answer the user's question directly and state "
                      "when the requested detail cannot be determined from the media.\n" + prompt)
        local_action = context.memory.local_action() if context.memory and not q.attachment else ""
        calls = int(not local_action)
        payload = dict(provider="gemini", prompt=prompt, fast_image=False,
                       attachment=q.attachment.model_dump() if q.attachment else None, **context.payload())
        answer = local_action or (await step("inference", "/generate", payload, "gemini answer"))["text"].strip()
        choice = context.memory.resolve(answer) if context.memory and not q.attachment else None
        if choice:
            action, value = choice
            if action in ("saved","clarify"):
                answer = ("[CLARIFY] " if action == "clarify" else "") + value
            else:
                calls += 1
                payload.update(attachment=value.model_dump(), file_context="", prompt="Inspect the selected file. " + prompt)
                answer = (await step("inference", "/generate", payload, "inspect saved file"))["text"].strip()
        clarification = clarification_reply(answer, context.media)
        if docs and context.topic and not clarification:
            answer = render(cited_claims(answer, q.text, sources))
        cited = any("[" + s["source"] + "]" in answer for s in sources)
        uncertain = not answer or bool(re.search(r"\b(insufficient|unsure|uncertain|cannot determine|don't know)\b", answer, re.I))
        if clarification:
            answer, reason = clarification, "The request needs clarification."
        elif not q.attachment and (uncertain or (docs and not cited)):
            answer, reason = "Insufficient evidence to answer.", "Evidence check failed."
        elif uncertain:
            reason = "Gemini reported uncertainty about the attachment."
        else:
            confidence, status = "medium", "answered"
            reason = "Answer cites retrieved passages." if cited else "Single model answer, without independent verification."
    except (httpx.HTTPError, TimeoutError) as exc:
        status, answer, reason = "unavailable", "A required service could not complete this request.", "See the failed step in the execution trace."
        if isinstance(exc, httpx.HTTPStatusError) and calls:
            try:
                detail = exc.response.json().get("detail")
                if isinstance(detail, str):
                    reason = detail
            except (ValueError, AttributeError):
                pass
    return dict(route="fixed", routing_reason="Gemini resolved the reference and inspected the saved file." if calls > 1 else "Fixed uses Gemini.", answer=answer, status=status,
                confidence=confidence, reason=reason, sources=sources, trace=trace, model_calls=calls,
                call_budget=max(1,calls), cost_usd=sum(e["cost_usd"] for e in trace if "model" in e) if all(e.get("cost_usd") is not None for e in trace if e["step"] != "retrieve") else None,
                latency_ms=round((perf_counter() - start) * 1000, 1))


async def execute(q, invoke, *, history=(), limits=None, memory=None):
    tick = perf_counter()
    q, context = resolve(q, history)
    context.memory = memory
    if memory and memory.files and context.clarification.startswith('Please reattach'):
        context.clarification = ''
    if context.clarification:
        return dict(route="clarification", routing_reason="The request needs more information from this chat.",
                    answer=context.clarification, status="unresolved", confidence="low", reason=context.clarification,
                    stop_reason="clarification_needed", sources=[], trace=[], model_calls=0, tool_calls=0,
                    call_budget=0, input_tokens=0, output_tokens=0, cost_usd=0,
                    latency_ms=round((perf_counter() - tick) * 1000, 1))
    if q.mode == "fixed":
        return await fixed(q, invoke, context)
    return await adaptive.execute(q, invoke, limits, context)
