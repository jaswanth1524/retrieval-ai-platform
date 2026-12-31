"""Structured extraction (EXTRACTION_ENABLED): ``POST /extractions`` starts a job that
reads named fields out of each document asked for, ``GET /extractions/{id}`` its rows
so far, ``POST /extractions/{id}/cancel`` stops it before the next document. A job runs
as a batch of questions does (``api.batch_jobs``): one document at a time, each in a
question slot, its own store and running limits."""

from __future__ import annotations

import contextvars
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request

from api.batch_jobs import (
    BATCH_YIELD_SECONDS,
    MAX_BATCH_JOBS,
    BatchJob,
    BatchJobStore,
    run_batch_job,
)
from api.dependencies import get_generator, request_grant, require_api_key
from api.document_names import stored_filename
from api.errors import public_error_message
from api.extraction import (
    ExtractionField,
    ExtractionRow,
    fields_size,
    fold_name,
    read_row,
)
from api.keys import KeyGrant
from api.llm import LiteLLMGenerator
from api.notify import notify
from api.reranking import RerankedChunk
from api.routes.deps import (
    QuestionSlotsDep,
    RagPipelineDep,
    SettingsDep,
    TraceOwnerDep,
    VectorRepositoryDep,
    charge_runs,
)
from api.schemas import (
    CitationResponse,
    ExtractedValueResponse,
    ExtractionRequest,
    ExtractionResponse,
    ExtractionRowResponse,
    ExtractionStartedResponse,
)
from api.settings import AppSettings
from api.summarize import SUMMARY_MAX_DOCUMENT_CHUNKS, batch_char_budget, payload_chunk

router = APIRouter()

_store = BatchJobStore()
# The fields each job asks for, by job id (the job itself holds the filenames).
_fields: dict[str, list[ExtractionField]] = {}


def extraction_store() -> BatchJobStore:
    return _store


def _require_enabled(settings: AppSettings) -> None:
    if not settings.extraction_enabled:
        raise HTTPException(status_code=404, detail="Extraction is off (EXTRACTION_ENABLED).")


def _row_response(row: ExtractionRow) -> ExtractionRowResponse:
    return ExtractionRowResponse(
        filename=row.filename,
        error=row.error,
        truncated=row.truncated,
        prompt_cut=row.prompt_cut,
        incomplete=row.incomplete,
        values=[
            ExtractedValueResponse(
                field=value.field,
                status=value.status,
                value=value.value,
                sources=[CitationResponse(**asdict(source)) for source in value.sources],
            )
            for value in row.values
        ],
    )


