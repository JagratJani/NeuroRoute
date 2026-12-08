"""Server-owned chat history and local resolution before tool selection."""
import heapq
import json
import re
from itertools import islice
from dataclasses import dataclass

from nr.contracts import ChatMessage
from nr.evidence import entities
from nr.memory import Memory
from nr.planning import DOCUMENTS

MAX_TURNS = 6
MAX_HISTORY_CHARS = 6000
MAX_MESSAGE_CHARS = 2000


@dataclass(frozen=True)
class Turn:
    user: str
    answer: str
    answered: bool
    grounded: bool
    media: str | None


def clip(text, limit):
    if len(text) <= limit:
        return text
    tail = limit // 2
    return text[:limit - tail - 3] + " … " + text[-tail:]


def recent_turns(conn, owner, chat_id, question=''):
    # Messages for one exchange are committed together. Pair by conversation and
    # ordering rather than assuming consecutive global message IDs.
    rows = conn.execute("""
        SELECT a.id, u.text AS user, a.text AS answer, a.sources,
               json_extract(r.metrics, '$.status') = 'answered' AS answered,
               (json_extract(r.metrics, '$.needs.retrieval') = 1 OR (a.sources <> '[]' AND coalesce(json_extract(r.metrics, '$.route'),'') <> 'audio_lookup')) AS grounded,
               coalesce(json_extract(r.metrics, '$.input_media'), json_extract(r.metrics, '$.needs.media'),
                        CASE json_extract(r.metrics, '$.route') WHEN 'image' THEN 'image' WHEN 'media' THEN 'audio' END) AS media
        FROM conversations c JOIN messages a ON a.conversation_id=c.id AND a.role='assistant'
        JOIN messages u ON u.id=(SELECT id FROM messages WHERE conversation_id=c.id AND role='user'
                                 AND id<a.id ORDER BY id DESC LIMIT 1)
        LEFT JOIN runs r ON r.id=a.run_id
        WHERE c.id=? AND c.owner=? ORDER BY a.id DESC LIMIT ?
    """, (chat_id, owner, -1 if question else MAX_TURNS))
    if question:
        recent = list(islice(rows, 4))
        words = set(re.findall(r"[a-z0-9]{3,}", question.lower())) - {"the","what","was","you","that","about","this"}
        def score(row):
            terms = set(re.findall(r"[a-z0-9]{3,}", (row["user"] + " " + row["answer"]).lower()))
            correction = bool(re.search(r"\b(actually|correction|instead|changed|remember|update)\b", row["user"], re.I))
            return len(words & terms) + 2 * correction, row["id"]
        rows = recent + sorted(heapq.nlargest(MAX_TURNS-len(recent), rows, key=score), key=lambda r:-r["id"])
    turns = []
    remaining = MAX_HISTORY_CHARS
    for i, row in enumerate(rows):
        # Reserve room for older relevant evidence even after verbose recent replies.
        size = min(MAX_MESSAGE_CHARS, remaining // (2 * (len(rows) - i))) if question else MAX_MESSAGE_CHARS
        user = clip(row["user"], size)
        answer = row["answer"]
        if question and row["sources"] and row["sources"] != "[]":
            sources = json.loads(row["sources"])
            evidence = [dict(source=s.get("source"), text=str(s.get("text", ""))[:180], url=s.get("url"))
                        for s in sources[:3]]
            answer += "\nPreviously retrieved evidence: " + json.dumps(evidence, ensure_ascii=False)
        answer = clip(answer, size)
        if not user.strip() or not answer.strip():
            continue
        if len(user) + len(answer) > remaining:
            break
        media = row["media"] if row["media"] in ("image", "audio") else None
        turns.append(Turn(user, answer, bool(row["answered"]), bool(row["grounded"]), media))
        remaining -= len(user) + len(answer)
    return tuple(reversed(turns))


NUMBER = r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
OPERAND = r"(?:it|that|this|(?:that|the|my|this) (?:number|result|answer|value))"
CALCULATIONS = (
    (rf"multiply {OPERAND} by ({NUMBER})", "*"),
    (rf"divide {OPERAND} by ({NUMBER})", "/"),
    (rf"add ({NUMBER}) to {OPERAND}", "+"),
    (rf"subtract ({NUMBER}) from {OPERAND}", "-"),
    (rf"{OPERAND} (?:times|\*) ({NUMBER})", "*"),
)
REFERENCE = re.compile(r"\b(it|its|they|them|their|this|that|those|these|the (?:project|exercise|result|owner)"
                       r"|tell me more|what else|go on)\b", re.I)
PROJECT = re.compile(r"\b(?i:project|initiative|program)\s+([A-Z][\w-]*)\b")
REINSPECT = re.compile(r"\b(?:zoom in on (?:the|that) (?:image|photo|picture)|"
                       r"replay (?:the|that) (?:clip|recording|audio)|"
                       r"(?:listen to|look at) (?:it|the (?:clip|image|photo|recording)) again)\b", re.I)


def prior_number(turn):
    if not turn or not turn.answered or " … " in turn.answer:
        return None
    text = turn.answer.replace("**", "").strip()
    equation = re.fullmatch(r"[\d\s.,()*/×÷+-]+=\s*(" + NUMBER + r")\.?", text)
    if equation:
        return equation[1].replace(",", "")
    stated = re.fullmatch(r".*\b(?:final (?:answer|result)|the result|the answer)\s*(?:is|:|=)\s*("
                          + NUMBER + r")\s*[.!]?", text, re.I | re.S)
    if stated:
        return stated[1].replace(",", "")
    numbers = set(re.findall(r"(?<![\w.])(" + NUMBER + r")(?!\w)", text))
    if len(numbers) == 1 and not re.search(r"\b(about|roughly|maybe|approximately|at least|at most)\b", text, re.I):
        return numbers.pop().replace(",", "")
    return None


def project_names(text):
    return entities(text) | {name.casefold() for name in PROJECT.findall(text)}


@dataclass
class Context:
    messages: tuple[ChatMessage, ...] = ()
    media: str | None = None
    topic: str = ""
    clarification: str = ""
    song: str = ""
    memory: Memory | None = None

    def payload(self):
        if not self.messages:
            return {}
        return {**({"file_context": self.memory.prompt()} if self.memory and self.memory.files else {}), "history": [m.model_dump(exclude_none=True) for m in self.messages]}

    def search(self, query):
        if not self.topic or self.topic.casefold() in query.casefold():
            return query
        return clip(query, 6000 - len(self.topic) - 3) + " — " + self.topic


def resolve(question, turns):
    messages = tuple(msg for t in turns for msg in
                     (ChatMessage(role="user", text=t.user, media=t.media), ChatMessage(role="assistant", text=t.answer)))
    media = next((t.media for t in reversed(turns) if t.media), None)
    ctx = Context(messages, media if not question.attachment else None)
    last = turns[-1] if turns else None
    text = question.text.strip()
    if re.match(r"^(?:new topic|unrelated question|switching topics)\b", text, re.I):
        return question, Context()
    if not question.attachment and media:
        if re.search(r"\b(image|photo|picture)\b", text, re.I):
            ctx.media = "image"
        elif re.search(r"\b(audio|recording|soundtrack)\b", text, re.I):
            ctx.media = "audio"
        if REINSPECT.search(text):
            ctx.clarification = f"Please reattach the {ctx.media} so I can check that detail."
            return question, ctx
    if (not question.attachment and last and last.media == "audio" and last.answered
            and re.fullmatch(r"(?:please )?(?:(?:give|send|show|find|share) (?:me )?)?(?:the |a |some )?"
                             r"(?:(?:youtube|video|web) )?links?(?: (?:to|for) (?:it|that song|this track))?[?.! ]*", text, re.I)):
        match = re.match(r"Confirmed match \(AudD recording recognition\): ([^\r\n]+)", last.answer)
        if match:
            ctx.song = match[1][:450]
            return question, ctx
    normalized = re.sub(r"^(?:please |what is |what's |now )", "", text.lower()).strip(" .!?")
    for pattern, op in CALCULATIONS:
        match = re.fullmatch(pattern, normalized)
        if match and not question.attachment:
            value = prior_number(last)
            if value is None:
                ctx.clarification = f"Which earlier number should I use in the calculation with {match[1]}?"
                return question, ctx
            if not question.documents:
                return question.model_copy(update={"text": f"{value} {op} {match[1].replace(',', '')}"}), ctx
            break

    reference = REFERENCE.search(text)
    if not last or not reference or question.attachment:
        return question, ctx
    # An antecedent supplied by the current question takes priority.
    prefix = re.sub(r"^(?:and|but|also|then)\b[ ,]*", "", text[:reference.start()].strip(), flags=re.I)
    if project_names(text) or re.search(r"[,;]|\b(?:and|but)\b", prefix, re.I):
        return question, ctx
    # Carry document scope only for a continuation. Search by the prior subject;
    # a previous answer is never a passage in the evidence checker.
    if (last.grounded or DOCUMENTS.search(last.user) or question.documents or DOCUMENTS.search(text)
            or project_names(last.user) or project_names(last.answer)):
        for turn in reversed(turns):
            names = project_names(turn.user) or project_names(turn.answer)
            if names:
                if len(names) == 1:
                    ctx.topic = next(iter(names))
                elif reference[0].lower() not in ("they", "them", "their", "these", "those"):
                    ctx.clarification = "Which project do you mean — " + " or ".join(sorted(names)) + "?"
                break
            if turn.media or not REFERENCE.search(turn.user):
                break
        # For unnamed subjects (including an image identified in words), supply
        # both sides to semantic search. Only fresh tool results become evidence.
        ctx.topic = ctx.topic or clip(last.user, 160) + " " + clip(last.answer, 300)
        question = question.model_copy(update={"documents": True})
    return question, ctx


def clarification_reply(raw, media):
    if raw.startswith("[REATTACH]"):
        return f"Please reattach the {media or 'file'} so I can check that detail."
    if raw.startswith("[CLARIFY]"):
        return raw.removeprefix("[CLARIFY]").strip() or "Which earlier subject do you mean?"
    return None
