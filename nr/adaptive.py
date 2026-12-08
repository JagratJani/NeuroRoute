import json
import re
from dataclasses import asdict, dataclass, field
from time import perf_counter
from typing import TypedDict

import httpx
from nr import audio
from langgraph.graph import END, START, StateGraph

from nr.budget import Exhausted, Ledger, Limits
from nr.context import clarification_reply
from nr.evidence import EXTRACTIVE_INSTRUCTION, OWNER, TIME, cited_claims, entities, explicit_fact, json_reply, quantity, relevant, render
from nr.planning import DEFINITION, Workflow, estimate

UNCERTAIN = re.compile(r"\b(insufficient|unsure|uncertain|cannot determine|don't know)\b", re.I)
FAILURES = (httpx.HTTPError, TimeoutError)


class Stop(Exception):
    def __init__(self, kind, reason, status="unresolved"):
        self.kind, self.reason, self.status = kind, reason, status


@dataclass
class Value:
    text: str = ""
    number: str = ""
    refs: list = field(default_factory=list)
    passages: list = field(default_factory=list)
    unit: str = ""


class Session:
    def __init__(self, question, invoke, limits, context=None):
        self.q = question
        self.ledger = Ledger(invoke, limits or Limits.configured(), context)
        self.decision = estimate(question)
        self.audio_lookup = bool(self.ledger.context.song or (self.decision.route == "media" and audio.intent(question.text)))
        self.suggestions = ""
        if self.audio_lookup:
            self.decision.route = "audio_lookup"
            self.decision.reason = "Identify the recording or find public sources using audio clues."
        if self.decision.route == "calculator":
            self.ledger.limits = Limits(0, self.ledger.limits.tokens, self.ledger.limits.seconds)
        self.plan = self.decision.workflow
        self.values = {}
        self.executed = []
        self.sources = []
        self.reasons = []
        self.stop = None
        self.cursor = 0

    async def prepare(self):
        if not self.decision.synthesize:
            return
        prompt = ("Plan this request as JSON with a steps array. The executor displays the outputs itself. "
                  "For a private calculation, retrieve once with no dependencies, extract each named field with "
                  "quantity, then end at calculate. Never append an answer step to a calculation. Quantity input "
                  "is the field name alone. An optional interpret step with input percent may follow a percentage. "
                  "For a public question, answer directly, then use answer for a dependent public follow-up. "
                  "Never use retrieve to look up public information. Use count for an exact integer and review "
                  "for an uncertainty. Each step must contribute to the last result. Examples:\n"
                  '{"steps":[{"id":"facts","op":"retrieve","input":"east and west demand","depends_on":[]},'
                  '{"id":"a","op":"quantity","input":"east demand","depends_on":["facts"]},'
                  '{"id":"b","op":"quantity","input":"west demand","depends_on":["facts"]},'
                  '{"id":"difference","op":"calculate","input":"v0 - v1","depends_on":["a","b"]}]}\n'
                  '{"steps":[{"id":"city","op":"answer","input":"Identify the capital of Italy","depends_on":[]},'
                  '{"id":"river","op":"answer","input":"Name the river through that city","depends_on":["city"]}]}\n'
                  "Use at most eight steps. Every step requires id, op, input, and depends_on. "
                  "All dependencies must name earlier steps. Use count for an exact integer and evidence "
                  "to select passage-supported claims.\nQuestion: " + self.q.text)
        try:
            raw = await self.ledger.model("groq", prompt, "plan workflow", cap=900, workflow_plan=True)
        except (Exhausted, *FAILURES, ValueError):
            self.reasons.append("Planning fallback. The planner call could not complete. Using the bounded local plan.")
            return

        event = self.ledger.trace[-1]
        if event.get("finish_reason") == "length":
            reason = "Planner output reached the token limit."
        elif event.get("finish_reason") == "content_filter":
            reason = "The provider filtered the planner output."
        elif not raw:
            reason = "The planner returned empty content."
        else:
            try:
                candidate = Workflow.model_validate(json_reply(raw))
                self.validate_plan(candidate)
            except (json.JSONDecodeError, RecursionError):
                reason = "The planner returned malformed JSON."
            except (ValueError, TypeError):
                reason = "The plan failed workflow or dependency validation."
            else:
                self.plan = candidate
                event["plan_status"] = "accepted"
                return

        event.update(ok=False, plan_status="rejected", reason=reason)
        self.reasons.append(f"Planning fallback. {reason} Using the bounded local plan.")

    def validate_plan(self, candidate):
        ops = {s.op for s in candidate.steps}
        if self.decision.needs.retrieval and (not ops <= {"retrieve", "evidence", "quantity", "calculate", "interpret"}
                                              or candidate.steps[0].op != "retrieve"):
            raise ValueError("The plan must ground private facts in retrieved passages")
        if self.decision.needs.arithmetic and "calculate" not in ops:
            raise ValueError("A numeric dependency needs a calculation")
        if self.decision.needs.retrieval:
            constants = set(re.findall(r"\b\d+(?:\.\d+)?\b", self.q.text)) | {"100", "1"}
            for s in candidate.steps:
                if s.op == "calculate" and (not s.depends_on or
                        not set(re.findall(r"\b\d+(?:\.\d+)?\b", s.input)) <= constants):
                    raise ValueError("Private quantities must come from retrieved passages")
        if self.decision.needs.verification and not self.decision.needs.retrieval and "review" not in ops:
            raise ValueError("The requested verification is missing")
        if candidate.steps[-1].op == "retrieve":
            raise ValueError("A search alone cannot answer the question")
        needed = {candidate.steps[-1].id}
        for s in reversed(candidate.steps):
            if s.id not in needed:
                raise ValueError("Plan includes an unused step")
            needed.update(s.depends_on)

    def parents(self, s):
        return [self.values[d] for d in s.depends_on]

    async def retrieve(self, s):
        query = self.ledger.context.search(s.input)
        passages = await self.ledger.request("tools", "/retrieve", {"text": query}, "retrieve")
        selected = [p for p in passages if relevant(query, p)]
        self.sources.extend(p for p in selected if p not in self.sources)
        if not selected:
            raise Stop("missing_evidence", "Insufficient evidence. No relevant passage was retrieved.")
        return Value(passages=selected)

    async def quantity(self, s):
        number, unit, source = quantity(s.input, self.parents(s)[0].passages)
        if number is None:
            # Still inspect independent quantities for a supported partial answer.
            return Value()
        return Value(render([source]), number, [source], unit=unit)

    async def model(self, *args, **kwargs):
        raw = await self.ledger.model(*args, **kwargs)
        clarification = clarification_reply(raw, self.ledger.context.media)
        if clarification:
            raise Stop("clarification_needed", clarification)
        return raw

    async def evidence(self, s):
        passages = self.parents(s)[0].passages
        subject = " ".join(sorted(entities(self.ledger.context.topic)))
        refs = explicit_fact(f"{s.input} {subject}", passages) if not self.q.attachment else None
        if refs is None:
            instruction = (EXTRACTIVE_INSTRUCTION +
                           f"Question: {s.input}\nPassages: {json.dumps(passages, ensure_ascii=False)}")
            provider = "gemini" if self.q.attachment else "groq"
            try:
                raw = await self.model(provider, instruction, provider + " answer", attachment=self.q.attachment)
            except FAILURES:
                if self.q.attachment:
                    raise
                why = "Groq failed during evidence selection. Gemini can inspect the same passages."
                self.reasons.append(why)
                provider = "gemini"
                raw = await self.model(provider, instruction, "gemini fallback", reason=why)
            refs = cited_claims(raw, s.input, passages)
            needs_review = not refs or not OWNER.search(s.input) or self.q.attachment
            if needs_review:
                try:
                    refusal = json_reply(raw).get("supported") is False
                except (ValueError, AttributeError):
                    refusal = False
                if not refusal:
                    why = ("Check whether the selected sentences answer every part of the question. Reject a topical "
                           "mention that does not state the requested fact." if refs else
                           "Candidate lacks a verifiable answer span for the requested fact.")
                    self.reasons.append(why)
                    verifier = "gemini" if provider == "groq" or self.q.attachment else "groq"
                    try:
                        raw = await self.model(verifier, instruction + "\n" + why + "\nCandidate: " + raw,
                                                      verifier + " verification", timeout=8, reason=why,
                                                      attachment=self.q.attachment)
                    except Exhausted:
                        if refs:
                            self.values[s.id] = Value(render(refs), refs=refs)
                        raise
                    refs = cited_claims(raw, s.input, passages)
        if not refs:
            if TIME.search(s.input) and "failover" in s.input.lower():
                raise Stop("missing_evidence", "Insufficient evidence. The retrieved passages do not establish an exact failover time.")
            raise Stop("missing_evidence", "Insufficient evidence. The retrieved passages do not establish the requested fact.")
        return Value(render(refs), refs=refs)

    async def count(self, s):
        raw = await self.model("groq", s.input + "\nReturn a single exact non-negative integer. "
                                      "For an approximate or changing count say INSUFFICIENT.", "groq lookup", cap=256)
        if not re.fullmatch(r"(0|[1-9]\d{0,11})", raw):
            raise Stop("missing_evidence", "An exact count is missing. I skipped multiplication.")
        return Value(raw, raw)

    async def calculate(self, s):
        expr = s.input
        units = {v.unit for v in self.parents(s) if v.refs}
        if len(units) > 1:
            raise Stop("incompatible_units", "The documented quantities use different units. A conversion is required.")
        for i, parent in enumerate(self.parents(s)):
            expr = re.sub(rf"\bv{i}\b", parent.number, expr)
        result = await self.ledger.request("tools", "/calculate", {"text": expr}, "calculator")
        number = str(result["result"])
        return Value(f"{expr} = {number}" if s.depends_on else number, number)

    async def interpret(self, s):
        pct = float(self.parents(s)[0].number)
        calc = next(p for p in self.plan.steps if p.id == s.depends_on[0])
        if len(calc.depends_on) == 2 and re.fullmatch(r"(?:100\*v0/v1|v0/v1\*100)", calc.input.replace(" ", "")):
            labels = {p.id: p.input for p in self.plan.steps}
            part, base = [labels[d] for d in calc.depends_on]
            return Value(f"{part.capitalize()} is **{pct:g}% of {base}**. For every 100 units of {base}, "
                         f"{part} provides {pct:g} units.")
        return Value(f"The calculated share is {pct:g} per 100 ({pct:g}%).")

    async def answer(self, s):
        if self.audio_lookup:
            return Value(await audio.lookup(self))
        parents = self.parents(s)
        split = self.decision.route == "split_answer"
        primary = "gemini" if self.q.attachment or (split and parents) or self.decision.route == "reviewed" else "groq"
        prompt = s.input
        if parents:
            prompt = "\n".join("Preceding answer: " + p.text for p in parents) + "\nFollow-up: " + prompt
        elif split:
            prompt = "Answer in one short sentence.\n" + prompt
        if self.q.attachment:
            prompt = "Use the attached media. State when a requested detail cannot be determined.\n" + prompt
        fast_image = self.decision.route == "image"
        label = "fast Gemini image answer" if fast_image else primary + " answer"
        cap = 1800 if self.decision.needs.depth == "detailed" else 700
        if split and not parents:
            cap = 96
        elif self.decision.needs.depth == "short" and primary == "groq" and DEFINITION.match(s.input):
            cap = 256
        memory = self.ledger.context.memory
        local_action = memory.local_action() if memory and not self.q.attachment else ""
        try:
            raw = local_action or await self.model(primary, prompt, label, cap, self.q.attachment, fast_image,
                                          timeout=12 if fast_image else None)
        except FAILURES as exc:
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 422:
                raise
            if self.q.attachment and not fast_image:
                raise
            why = "Initial provider attempt failed. A fallback may still resolve the request."
            self.reasons.append(why)
            primary = "gemini" if fast_image or primary == "groq" else "groq"
            label = ("Gemini image fallback" if fast_image else
                     "groq detailed fallback" if split and parents else primary + " fallback")
            raw = await self.model(primary, prompt, label, cap, self.q.attachment, reason=why)
        choice = memory.resolve(raw) if memory and not self.q.attachment else None
        if choice:
            action, value = choice
            if action == "clarify":
                raise Stop("clarification_needed", value)
            if action == "saved":
                return Value(value)
            self.ledger.context.memory = None  # This pass already has the selected evidence.
            self.q = self.q.model_copy(update={"attachment":value})
            if action == "MUSIC":
                self.audio_lookup = True
                self.decision.route = "audio_lookup"
                self.decision.reason = "The request refers to a saved recording."
                return Value(await audio.lookup(self, identify=True))
            return Value(await self.model("gemini", "Use the selected attachment as evidence. " + prompt,
                                          "inspect saved file", cap, value))
        if UNCERTAIN.search(raw) and not any(p.op == "review" and s.id in p.depends_on for p in self.plan.steps):
            if self.q.attachment:
                raise Stop("uncertain_media", raw)
            return await self.verdict(prompt, raw, "The candidate explicitly expressed uncertainty.", primary)
        return Value(raw)

    async def verdict(self, question, candidate, why, primary):
        provider = "gemini" if primary == "groq" else "groq"
        self.reasons.append(why)
        prompt = ("Check the specified uncertainty. Return JSON with boolean supported and corrected string answer. "
                  f"Reject if you cannot justify an answer.\nCheck: {why}\nQuestion: {question}\nCandidate: {candidate}")
        raw = await self.model(provider, prompt, provider + " verification", reason=why)
        try:
            verdict = json_reply(raw)
            if verdict["supported"] is True and isinstance(verdict["answer"], str) and verdict["answer"].strip():
                return Value(verdict["answer"].strip())
        except (ValueError, KeyError, TypeError):
            pass
        raise Stop("verification_rejected", "Review did not establish support for the candidate answer.")

    async def review(self, s):
        primary = next(e["provider"] for e in reversed(self.ledger.trace) if "provider" in e)
        return await self.verdict(s.input, self.parents(s)[0].text, s.input, primary)

    async def perform(self):
        s = self.plan.steps[self.cursor]
        tick = perf_counter()
        event = {"id": s.id, "op": s.op}
        self.executed.append(event)
        self.ledger.step_id = s.id
        try:
            self.ledger.remaining()
            missing = [p.input for p in self.plan.steps if p.id in s.depends_on and p.op == "quantity"
                       and not self.values[p.id].number]
            if missing:
                event["outcome"] = "skipped"
                raise Stop("missing_evidence", "Missing or conflicting evidence for " + ", ".join(missing)
                           + ". The dependent calculation was skipped.")
            self.values[s.id] = await getattr(self, s.op)(s)
            if s.op == "quantity" and not self.values[s.id].number:
                event["outcome"] = "missing"
                if s is self.plan.steps[-1]:
                    raise Stop("missing_evidence", "Missing or conflicting evidence for " + s.input + ".")
            else:
                event["outcome"] = "completed"
        except Stop as exc:
            self.stop = exc
        except Exhausted as exc:
            self.stop = Stop("budget_exhausted", str(exc))
        except FAILURES as exc:
            invalid = s.op == "calculate" and isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 422
            reason = "Invalid or unsupported arithmetic." if invalid else "A required service failed during " + s.op + "."
            if self.decision.route == "lookup_calculate" and s.op == "count":
                reason += " I skipped multiplication."
            self.stop = Stop("invalid_arithmetic" if invalid else "provider_failure", reason,
                             "invalid" if invalid else "unavailable")
        finally:
            event.setdefault("outcome", "stopped")
            event["ms"] = round((perf_counter() - tick) * 1000, 1)
            if self.stop:
                event["reason"] = self.stop.reason
            self.cursor += 1

    def result(self):
        steps = self.plan.steps
        refs = [ref for value in self.values.values() for ref in value.refs]
        parts = []
        if refs:
            parts.append(render([r for i, r in enumerate(refs) if r not in refs[:i]]))
        for s in steps:
            v = self.values.get(s.id)
            if not v or not v.text or v.refs or s.op == "retrieve":
                continue
            if any(p.op == "review" and s.id in p.depends_on for p in steps):
                continue
            if self.decision.route == "split_answer":
                parts.append(("### Short answer\n" if not s.depends_on else "### Detailed explanation\n") + v.text)
            else:
                parts.append(v.text)
        local = self.decision.route == "calculator"
        reason = ("Arithmetic evaluated successfully." if local else
                  "The answer quotes the supporting passages." if refs else
                  "A second model reviewed the answer." if steps[-1].op == "review" else
                  "The requested steps completed without an independent source check.")
        if (not self.stop and self.decision.needs.retrieval and self.decision.needs.arithmetic
                and self.decision.synthesize and not any(s.op == "calculate" for s in steps)):
            self.stop = Stop("missing_evidence", "The passages do not establish the inputs to a validated calculation.")
        if self.stop:
            reason = self.stop.reason
            parts.append(reason)
        planned = [s.model_dump() for s in steps]
        metrics = self.ledger.metrics()
        if any(e["step"] == "AudD recognition" for e in self.ledger.trace):
            metrics["cost_usd"] = None
        if self.audio_lookup:
            if any(e["step"] in ("AudD recognition", "YouTube Data API search") for e in self.ledger.trace):
                metrics["cost_usd"] = None
            if not self.stop:
                reason = "Recording recognition and cited search findings are reported separately."
                if not self.sources and not self.recognized:
                    self.stop = Stop("no_match", "No reliable match.")
        return dict(route=self.decision.route, routing_reason=self.decision.reason, needs=asdict(self.decision.needs),
                    **({"search_suggestions": self.suggestions} if self.suggestions else {}),
                    **({"recognized_song": self.recognized_song} if hasattr(self, "recognized_song") else {}),
                    planned_steps=planned, executed_steps=self.executed, decisions=self.reasons, evidence=refs,
                    stop_reason=self.stop.kind if self.stop else "accepted", reason=reason,
                    confidence="low" if self.stop else "high" if local or refs else "medium",
                    status=self.stop.status if self.stop else "answered", answer="\n\n".join(parts),
                    sources=self.sources, **metrics)


class State(TypedDict):
    session: Session


async def prepare(state):
    await state["session"].prepare()
    return state


async def perform(state):
    await state["session"].perform()
    return state


def next_step(state):
    session = state["session"]
    return END if session.stop or session.cursor >= len(session.plan.steps) else "perform"


graph = StateGraph(State)
graph.add_node("prepare", prepare)
graph.add_node("perform", perform)
graph.add_edge(START, "prepare")
graph.add_edge("prepare", "perform")
graph.add_conditional_edges("perform", next_step, ["perform", END])
WORKFLOW = graph.compile()


async def execute(question, invoke, limits=None, context=None):
    session = Session(question, invoke, limits, context)
    await WORKFLOW.ainvoke({"session": session})
    return session.result()