@router.post(
    "/extractions",
    status_code=202,
    response_model=ExtractionStartedResponse,
    dependencies=[Depends(require_api_key)],
    responses={
        404: {"description": "Extraction is off (EXTRACTION_ENABLED)."},
        409: {"description": "As many extractions as allowed are running already."},
    },
)
def start_extraction(
    request: ExtractionRequest,
    http_request: Request,
    pipeline: RagPipelineDep,
    repository: VectorRepositoryDep,
    slots: QuestionSlotsDep,
    settings: SettingsDep,
    generator: Annotated[LiteLLMGenerator, Depends(get_generator)],
    grant: Annotated[KeyGrant, Depends(request_grant)],
) -> ExtractionStartedResponse:
    _require_enabled(settings)
    filenames = list(dict.fromkeys(stored_filename(name) for name in request.filenames))
    fields = [
        ExtractionField(item.name.strip(), item.description.strip()) for item in request.fields
    ]
    # As the reply is read: "start_date" and "Start date" got one answer between them.
    if len({fold_name(item.name) for item in fields}) != len(fields):
        raise HTTPException(status_code=422, detail="Each field needs a name of its own.")
    job = _store.add(str(settings.qdrant_collection), filenames, owner=grant.name)
    if job is None:
        raise HTTPException(
            status_code=409,
            detail="As many extractions as allowed are running; wait for one to finish.",
        )
    try:
        # Charged like a batch's questions, one per document. A long document with many
        # fields takes a few model calls (``field_groups``), known only once it is read.
        charge_runs(http_request, len(filenames), "an extraction counts each of its documents")
    except BaseException:
        _store.discard(job.id)
        raise
    _fields[job.id] = fields
    while len(_fields) > 4 * MAX_BATCH_JOBS:
        del _fields[next(iter(_fields))]
    budget = batch_char_budget(settings, fields_size(fields))

    def read(filename: str, should_stop: Callable[[], bool]) -> ExtractionRow:
        payloads = repository.chunks_for_filename(
            settings, filename, None, limit=SUMMARY_MAX_DOCUMENT_CHUNKS
        )
        whole = [chunk for chunk in map(payload_chunk, payloads) if chunk is not None]
        if not whole:
            return ExtractionRow(filename, error="No indexed document by that name.")

        def search(query: str) -> list[RerankedChunk]:
            # Not for_generation: that adds neighbours' text (the budget counts passages)
            # and, with decomposition, expansion or a hop on, model calls per field.
            phase = pipeline.retrieve(query, filenames=[filename], for_generation=False)
            return list(phase.context_chunks)

        return read_row(filename, whole, budget, fields, search, generator, settings, should_stop)

    def failed(filename: str, exc: Exception) -> ExtractionRow:
        return ExtractionRow(filename, error=public_error_message(exc))

    try:
        threading.Thread(
            target=contextvars.copy_context().run,
            args=(
                run_batch_job,
                job,
                lambda: slots.try_acquire("batch"),
                read,
                failed,
                BATCH_YIELD_SECONDS,
                _report,
            ),
            name=f"docrag-extract-{job.id[:8]}",
            daemon=True,
        ).start()
    except BaseException:
        job.state, job.error, job.finished_at = "failed", "it couldn't be started", time.time()
        raise
    return ExtractionStartedResponse(extraction_id=job.id, total=len(filenames))


def _report(job: BatchJob) -> None:
    """``batch_finished`` to NOTIFY_URL, worded for an extraction."""

    failed = sum(1 for row in job.answers if getattr(row, "error", None))
    notify(
        "batch_finished",
        f"An extraction over {len(job.questions)} documents {job.state}: "
        f"{len(job.answers)} read, {failed} failed" + (f" ({job.error})." if job.error else "."),
    )


def _job(extraction_id: str, settings: AppSettings, owner: str | None) -> BatchJob:
    _require_enabled(settings)
    job = _store.get(extraction_id, str(settings.qdrant_collection), owner)
    if job is None:
        raise HTTPException(
            status_code=404, detail="No such extraction here (or it was forgotten)."
        )
    return job


def _response(job: BatchJob) -> ExtractionResponse:
    # The state before the rows: read after them, a job could finish in between.
    state, finished_at, error = job.state, job.finished_at, job.error
    rows = list(job.answers)
    return ExtractionResponse(
        extraction_id=job.id,
        state=state,
        fields=[item.name for item in _fields.get(job.id, [])],
        total=len(job.questions),
        done=len(rows),
        rows=[_row_response(row) for row in rows],
        created_at=job.created_at,
        finished_at=finished_at,
        error=error,
    )


@router.get(
    "/extractions/{extraction_id}",
    response_model=ExtractionResponse,
    dependencies=[Depends(require_api_key)],
    responses={404: {"description": "No such extraction in this workspace."}},
)
def extraction_status(
    extraction_id: str, settings: SettingsDep, owner: TraceOwnerDep
) -> ExtractionResponse:
    return _response(_job(extraction_id, settings, owner))


@router.post(
    "/extractions/{extraction_id}/cancel",
    response_model=ExtractionResponse,
    dependencies=[Depends(require_api_key)],
    responses={404: {"description": "No such extraction in this workspace."}},
)
def cancel_extraction(
    extraction_id: str, settings: SettingsDep, owner: TraceOwnerDep
) -> ExtractionResponse:
    """Stop before the next document (the one being read finishes)."""

    job = _job(extraction_id, settings, owner)
    job.cancel.set()
    return _response(job)


def register(app: FastAPI) -> None:
    app.include_router(router)
