"""The OpenAI-compatible endpoint."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from api.documents import MAX_TAGS_PER_DOCUMENT
from api.schemas.answers import CitationResponse
from api.schemas.limits import REQUEST_FILENAMES_MAX, RequestFilename, RequestTag

# Messages one chat completion request may carry; only the newest are used.
CHAT_MAX_MESSAGES = 2000


class ChatCompletionPart(BaseModel):
    """One part of a message whose content is a list (text, or an image and so on)."""

    type: str
    text: str | None = None


class ChatCompletionMessage(BaseModel):
    role: str
    content: str | list[ChatCompletionPart] | None = None


class ChatStreamOptions(BaseModel):
    include_usage: bool = False


class ChatCompletionRequest(BaseModel):
    """POST /v1/chat/completions: a chat in the OpenAI format. The last message is the
    question and the ones before it its history. Other fields of the format (model,
    temperature, max_tokens, tools and so on) are accepted and not used."""

    messages: list[ChatCompletionMessage] = Field(min_length=1, max_length=CHAT_MAX_MESSAGES)
    model: str | None = None
    stream: bool | None = False
    stream_options: ChatStreamOptions | None = None
    # DocRAG's own: as on POST /questions.
    filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )


class ChatCompletionResponseMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    # The answer, with its sources listed under it.
    content: str


class ChatCompletionChoice(BaseModel):
    index: int = 0
    message: ChatCompletionResponseMessage
    finish_reason: str


class ChatCompletionUsage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class ChatCompletionResponse(BaseModel):
    """An answer as a chat completion, with DocRAG's own fields beside the format's."""

    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    choices: list[ChatCompletionChoice]
    usage: ChatCompletionUsage
    sources: list[CitationResponse]
    answer_status: str
    trace_id: str | None = None


class ChatModelResponse(BaseModel):
    id: str
    object: Literal["model"] = "model"
    created: int = 0
    owned_by: str = "docrag"


class ChatModelsResponse(BaseModel):
    object: Literal["list"] = "list"
    data: list[ChatModelResponse]
