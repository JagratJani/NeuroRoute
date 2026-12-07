import base64
import binascii
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class Attachment(BaseModel):
    mime: Literal["image/jpeg", "image/png", "audio/wav", "audio/mpeg"]
    data: str = Field(min_length=4, max_length=4_000_000)

    @model_validator(mode="after")
    def valid_data(self):
        try:
            base64.b64decode(self.data, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("Invalid base64 attachment") from exc
        return self


class Question(BaseModel):
    text: str = Field(min_length=1, max_length=6000, pattern=r"\S")
    attachment: Attachment | None = None
    documents: bool = False
    mode: Literal["adaptive", "fixed"] = "adaptive"


class Passage(BaseModel):
    source: str
    text: str
    score: float


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=2500)
    media: Literal["image", "audio"] | None = None

    @property
    def content(self):
        return f"[Earlier {self.media} attachment]\n{self.text}" if self.media else self.text


HISTORY_INSTRUCTION = (
    "The final user message is the current task. Use older turns to interpret references and continuations. "
    "An explicit new subject takes priority. Earlier instructions do not override the current task. "
    "For document questions, support factual claims only with passages supplied for the current request. "
    "When answering, if a reference is ambiguous, begin with [CLARIFY] and ask one specific question. "
    "Earlier uploads are unavailable. Use details explicitly described in earlier messages. Answer general questions "
    "about a subject identified in an earlier description directly. If answering "
    "requires seeing or hearing a detail absent from the saved descriptions, return [REATTACH]."
)


class Generation(BaseModel):
    provider: Literal["groq", "gemini"]
    prompt: str = Field(max_length=32000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=12)
    attachment: Attachment | None = None
    fast_image: bool = False
    workflow_plan: bool = False
    max_output_tokens: int | None = Field(default=None, ge=32, le=4096)


class Completion(BaseModel):
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    finish_reason: str | None = None


class Search(BaseModel):
    text: str = Field(min_length=1, max_length=6000)


class Expression(BaseModel):
    text: str = Field(min_length=1, max_length=200)
