"""Questions asked again on a schedule (api/scheduled_questions.py): list, add, ask now,
delete.

A workspace's questions and their answers are read with any key that may use it, as
asking them would be. Adding, running and deleting take the full key: the server asks
these on its own, whoever pays for the model, and posts the notices.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response

from api.audit import audit
from api.dependencies import (
    get_schedule_store,
    request_grant,
    require_api_key,
    require_full_key,
)
from api.keys import KeyGrant
from api.routes.deps import SettingsDep
from api.routes.questions import check_question_text
from api.scheduled_questions import Schedule, ScheduledQuestions, ScheduleLimitError, ScheduleStore
from api.schemas import (
    CitationResponse,
    ScheduleCreateRequest,
    ScheduledAnswerResponse,
    ScheduledChangeResponse,
    ScheduleListResponse,
    ScheduleResponse,
)
from api.workspaces import workspace_of

router = APIRouter()


def _store(
    store: Annotated[ScheduleStore | None, Depends(get_schedule_store)],
) -> ScheduleStore:
    if store is None:
        raise HTTPException(
            status_code=404, detail="Scheduled questions are off (SCHEDULED_QUESTIONS_ENABLED)."
        )
    return store


StoreDep = Annotated[ScheduleStore, Depends(_store)]


def _response(schedule: Schedule, now: float) -> ScheduleResponse:
    kept = schedule.kept
    return ScheduleResponse(
        id=schedule.id,
        question=schedule.question,
        every_hours=schedule.every_hours,
        filenames=list(schedule.filenames),
        tags=list(schedule.tags),
        created_at=schedule.created_at,
        created_by=schedule.created_by,
        next_run_at=schedule.due_at,
        due=schedule.due_at <= now,
        checked_at=schedule.checked_at,
        asked_at=schedule.asked_at,
        answer=None
        if kept is None
        else ScheduledAnswerResponse(
            answer=kept.answer,
            answer_status=kept.answer_status,
            sources=[CitationResponse(**source) for source in kept.sources],
        ),
        changes=[ScheduledChangeResponse(**asdict(change)) for change in schedule.changes],
        error=schedule.error,
    )


def _wake(request: Request) -> None:
    """Have the loop look now rather than within a minute."""

    loop = getattr(request.app.state, "schedules", None)
    if isinstance(loop, ScheduledQuestions):
        loop.wake()


def _existing(store: ScheduleStore, schedule_id: str, workspace: str) -> Schedule:
    # Another workspace's is "not found", as an unknown id.
    schedule = store.get(schedule_id, workspace) if len(schedule_id) <= 64 else None
    if schedule is None:
        raise HTTPException(status_code=404, detail="No such scheduled question here.")
    return schedule


@router.get(
    "/schedules", response_model=ScheduleListResponse, dependencies=[Depends(require_api_key)]
)
def list_schedules(settings: SettingsDep, store: StoreDep) -> ScheduleListResponse:
    """This workspace's scheduled questions, newest first, each with its answer now and
    the last times it changed."""

    return ScheduleListResponse(
        schedules=[
            _response(each, store.now()) for each in store.of_workspace(workspace_of(settings))
        ]
    )


@router.post(
    "/schedules",
    response_model=ScheduleResponse,
    status_code=201,
    dependencies=[Depends(require_full_key)],
    responses={
        409: {"description": "The workspace has SCHEDULED_QUESTIONS_MAX_PER_WORKSPACE of them."}
    },
)
def create_schedule(
    request: ScheduleCreateRequest,
    http_request: Request,
    settings: SettingsDep,
    store: StoreDep,
    grant: Annotated[KeyGrant, Depends(request_grant)],
) -> ScheduleResponse:
    check_question_text(request.question)
    try:
        schedule = store.add(
            workspace=workspace_of(settings),
            question=request.question.strip(),
            every_hours=request.every_hours,
            created_by=grant.name,
            filenames=request.filenames or (),
            tags=request.tags or (),
        )
    except ScheduleLimitError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"This workspace already has {settings.scheduled_questions_max_per_workspace} "
            "scheduled questions: delete some first.",
        ) from exc
    audit("schedule.create", workspace=schedule.workspace, schedule=schedule.id)
    _wake(http_request)
    return _response(schedule, store.now())


@router.post(
    "/schedules/{schedule_id}/run",
    response_model=ScheduleResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
)
def run_schedule(
    schedule_id: str, http_request: Request, settings: SettingsDep, store: StoreDep
) -> ScheduleResponse:
    """Ask it now, whether or not anything changed; its answer comes with ``GET``."""

    schedule = _existing(store, schedule_id, workspace_of(settings))
    store.make_due(schedule.id)
    _wake(http_request)
    return _response(_existing(store, schedule_id, schedule.workspace), store.now())


@router.delete(
    "/schedules/{schedule_id}", status_code=204, dependencies=[Depends(require_full_key)]
)
def delete_schedule(schedule_id: str, settings: SettingsDep, store: StoreDep) -> Response:
    schedule = _existing(store, schedule_id, workspace_of(settings))
    store.delete(schedule.id)
    audit("schedule.delete", workspace=schedule.workspace, schedule=schedule.id)
    return Response(status_code=204)


def register(app: FastAPI) -> None:
    app.include_router(router)
