"""Estimate request needs locally and compile bounded, typed data dependencies."""
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nr.contracts import Question

DOCUMENTS = re.compile(r"\b(notes|guide|document|handbook|runbook)\b", re.I)
DEPTH = re.compile(r"\b(in detail|detailed|comprehensive|in depth|step.by.step|everything)\b", re.I)
VERIFY = re.compile(r"\b(verify|validate|audit|diagnose|justify|cross.check)\b", re.I)
RATIO = re.compile(r"\b(percent(?:age)?|fraction|proportion|share)\b|%", re.I)
DEFINITION = re.compile(r"^(?:define\b|what\s+is\b|give\s+me\s+the\s+definition\s+of\b)", re.I)
DIVIDE_TASKS = re.compile(r"(?:[,;]\s*|\s+)(?:and\s+|then\s+)?(?=explain\b|describe\b|design\b)", re.I)
COUNT = re.compile(r"^(how many\s+.+?)\s*,?\s+(?:and\s+)?(?:then\s+)?multiply\s+"
                   r"(?:it|that|them|the (?:number|count|result))\s+by\s+(-?\d{1,9}(?:\.\d{1,9})?)\s*[?.!]?$", re.I)
EXPRESSION = re.compile(r"(?=.*\d)[\d.() +*/-]{1,200}\Z")
SEQUENCE = re.compile(r"\S[\s,;]+then\s+\w|\b(?:using|based on) (?:that|the result)\b|"
                      r"\band (?:use|multiply|divide) (?:it|that|the result)\b", re.I)
Op = Literal["retrieve", "evidence", "quantity", "count", "calculate", "interpret", "answer", "review"]


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,30}$")
    op: Op
    input: str = Field(min_length=1, max_length=6000)
    depends_on: list[str] = Field(max_length=6)


class Workflow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[Step] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def validate_edges(self):
        previous = {}
        for s in self.steps:
            deps = s.depends_on
            if (s.id in previous or len(deps) != len(set(deps)) or any(d not in previous for d in deps)):
                raise ValueError("IDs must be unique and dependencies must refer to earlier steps")
            parents = [previous[d] for d in deps]
            if s.op == "retrieve" and deps:
                raise ValueError("Search requires a question")
            if s.op in ("evidence", "quantity") and parents != ["retrieve"]:
                raise ValueError("Evidence requires one retrieval result")
            if s.op == "interpret" and (parents != ["calculate"] or s.input != "percent"):
                raise ValueError("Percent interpretation requires a calculation")
            if s.op == "review" and parents != ["answer"]:
                raise ValueError("Review requires a candidate")
            if s.op == "answer" and any(op not in ("answer", "count") for op in parents):
                raise ValueError("Document and numeric results require grounded operations")
            if s.op == "count" and deps:
                raise ValueError("External lookup must be independent")
            if s.op == "calculate":
                refs = {int(i) for i in re.findall(r"\bv(\d+)\b", s.input)}
                expr = re.sub(r"\bv\d+\b", "1", s.input)
                if (not EXPRESSION.fullmatch(expr) or refs != set(range(len(deps)))
                        or any(p not in ("count", "quantity", "calculate") for p in parents)):
                    raise ValueError("Use arithmetic with one placeholder vN per numeric dependency")
            previous[s.id] = s.op
        return self


def step(key, op, arg, *parents):
    return Step(id=key, op=op, input=arg, depends_on=list(parents))


@lru_cache(maxsize=1)
def workflow_output_schema():
    """Project the execution contract onto Groq's strict object/array/string subset."""
    schema = Workflow.model_json_schema()

    def wire(node):
        if "$ref" in node:
            return wire(schema["$defs"][node["$ref"].split("/")[-1]])
        kind = node["type"]
        if kind == "object":
            fields = node["properties"]
            if node.get("additionalProperties") is not False or set(node.get("required", [])) != set(fields):
                raise ValueError("Strict workflow objects must be closed and require all fields.")
            return dict(type=kind, properties={k: wire(v) for k, v in fields.items()},
                        additionalProperties=False, required=list(fields))
        if kind == "array":
            return dict(type=kind, items=wire(node["items"]))
        if kind == "string":
            return {"type": kind, **({"enum": node["enum"]} if "enum" in node else {})}
        raise ValueError("Unsupported strict workflow field type.")

    # Size limits, ID patterns and semantic dependencies are checked locally.
    return wire(schema)


@lru_cache(maxsize=1)
def knowledge_terms():
    """Small local catalogue of named projects and multiword topics from the same corpus."""
    aliases, pairs = set(), set()
    ignore = set("what which where this with from that then when does have they their into also using".split())
    for path in Path("knowledge").glob("*.txt"):
        text = path.read_text(encoding="utf-8-sig")
        aliases.update(n.casefold() for n in re.findall(r"\b(?:Project|Initiative|Program)\s+([A-Z][\w-]+)", text))
        for line in text.lower().splitlines():
            words = re.findall(r"[a-z]+", line)
            pairs.update((a, b) for a, b in zip(words, words[1:])
                         if min(len(a), len(b)) >= 4 and not ({a, b} & ignore))
    return aliases, pairs


