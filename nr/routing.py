import asyncio
import json
import re
from dataclasses import dataclass
from time import perf_counter
from typing import TypedDict

import httpx
from langgraph.graph import END, START, StateGraph

from nr.contracts import Question

DOCUMENTS = re.compile(r"\b(notes|guide|document|handbook|runbook)\b", re.I)
COMPLEX = re.compile(
    r"\b(compare|design|diagnose|trade.?offs?|evaluate|justify|verify|risk|production|"
    r"in detail|detailed|step.by.step|comprehensive)\b", re.I,
)
DIVIDE_TASKS = re.compile(r"(?:[,;]\s*|\s+)(?:and\s+|then\s+)?(?=explain\b|describe\b|design\b)", re.I)
DEFINITION = re.compile(r"^(?:define\b|what\s+is\b|give\s+me\s+the\s+definition\s+of\b)", re.I)
FOLLOW_UP_REFERENCE = re.compile(r"\b(?:it|that|this|those|these|them|the (?:city|country|place|person))\b", re.I)
COUNT_AND_CALCULATE = re.compile(
    r"^(?P<lookup>how many\s+.+?)\s*,?\s+(?:and\s+)?(?:then\s+)?"
    r"multiply\s+(?:it|that|them|the (?:number|count|result))\s+by\s+"
    r"(?P<factor>-?\d{1,9}(?:\.\d{1,9})?)\s*[?.!]?\s*$", re.I,
)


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
    if q.attachment:
        if q.attachment.mime.startswith("image/"):
            return Plan("image", docs, 2, "Try Gemini Flash-Lite, then the general Gemini model if needed.")
        return Plan("media", docs, 1, "Gemini answers directly from the attachment.")
    if docs:
        return Plan("guided", True, 2, "Retrieve passages and check citations before escalating.")
    if complex_task:
        return Plan("reviewed", docs, 2, "A complex question requires a reviewed answer.")
    return Plan("direct", docs, 2, "Start with the fast text model and reserve one call for recovery or review.")


async def execute_leaf(q, invoke, decision=None, *, max_output_tokens=None, deadline=90):
    start = perf_counter()
    decision = decision or plan(q)
    route, docs, budget = decision.route, decision.documents, decision.budget
    trace, sources = [], []
    confidence, status, reason = "low", "unresolved", ""
    answer = ""
    calls = 0

    async def step(service, path, payload, label, limit=90):
        nonlocal calls
        event = {"step": label}
        if path == "/generate":
            if calls >= budget:
                raise RuntimeError("Model call budget exhausted")
            calls += 1
        tick = perf_counter()
        trace.append(event)
        try:
            remaining = max(0, deadline - (tick - start))
            result = await asyncio.wait_for(invoke(service, path, payload), min(limit, remaining))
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

    async def model(provider, prompt, label, limit=90, *, fast_image=False):
        media = q.attachment.model_dump() if q.attachment else None
        payload = dict(provider=provider, prompt=prompt, attachment=media, fast_image=fast_image)
        cap = max_output_tokens
        if cap is None and route == "direct" and provider == "groq" and DEFINITION.match(q.text):
            cap = 256
        if cap:
            payload["max_output_tokens"] = cap
        result = await step("inference", "/generate", payload, label, limit)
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
            if q.attachment:
                prompt = ("Use the attached media as evidence. Answer the user's question directly and state "
                          "when the requested detail cannot be determined from the media.\n" + prompt)
            primary = "gemini" if route in ("fixed", "reviewed", "media", "image") else "groq"
            try:
                if route == "image":
                    answer = await model(primary, prompt, "fast Gemini image answer", limit=12, fast_image=True)
                else:
                    answer = await model(primary, prompt, primary + " answer")
            except (httpx.HTTPError, TimeoutError) as exc:
                if route == "image":
                    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in (502, 504):
                        raise
                    answer = await model(primary, prompt, "Gemini image fallback", limit=35)
                elif primary != "groq" or calls >= budget:
                    raise
                else:
                    primary = "gemini"
                    answer = await model(primary, prompt, "escalate after Groq failure")
            cited = any("[" + s["source"] + "]" in answer for s in sources)
            uncertain = not answer or bool(re.search(r"\b(insufficient|unsure|uncertain|cannot determine|don't know)\b", answer, re.I))
            review = route not in ("fixed", "media", "image") and calls < budget and (
                (docs and not cited) or uncertain or route == "reviewed"
            )
            if review:
                verifier = "gemini" if primary == "groq" or q.attachment or docs else "groq"
                instruction = ("Check the candidate answer. Return JSON only with boolean supported and string answer. "
                               "Give a corrected answer when supported, otherwise set supported to false. "
                               "For document questions require evidence for every claim and cite [source].\n")
                try:
                    raw = await model(verifier, instruction + prompt + "\nCandidate: " + answer,
                                      verifier + " verification", limit=8 if docs else 30)
                    verdict = json.loads(re.sub(r"^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$", "", raw))
                except (httpx.HTTPError, TimeoutError, ValueError):
                    verdict = {}
                if not isinstance(verdict, dict):
                    verdict = {}
                revised = verdict.get("answer")
                supported = verdict.get("supported") is True and isinstance(revised, str) and bool(revised.strip())
                if supported and (not docs or any("[" + s["source"] + "]" in revised for s in sources)):
                    answer, confidence, status, reason = revised, "medium", "answered", "Model review passed."
                else:
                    answer, reason = "Insufficient evidence for a verified answer.", "Review did not establish support."
            elif (uncertain and not q.attachment) or (docs and not cited and not q.attachment):
                answer, reason = "Insufficient evidence to answer.", "Evidence check failed."
            elif uncertain:
                reason = "Gemini reported uncertainty about the attachment."
            else:
                confidence, status = "medium", "answered"
                reason = ("Answer cites retrieved passages." if cited else "Single model answer, without independent verification.")
    except (httpx.HTTPError, TimeoutError) as exc:
        invalid = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 422 and route == "calculator"
        status = "invalid" if invalid else "unavailable"
        answer = "Invalid or unsupported arithmetic." if invalid else "A required service could not complete this request."
        reason = "See the failed step in the execution trace."
        if isinstance(exc, httpx.HTTPStatusError) and trace[-1]["step"] != "retrieve":
            try:
                detail = exc.response.json().get("detail")
            except (ValueError, AttributeError):
                detail = None
            if isinstance(detail, str) and trace[-1]["step"] != "calculator":
                reason = detail
    costs = [e.get("cost_usd") for e in trace if e["step"] not in ("retrieve", "calculator")]
    return dict(route=route, routing_reason=decision.reason, answer=answer, status=status, confidence=confidence, reason=reason,
                sources=sources, trace=trace, model_calls=calls, call_budget=budget,
                cost_usd=sum(costs) if None not in costs else None,
                latency_ms=round((perf_counter()-start)*1000, 1))


