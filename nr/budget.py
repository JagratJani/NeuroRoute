"""One ledger and wall-clock deadline for every Adaptive request."""
import asyncio
import json
import os
from dataclasses import dataclass
from time import perf_counter

import httpx

from nr.context import Context
from nr.contracts import HISTORY_INSTRUCTION
from nr.planning import workflow_output_schema


class Exhausted(Exception):
    pass


@dataclass(frozen=True)
class Limits:
    calls: int
    tokens: int
    seconds: float

    @classmethod
    def configured(cls):
        return cls(int(os.getenv("ADAPTIVE_MAX_CALLS", "4")), int(os.getenv("ADAPTIVE_MAX_TOKENS", "24000")),
                   float(os.getenv("ADAPTIVE_MAX_SECONDS", "90")))


class Ledger:
    def __init__(self, invoke, limits, context=None):
        self.invoke = invoke
        self.limits = limits
        self.start = perf_counter()
        self.trace = []
        self.calls = self.tools = self.charged = 0
        self.step_id = "planning"
        self.context = context or Context()

    def remaining(self):
        remaining = self.limits.seconds - (perf_counter() - self.start)
        if remaining <= 0:
            raise Exhausted("Elapsed-time budget exhausted.")
        return remaining

    async def request(self, service, path, body, label, timeout=None, reason=None):
        remaining = self.remaining()
        timeout = min(timeout or remaining, remaining)
        event = {"id": self.step_id, "step": label, "reason": reason, "ok": False}
        tick = perf_counter()
        self.trace.append(event)
        if service == "tools":
            self.tools += 1
        else:
            self.calls += 1
            event["provider"] = body["provider"]
            event["max_output_tokens"] = body["max_output_tokens"]
        timer = asyncio.timeout(timeout)
        try:
            async with timer:
                reply = await self.invoke(service, path, body)
            event["ok"] = True
            if service == "inference":
                if body.get("grounded"):
                    event["grounding"] = {"groundingMetadata": reply.get("grounding") or {}}
                event.update({k: reply.get(k) for k in ("model", "input_tokens", "output_tokens", "cost_usd")})
                if body.get("workflow_plan"):
                    event["provider_status"] = "completed"
                    if reply.get("finish_reason") in ("stop", "length", "content_filter"):
                        event["finish_reason"] = reply["finish_reason"]
            return reply
        except (httpx.HTTPError, TimeoutError) as e:
            event["error"] = type(e).__name__
            if isinstance(e, httpx.HTTPStatusError):
                event["http_status"] = e.response.status_code
                if service == "inference":
                    headers = e.response.headers
                    event["model"] = headers.get("X-NeuroRoute-Model")
                    for key, header, conversion in (("input_tokens", "Input", int), ("output_tokens", "Output", int),
                                                    ("cost_usd", "Cost", float), ("upstream_status", "Upstream-Status", int)):
                        if (raw := headers.get("X-NeuroRoute-" + header)) is not None:
                            event[key] = conversion(raw)
            if isinstance(e, TimeoutError) and (
                (timer.expired() and timeout == remaining) or perf_counter() - self.start >= self.limits.seconds
            ):
                raise Exhausted("Elapsed-time budget exhausted during " + label + ".") from e
            raise
        finally:
            event["ms"] = round(1000 * (perf_counter() - tick), 1)

    async def model(self, provider, prompt, label, cap=700, attachment=None, fast_image=False, timeout=None, reason=None,
                    *, workflow_plan=False, grounded=False, audio_clues=False):
        self.remaining()
        if self.calls >= self.limits.calls:
            raise Exhausted("Model-call budget exhausted before " + label + ".")
        # Reserve prompt bytes conservatively plus message framing. Media estimates are reconciled with usage.
        input_reserve = len(prompt.encode()) + 32
        if self.context.memory:
            input_reserve += len(self.context.memory.prompt().encode())
        if workflow_plan:
            input_reserve += len(json.dumps(workflow_output_schema()).encode())
        if self.context.messages:
            input_reserve += len(HISTORY_INSTRUCTION.encode()) + sum(len(m.content.encode()) + 12 for m in self.context.messages)
        if attachment:
            input_reserve += 4096 if attachment.mime.startswith("image") else 32 + len(attachment.data) // 100
        cap = min(cap, self.limits.tokens - self.charged - input_reserve)
        if cap < 32:
            raise Exhausted("Token budget exhausted before " + label + ".")
        reservation = input_reserve + cap
        self.charged += reservation
        before = len(self.trace)
        try:
            result = await self.request("inference", "/generate", {
                "provider": provider, "prompt": prompt, "max_output_tokens": cap,
                "attachment": attachment.model_dump() if attachment else None, "fast_image": fast_image,
                **({} if grounded else self.context.payload()),
                **({"audio_clues": True} if audio_clues else {}),
                **({"grounded": True} if grounded else {}),
                **({"workflow_plan": True} if workflow_plan else {}),
            }, label, timeout, reason)
        finally:
            event = self.trace[-1] if len(self.trace) > before else {}
            if not event:
                self.charged -= reservation
            inp, out = event.get("input_tokens"), event.get("output_tokens")
            if inp is not None and out is not None:
                self.charged += inp + out - reservation
        return result["text"].strip()

    def metrics(self):
        models = [s for s in self.trace if "provider" in s]
        def total(key):
            return sum(s[key] for s in models) if all(s.get(key) is not None for s in models) else None
        ms = round(1000 * (perf_counter() - self.start), 1)
        return dict(trace=self.trace, call_budget=self.limits.calls, model_calls=self.calls, tool_calls=self.tools,
                    input_tokens=total("input_tokens"), output_tokens=total("output_tokens"),
                    cost_usd=total("cost_usd"), latency_ms=ms,
                    budget=dict(charged_tokens=self.charged, token_limit=self.limits.tokens,
                                elapsed_ms=ms, time_limit_ms=self.limits.seconds * 1000))
