import asyncio
import json
import re
from dataclasses import dataclass
from time import perf_counter

import httpx

from nr.contracts import Question

DOCUMENTS = re.compile(r"\b(notes|guide|document|handbook|runbook)\b", re.I)
COMPLEX = re.compile(r"\b(compare|design|diagnose|trade.?offs?|evaluate|justify|verify|risk|production)\b", re.I)


@dataclass(frozen=True)
class Plan:
    route: str
    documents: bool
    budget: int
    reason: str
    expression: str = ""


def plan(q: Question):
    docs = q.documents or bool(DOCUMENTS.search(q.text))
    expr = re.sub(r"^(what is|calculate|compute)\s+", "", q.text.strip(), flags=re.I).rstrip("?").strip()
    arithmetic = len(expr) <= 200 and re.fullmatch(r"[\d.() +*/-]+", expr) and re.search(r"\d", expr)
    if arithmetic and not docs and not q.attachment and q.mode == "adaptive":
        return Plan("calculator", False, 0, "Arithmetic can be evaluated locally.", expr)
    complex_task = bool(COMPLEX.search(q.text) or len(q.text.split()) > 75)
    if q.mode == "fixed":
        return Plan("fixed", docs, 1, "Baseline uses Gemini once.")
    if q.attachment or complex_task:
        return Plan("reviewed", docs, 2, "Media input or a complex question requires a reviewed answer.")
    return Plan("direct", docs, 2, "Start with the fast text model and reserve one call for recovery or review.")


async def execute(q, invoke):
    start = perf_counter()
    decision = plan(q)
    route, docs, budget = decision.route, decision.documents, decision.budget
    trace, sources = [], []
    confidence, status, reason = "low", "unresolved", ""
    answer = ""
    calls = 0

    async def step(service, path, payload, label):
        nonlocal calls
        event = {"step": label}
        if path == "/generate":
            if calls >= budget:
                raise RuntimeError("Model call budget exhausted")
            calls += 1
        tick = perf_counter()
        trace.append(event)
        try:
            remaining = max(0, 90 - (tick - start))
            result = await asyncio.wait_for(invoke(service, path, payload), remaining)
            event["ok"] = True
            if path == "/generate":
                event.update({k: result[k] for k in ("model", "input_tokens", "output_tokens", "cost_usd")})
            return result
        except (httpx.HTTPError, TimeoutError) as exc:
            event["ok"] = False
            event["error"] = type(exc).__name__
            if isinstance(exc, httpx.HTTPStatusError):
                event["http_status"] = exc.response.status_code
            raise
        finally:
            event["ms"] = round((perf_counter() - tick) * 1000, 1)

    async def model(provider, prompt, label):
        media = q.attachment.model_dump() if q.attachment else None
        result = await step("inference", "/generate", dict(provider=provider, prompt=prompt, attachment=media), label)
        return result["text"].strip()

    try:
        if route == "calculator":
            result = await step("tools", "/calculate", {"text": decision.expression}, "calculator")
            answer, confidence, status, reason = str(result["result"]), "high", "answered", "Arithmetic evaluated successfully."
        else:
            if docs:
                sources = await step("tools", "/retrieve", {"text": q.text}, "retrieve")
            context = json.dumps(sources, ensure_ascii=False)
            prompt = q.text
            if docs:
                prompt = ("Answer using only the supplied passages. Cite source names in square brackets. "
                          "If evidence is insufficient, say INSUFFICIENT.\nPassages: " + context + "\nQuestion: " + q.text)
            primary = "gemini" if route in ("fixed", "reviewed") else "groq"
            try:
                answer = await model(primary, prompt, primary + " answer")
            except (httpx.HTTPError, TimeoutError):
                if primary != "groq" or route == "fixed":
                    raise
                primary = "gemini"
                answer = await model(primary, prompt, "escalate after Groq failure")
            cited = any("[" + s["source"] + "]" in answer for s in sources)
            uncertain = not answer or bool(re.search(r"\b(insufficient|unsure|uncertain|cannot determine|don't know)\b", answer, re.I))
            review = route != "fixed" and calls < budget and (docs or uncertain or route == "reviewed")
            if review:
                verifier = "gemini" if primary == "groq" or q.attachment or docs else "groq"
                instruction = ("Check the candidate answer. Return JSON only with boolean supported and string answer. "
                               "Give a corrected answer when supported, otherwise set supported to false. "
                               "For document questions require evidence for every claim and cite [source].\n")
                raw = await model(verifier, instruction + prompt + "\nCandidate: " + answer, verifier + " verification")
                try:
                    verdict = json.loads(re.sub(r"^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$", "", raw))
                except ValueError:
                    verdict = {}
                if not isinstance(verdict, dict):
                    verdict = {}
                revised = verdict.get("answer")
                supported = verdict.get("supported") is True and isinstance(revised, str) and bool(revised.strip())
                if supported and (not docs or any("[" + s["source"] + "]" in revised for s in sources)):
                    answer, confidence, status, reason = revised, "medium", "answered", "Model review passed."
                else:
                    answer, reason = "Insufficient evidence for a verified answer.", "Review did not establish support."
            elif uncertain or (docs and (not cited or (route != "fixed" and calls >= budget))):
                answer, reason = "Insufficient evidence to answer.", "Evidence check failed."
            else:
                confidence, status, reason = "medium", "answered", "Single model answer, without independent verification."
    except (httpx.HTTPError, TimeoutError) as exc:
        invalid = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 422 and route == "calculator"
        status = "invalid" if invalid else "unavailable"
        answer = "Invalid or unsupported arithmetic." if invalid else "A required service could not complete this request."
        reason = "See the failed step in the execution trace."
    costs = [e.get("cost_usd") for e in trace if e["step"] not in ("retrieve", "calculator")]
    return dict(route=route, routing_reason=decision.reason, answer=answer, status=status, confidence=confidence, reason=reason,
                sources=sources, trace=trace, model_calls=calls, call_budget=budget,
                cost_usd=sum(costs) if None not in costs else None,
                latency_ms=round((perf_counter()-start)*1000, 1))
