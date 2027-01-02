"""The OpenAI chat format over DocRAG's own answers (CHAT_COMPLETIONS_ENABLED): what a
chat client sends becomes a question with its history, and an answer or its stream events
become a chat completion. Pure; the routes are in ``api/routes/openai_compat.py``."""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from api.citation_markers import normalize_citation_markers, strip_citation_markers
from api.citation_retry import strip_echoed_source_headers
from api.prompting import one_line
from api.schemas import (
    MAX_QUESTION_CHARS,
    REQUEST_HISTORY_MAX_MESSAGES,
    REQUEST_HISTORY_MESSAGE_MAX_CHARS,
    ChatCompletionMessage,
    HistoryMessageRequest,
)

# The one model /v1/models lists. The provider and its model are the server's settings.
MODEL_ID = "docrag"

# Most chat clients show the message's text alone, so the citations are written there
# too. Both headings are taken out again when the answer comes back as history.
_SOURCES_HEADING = "\n\n---\nSources:\n"
_REGISTER_HEADING = "\n\n---\n"
_CORRECTED_HEADING = "\n\n---\nCorrected answer:\n\n"
_SOURCES_LIST_RE = re.compile(
    r"(?:\n\n---\nSources:\n(?:- \[\d+\] [^\n]*(?:\n|\Z))+(?:\n---\nRegister “[^\n]*)?"
    r"|\n\n---\nRegister “[^\n]*)\s*\Z"
)


class ChatRequestError(ValueError):
    """The messages hold no question DocRAG can answer."""


def message_text(message: ChatCompletionMessage) -> str:
    """A message's text: its string, or its text parts joined."""

    if message.content is None or isinstance(message.content, str):
        return message.content or ""
    return "\n".join(part.text for part in message.content if part.type == "text" and part.text)


def question_and_history(
    messages: Sequence[ChatCompletionMessage],
) -> tuple[str, list[HistoryMessageRequest]]:
    """The last message as the question, those before it as its history.

    A client resends its whole chat: only as much as a question may carry is kept, the
    newest turns. System and tool messages are left out: the answer's rules are DocRAG's
    own (only from the documents, cited)."""

    turns = [message for message in messages if message.role in ("user", "assistant")]
    if not turns or turns[-1].role != "user":
        raise ChatRequestError("The last message must be the user's question.")
    asked = turns[-1]
    if not isinstance(asked.content, str) and any(
        part.type != "text" for part in asked.content or ()
    ):
        raise ChatRequestError("Only text can be asked: remove the image, audio or file.")
    question = message_text(asked)
    if len(question) > MAX_QUESTION_CHARS:
        raise ChatRequestError(
            f"The question is {len(question)} characters long; at most {MAX_QUESTION_CHARS}."
        )
    if not question.strip():
        raise ChatRequestError("The last message holds no question.")
    history: list[HistoryMessageRequest] = []
    for message in turns[:-1]:
        text = message_text(message)
        if message.role == "assistant":
            text = answer_alone(text)
        text = text.strip()[:REQUEST_HISTORY_MESSAGE_MAX_CHARS]
        if text:
            history.append(
                HistoryMessageRequest.model_validate(dict(role=message.role, content=text))
            )
    return question, history[-REQUEST_HISTORY_MAX_MESSAGES:]


def answer_alone(text: str) -> str:
    """An answer as it was given, without the sources (or a replaced first try) that
    ``sources_text`` and ``ChatChunks`` wrote around it, or a source line the model
    repeated in it."""

    text = _SOURCES_LIST_RE.sub("", text.replace("\r\n", "\n"))
    return strip_echoed_source_headers(text.rpartition(_CORRECTED_HEADING)[2])


def _code(text: str) -> str:
    """``text`` as inline code: a file's or section's name is the document's own words,
    and a chat client would otherwise load an image or follow a link written in it."""

    return "`" + " ".join(text.replace("`", "'").split()) + "`"


