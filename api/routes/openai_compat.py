"""``/v1``: DocRAG as an OpenAI-compatible server (CHAT_COMPLETIONS_ENABLED), for chat
clients that know that format. Each request is asked as ``/questions`` asks it."""

from __future__ import annotations

import json
import time

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.dependencies import require_api_key
from api.openai_format import (
    MODEL_ID,
    ChatChunks,
    ChatRequestError,
    completion_id,
    error_object,
    finish_reason,
    question_and_history,
    sources_text,
    usage,
)
from api.routes.deps import QuestionSlotsDep, RagPipelineDep, SettingsDep, WorkspaceSpannerDep
from api.routes.questions import answer_question, stream_question
from api.schemas import (
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatCompletionResponseMessage,
    ChatCompletionUsage,
    ChatModelResponse,
    ChatModelsResponse,
    QuestionRequest,
)
from api.settings import AppSettings

router = APIRouter()

_OFF = "The OpenAI-compatible API is off (CHAT_COMPLETIONS_ENABLED)."


def _require_enabled(settings: AppSettings) -> None:
    if not settings.chat_completions_enabled:
        raise HTTPException(status_code=404, detail=_OFF)


@router.get(
    "/v1/models",
    response_model=ChatModelsResponse,
    dependencies=[Depends(require_api_key)],
    responses={404: {"description": _OFF}},
)
def list_models(settings: SettingsDep) -> ChatModelsResponse:
    _require_enabled(settings)
    return ChatModelsResponse(data=[ChatModelResponse(id=MODEL_ID)])


@router.post(
    "/v1/chat/completions",
    response_model=ChatCompletionResponse,
    dependencies=[Depends(require_api_key)],
    responses={404: {"description": _OFF}},
)
async def create_chat_completion(
    request: ChatCompletionRequest,
    http_request: Request,
    pipeline: RagPipelineDep,
    slots: QuestionSlotsDep,
    settings: SettingsDep,
    spanner: WorkspaceSpannerDep,
) -> ChatCompletionResponse | StreamingResponse:
    _require_enabled(settings)
    try:
        text, history = question_and_history(request.messages)
    except ChatRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    question = QuestionRequest(
        question=text,
        history=history or None,
        filenames=request.filenames,
        tags=request.tags,
    )
    if request.stream:
        options = request.stream_options
        chunks = ChatChunks(include_usage=options is not None and options.include_usage)
        return await run_in_threadpool(
            stream_question, question, pipeline, slots, settings, spanner, chunks
        )
    answered = await answer_question(question, http_request, pipeline, slots, settings, spanner)
    said = answered.register_use
    listed = sources_text(
        [source.model_dump() for source in answered.sources],
        None if said is None else said.model_dump(),
    )
    return ChatCompletionResponse(
        id=completion_id(),
        created=int(time.time()),
        model=MODEL_ID,
        choices=[
            ChatCompletionChoice(
                message=ChatCompletionResponseMessage(content=answered.answer + listed),
                finish_reason=finish_reason(answered.truncated),
            )
        ],
        usage=ChatCompletionUsage(
            **usage(answered.usage.model_dump() if answered.usage is not None else None)
        ),
        sources=answered.sources,
        answer_status=answered.answer_status,
        trace_id=answered.trace_id,
    )


class OpenAIErrorsMiddleware:
    """Puts ``error``, where the format has it, beside ``detail`` in every refusal under
    /v1, whoever refused (the key check and the rate limit do before any route runs):
    chat clients showed an error without its reason."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/v1/"):
            await self._app(scope, receive, send)
            return
        start: Message | None = None
        body = b""

        async def send_error(message: Message) -> None:
            nonlocal start, body
            if message["type"] == "http.response.start" and message["status"] >= 400:
                start = message
                return
            if start is None or message["type"] != "http.response.body":
                await send(message)
                return
            body += message.get("body", b"")
            if message.get("more_body"):
                return
            written = _with_error(body, start["status"])
            headers = MutableHeaders(raw=list(start["headers"]))
            headers["content-length"] = str(len(written))
            await send({**start, "headers": headers.raw})
            await send({"type": "http.response.body", "body": written})

        await self._app(scope, receive, send_error)


def _with_error(body: bytes, status: int) -> bytes:
    try:
        content = json.loads(body)
    except ValueError:
        return body
    if not isinstance(content, dict) or "detail" not in content:
        return body
    return json.dumps({**content, "error": error_object(content["detail"], status)}).encode()


def register(app: FastAPI) -> None:
    """Register the OpenAI-compatible routes."""

    app.include_router(router)