@dataclass(frozen=True)
class Needs:
    retrieval: bool
    arithmetic: bool
    media: str
    depth: str
    verification: bool
    dependent: bool


@dataclass
class Decision:
    route: str
    reason: str
    needs: Needs
    workflow: Workflow
    synthesize: bool = False


def ratio_labels(text):
    # Resolve the base of a percentage from "of A". Unknown order goes to the planner.
    base = re.search(r"\bof\s+(?:the\s+|our\s+)?([a-z]+)(?:\s+(capacity|load|volume|output|storage|units))?\b", text, re.I)
    if not base:
        return None
    denominator, metric = base[1].lower(), (base[2] or "").lower()
    candidates = re.findall(r"\b([a-z]+)\s+" + re.escape(metric) + r"\b", text.lower()) if metric else []
    candidates += re.findall(r"\b(?:in|from|can|does)\s+(?:the\s+)?([a-z]+)\b", text.lower())
    others = {w for w in candidates if w != denominator and w not in {"what", "that", "percent", "percentage"}}
    if len(others) != 1 or not metric:
        return None
    return (f"{others.pop()} {metric}", f"{denominator} {metric}")


def estimate(q: Question):
    text = q.text.strip()
    expr = re.sub(r"^(what is|calculate|compute)\s+", "", text, flags=re.I).rstrip("?!").strip()
    local_math = bool(EXPRESSION.fullmatch(expr))
    aliases, pairs = knowledge_terms()
    words = re.findall(r"[\w-]+", text.casefold())
    topic = bool(set(zip(words, words[1:])) & pairs)
    ratio = bool(RATIO.search(text))
    docs = bool(q.documents or DOCUMENTS.search(text) or aliases.intersection(words)
                or re.search(r"\b(?:internal|our (?:team|project|system)|Project [A-Z][\w-]+)\b", text)
                or (topic and (ratio or re.search(r"\b(our|internal|exercise|team|project)\b", text, re.I))))
    count = COUNT.fullmatch(text)
    parts = DIVIDE_TASKS.split(text, maxsplit=1)
    split = len(parts) == 2 and bool(DEFINITION.match(parts[0]) and DEPTH.search(parts[1]))
    numeric = bool(re.search(r"^(?:please )?(?:sum|average)\s|\b(?:sum|average)\s+(?:of|the)\b|\b(?:multiply|subtract|divide)\s+\S|"
                             r"\bcombined total\b|\bdifference between\s+-?\d", text, re.I))
    if docs and re.search(r"\b(?:calculate|compute|work out|find) the difference\b", text, re.I):
        numeric = True
    ratio_calc = ratio and bool(re.search(r"\b(?:percent(?:age)?|fraction|proportion|share)\s+of\b|"
                                          r"\b(?:as a|in) percent|\d\s*%", text, re.I))
    # A comparison, definition, or explanation is usually one answer. Synthesize
    # only for dependent actions or calculations the local routes cannot finish.
    dependent = bool(count or split or SEQUENCE.search(text) or numeric or ratio_calc)
    media = q.attachment.mime.split("/")[0] if q.attachment else ""
    needs = Needs(docs, bool(local_math or count or ratio_calc or numeric), media, "detailed" if DEPTH.search(text) else "short",
                  bool(VERIFY.search(text) or docs), dependent)

    def plan(route, reason, *steps, synthesize=False):
        return Decision(route, reason, needs, Workflow(steps=list(steps)), synthesize)

    if local_math and not docs and not media:
        return plan("calculator", "The expression has all its inputs.", step("result", "calculate", expr))
    if docs:
        search = step("passages", "retrieve", text)
        labels = ratio_labels(text) if ratio and not media else None
        if labels:
            return plan("grounded_calculation", "The requested percentage depends on two documented quantities.",
                        search, step("part", "quantity", labels[0], "passages"),
                        step("base", "quantity", labels[1], "passages"),
                        step("percentage", "calculate", "100 * v0 / v1", "part", "base"),
                        step("meaning", "interpret", "percent", "percentage"))
        return plan("guided", "The request needs facts from the knowledge index.", search,
                    step("support", "evidence", text, "passages"), synthesize=dependent and not media)
    if media:
        return plan("image" if media == "image" else "media", "Read the attached " + media + " with Gemini.",
                    step("response", "answer", text))
    if count:
        return plan("lookup_calculate", "An exact count is required for multiplication.",
                    step("count", "count", count[1]), step("result", "calculate", "v0 * " + count[2], "count"))
    if split:
        return plan("split_answer", "Answer the definition before the detailed follow-up.",
                    step("short", "answer", parts[0].rstrip(" ,;")), step("detail", "answer", parts[1], "short"))
    steps = [step("response", "answer", text)]
    if needs.verification:
        steps.append(step("check", "review", text, "response"))
    return plan("reviewed" if needs.verification else "direct",
                "Check the requested uncertainty." if needs.verification else "Answer directly at the requested depth.",
                *steps, synthesize=dependent)