def sources_text(
    sources: Sequence[Mapping[str, Any]], register: Mapping[str, Any] | None = None
) -> str:
    """The cited passages as a list under the answer, and what a register said on the
    question; "" without either."""

    said = f"{_REGISTER_HEADING}{one_line(register['text'])}" if register else ""
    if not sources:
        return said
    lines = []
    for source in sources:
        page, last = source["page"], source.get("page_end")
        pages = f"pages {page}-{last}" if last and last != page else f"page {page}"
        line = f"- [{source['source_number']}] {_code(source['filename'])}, {pages}"
        if source.get("section"):
            line += f", {_code(source['section'])}"
        lines.append(line)
    return _SOURCES_HEADING + "\n".join(lines) + said


def completion_id() -> str:
    return f"chatcmpl-{uuid.uuid4().hex}"


def error_object(detail: Any, status: int) -> dict[str, Any]:
    """An error as the format has it: chat clients show ``message`` and nothing else.
    ``detail`` is this API's: a text, or a refused request's list of problems."""

    if isinstance(detail, list):
        problems = [item for item in detail if isinstance(item, dict)]
        detail = "; ".join(
            f"{'.'.join(str(part) for part in item.get('loc', ())[1:])}: {item.get('msg')}"
            for item in problems
        )
    return {
        "message": str(detail),
        "type": "invalid_request_error" if status < 500 else "server_error",
        "code": status,
    }


def finish_reason(truncated: bool) -> str:
    return "length" if truncated else "stop"


def usage(tokens: Mapping[str, Any] | None) -> dict[str, int]:
    """The format's token counts; zeros when none were reported (a cached answer)."""

    prompt = int((tokens or {}).get("prompt_tokens") or 0)
    completion = int((tokens or {}).get("completion_tokens") or 0)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }


def _words(text: str) -> str:
    """The answer's own words: a source line the model repeats is taken out of a finished
    answer, and its absence is not another answer."""

    text = strip_echoed_source_headers(text)
    return " ".join(strip_citation_markers(normalize_citation_markers(text)).split())


class ChatChunks:
    """A question's stream events as ``chat.completion.chunk`` frames, for one stream."""

    def __init__(self, *, include_usage: bool) -> None:
        self._id = completion_id()
        self._created = int(time.time())
        self._include_usage = include_usage
        self._sent = ""
        self._started = False
        self._finished = False

    def __call__(self, event: Mapping[str, Any]) -> str:
        """The frames for ``event``; "" for one the format has no place for."""

        if self._finished:  # follow-up suggestions come after the answer
            return ""
        if event["type"] == "delta":
            self._sent += event["text"]
            return self._text(event["text"])
        if event["type"] == "done":
            return self._done(event)
        if event["type"] == "error":
            self._finished = True
            error = error_object(event["detail"], event.get("status_code") or 500)
            return _frame({"error": error}) + _END
        return ""

    def _done(self, event: Mapping[str, Any]) -> str:
        self._finished = True
        frames = self._text(
            self._rest(event["answer"]) + sources_text(event["sources"], event.get("register_use"))
        )
        frames += self._chunk(
            {},
            finish_reason(event.get("truncated", False)),
            sources=event["sources"],
            answer_status=event.get("answer_status", "answered"),
            trace_id=event.get("trace_id"),
        )
        if self._include_usage:
            frames += _frame({**self._head(), "choices": [], "usage": usage(event.get("usage"))})
        return frames + _END

    def _rest(self, answer: str) -> str:
        """What the finished ``answer`` adds to the text already sent, which this format
        can't take back. Citations matched to the sources afterwards change only markers:
        the list of sources names those. An answer written again is sent whole."""

        if answer.startswith(self._sent):
            return answer[len(self._sent) :]
        if _words(answer) == _words(self._sent):
            return ""
        return _CORRECTED_HEADING + answer

    def _text(self, text: str) -> str:
        if not text:
            return ""
        delta = {"content": text}
        if not self._started:
            self._started = True
            delta = {"role": "assistant", **delta}
        return self._chunk(delta, None)

    def _head(self) -> dict[str, Any]:
        return {
            "id": self._id,
            "object": "chat.completion.chunk",
            "created": self._created,
            "model": MODEL_ID,
        }

    def _chunk(self, delta: dict[str, str], finish: str | None, **extra: Any) -> str:
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        return _frame({**self._head(), "choices": [choice], **extra})


_END = "data: [DONE]\n\n"


def _frame(payload: Mapping[str, Any]) -> str:
    return f"data: {json.dumps(payload)}\n\n"