class WorkflowState(TypedDict, total=False):
    question: Question
    route: str
    parts: list[str]
    results: list[dict]


def classify(state: WorkflowState):
    q = state["question"]
    if q.mode == "adaptive" and not q.attachment:
        dependent = COUNT_AND_CALCULATE.fullmatch(q.text.strip())
        if dependent:
            return {"route": "lookup_calculate", "parts": [dependent["lookup"], dependent["factor"]]}
        parts = DIVIDE_TASKS.split(q.text.strip(), maxsplit=1)
        if (len(parts) == 2 and DEFINITION.match(parts[0]) and not COMPLEX.search(parts[0])
                and len(parts[0].split()) <= 15 and COMPLEX.search(parts[1])):
            return {"route": "split_answer", "parts": parts}
    return {"route": "single"}


def count_from(result):
    if result["status"] != "answered":
        return None
    return re.fullmatch(r"(0|[1-9]\d{0,11})(?:\s+\[[^\]\n]+\])*", result["answer"].strip())


async def execute(q, invoke):
    start = perf_counter()

    async def run_leaf(question, decision=None, *, cap=None):
        remaining = max(0, 90 - (perf_counter() - start))
        return await execute_leaf(question, invoke, decision, max_output_tokens=cap, deadline=remaining)

    async def single(state: WorkflowState):
        return {"results": [await run_leaf(state["question"])]}

    async def lookup(state: WorkflowState):
        lookup_question = state["parts"][0]
        prompt = (
            lookup_question + "\nReturn a single non-negative integer, without commas, optionally followed by "
            "required citations. If only an approximate answer or an unspecified changing count is known, "
            "say INSUFFICIENT. Do not calculate anything."
        )
        docs = q.documents or bool(DOCUMENTS.search(lookup_question))
        question = q.model_copy(update={"text": prompt, "documents": docs})
        decision = Plan("guided" if docs else "direct", docs, 1, "Resolve the numeric input.")
        result = await run_leaf(question, decision, cap=256)
        return {"results": [result]}

    async def calculate(state: WorkflowState):
        match = count_from(state["results"][0])
        expression = f"{match[1]} * {state['parts'][1]}"
        decision = Plan("calculator", False, 0, "Use the resolved count as the calculator input.", expression)
        result = await run_leaf(q, decision)
        return {"results": [*state["results"], result]}

    async def definition(state: WorkflowState):
        question = q.model_copy(update={"text": state["parts"][0].rstrip(" ,;")})
        docs = plan(question).documents
        question = question.model_copy(update={"text": "Give only the direct answer in one short sentence. "
                                               "Omit examples, bullet points and background.\n" + question.text})
        decision = Plan("guided" if docs else "direct", docs, 1, "Use the fast model for the definition.")
        return {"results": [await run_leaf(question, decision, cap=96)]}

    async def detailed_answer(state: WorkflowState):
        first = state["results"][0]
        follow_up = state["parts"][1]
        docs = q.documents or bool(DOCUMENTS.search(follow_up))
        if first["status"] != "answered":
            if FOLLOW_UP_REFERENCE.search(follow_up):
                return {"results": [first, {
                    **first, "answer": "I couldn't resolve the reference in the follow-up.",
                    "sources": [], "trace": [], "model_calls": 0, "cost_usd": 0,
                }]}
        else:
            follow_up = (
                "Answer the follow-up in detail. Use the preceding answer to identify its subject "
                "when needed. Explain the requested aspects with specific facts and examples.\n\n"
                f"Preceding question: {state['parts'][0]}\n"
                f"Preceding answer: {first['answer']}\n\nFollow-up: {follow_up}"
            )
        question = q.model_copy(update={"text": follow_up})
        decision = Plan("fixed", docs, 1, "Use Gemini for the detailed section.")
        detail = await run_leaf(question, decision)
        failed = detail["trace"][-1] if detail["trace"] else {}
        if (detail["status"] == "unavailable" and failed.get("step") == "gemini answer"
                and failed.get("http_status") in (None, 502, 503, 504)):
            fallback = Plan("guided" if decision.documents else "direct", decision.documents, 1,
                            "Use Groq if Gemini cannot complete the detailed section.")
            retry = await run_leaf(question, fallback, cap=1800)
            for event in retry["trace"]:
                if event["step"] == "groq answer":
                    event["step"] = "groq detailed fallback"
            retry["trace"] = detail["trace"] + retry["trace"]
            retry["model_calls"] += detail["model_calls"]
            retry["cost_usd"] = None
            detail = retry
        if detail["status"] == "answered" and re.search(
            r"\b(?:could|can|would) you (?:please )?(?:specify|clarify|tell me which)\b|"
            r"\b(?:please specify which|forgot to name)\b", detail["answer"][:350], re.I
        ):
            detail.update(status="unresolved", confidence="low", reason="The detailed step requested clarification.")
        return {"results": [first, detail]}

    graph = StateGraph(WorkflowState)
    graph.add_node("classify", classify)
    graph.add_node("single", single)
    graph.add_node("lookup", lookup)
    graph.add_node("calculate", calculate)
    graph.add_node("definition", definition)
    graph.add_node("detailed_answer", detailed_answer)
    graph.add_edge(START, "classify")
    graph.add_conditional_edges("classify", lambda state: state["route"], {
        "single": "single", "lookup_calculate": "lookup", "split_answer": "definition",
    })
    graph.add_conditional_edges("lookup", lambda state: bool(count_from(state["results"][0])),
                                {True: "calculate", False: END})
    graph.add_edge("definition", "detailed_answer")
    for node in ("single", "calculate", "detailed_answer"):
        graph.add_edge(node, END)
    state = await graph.compile().ainvoke({"question": q})
    results = state["results"]
    if state["route"] == "single":
        return results[0]

    succeeded = all(r["status"] == "answered" for r in results)
    if state["route"] == "lookup_calculate":
        routing_reason = "Resolve the count first, then calculate only with a usable integer."
        if len(results) == 1:
            succeeded = False
            answer = "I couldn't establish an exact count, so I skipped multiplication. Provide a dated count or a guide that states it."
        elif succeeded:
            answer = f"Count used: {results[0]['answer']}\n\n{count_from(results[0])[1]} × {state['parts'][1]} = **{results[1]['answer']}**"
        else:
            answer = f"Count used: {results[0]['answer']}\n\n{results[1]['answer']}"
    else:
        routing_reason = "Use a short fast-model call for the definition and a stronger model for the detailed section."
        answer = "\n\n".join(
            f"### {heading}\n{result['answer']}"
            for heading, result in zip(("Short answer", "Detailed explanation"), results)
        )
    status = "answered" if succeeded else "unresolved"
    if not succeeded and any(r["status"] == "unavailable" for r in results):
        status = "unavailable"
    costs = [r["cost_usd"] for r in results]
    sources = {(s["source"], s["text"]): s for r in results for s in r["sources"]}
    return dict(
        route=state["route"], routing_reason=routing_reason, answer=answer,
        status=status, confidence="medium" if succeeded else "low",
        reason="All workflow steps completed." if succeeded else next(
            (r["reason"] for r in results if r["status"] != "answered"), "The count was not an exact integer."
        ),
        sources=list(sources.values()), trace=[event for r in results for event in r["trace"]],
        model_calls=sum(r["model_calls"] for r in results), call_budget=3 if state["route"] == "split_answer" else 1,
        cost_usd=sum(costs) if None not in costs else None, latency_ms=round((perf_counter() - start) * 1000, 1),
    )
