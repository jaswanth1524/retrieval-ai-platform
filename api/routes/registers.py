"""Registers (REGISTER_STORE_PATH, api/registers.py): keep an extraction as a table, read
it filtered and sorted, as CSV, rename and delete it.

Any key that may use the workspace reads its registers, as it could run the extraction.
Making, renaming and deleting one take the full key: the server goes on reading documents
for it, whoever pays for the model.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Sequence
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response

from api.audit import audit
from api.dependencies import (
    get_register_store,
    request_grant,
    require_api_key,
    require_full_key,
)
from api.keys import KeyGrant
from api.register_updates import RegisterUpdates
from api.register_values import MAX_FILTERS, FilterError, RegisterFilter, named_field, parse_filter
from api.registers import (
    MAX_REGISTERS_PER_WORKSPACE,
    Register,
    RegisterLimitError,
    RegisterRow,
    RegisterStore,
    ShownRow,
    rows_now,
    shown_rows,
)
from api.repository import DocumentMetadata, VectorRepository
from api.routes.deps import SettingsDep, TraceOwnerDep, VectorRepositoryDep
from api.routes.extraction import finished_extraction
from api.schemas import (
    RegisterCreateRequest,
    RegisterFieldResponse,
    RegisterListResponse,
    RegisterRenameRequest,
    RegisterResponse,
    RegisterRowResponse,
    RegisterRowsResponse,
    RegisterValueResponse,
)
from api.settings import AppSettings
from api.workspaces import workspace_of

router = APIRouter()

DEFAULT_PAGE_ROWS = 100
MAX_PAGE_ROWS = 500


def _store(
    store: Annotated[RegisterStore | None, Depends(get_register_store)],
) -> RegisterStore:
    if store is None:
        raise HTTPException(status_code=404, detail="Registers are off (REGISTER_STORE_PATH).")
    return store


StoreDep = Annotated[RegisterStore, Depends(_store)]


def _response(
    register: Register, rows: Sequence[RegisterRow], settings: AppSettings
) -> RegisterResponse:
    return RegisterResponse(
        id=register.id,
        name=register.name,
        fields=[
            RegisterFieldResponse(name=each.name, description=each.description)
            for each in register.fields
        ],
        filenames=None if register.filenames is None else list(register.filenames),
        tags=list(register.tags),
        all_documents=register.filenames is None and not register.tags,
        created_at=register.created_at,
        created_by=register.created_by,
        documents=len(rows),
        waiting=sum(row.state in ("waiting", "changed") for row in rows),
        failed=sum(row.state == "failed" for row in rows),
        updating=settings.extraction_enabled,
    )


_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _row_response(shown: ShownRow) -> RegisterRowResponse:
    stored = shown.row.stored
    return RegisterRowResponse(
        filename=shown.row.filename,
        state=shown.row.state,
        values=[RegisterValueResponse(**value) for value in stored.values],
        error=stored.error,
        truncated=stored.truncated,
        prompt_cut=stored.prompt_cut,
        incomplete=stored.incomplete,
        read_at=stored.read_at,
        content_sha256=stored.content if _SHA256_RE.fullmatch(stored.content) else None,
        uncertain=list(shown.uncertain),
    )


def _existing(store: RegisterStore, register_id: str, workspace: str) -> Register:
    # Another workspace's is "not found", as an unknown id.
    register = store.get(register_id, workspace) if len(register_id) <= 64 else None
    if register is None:
        raise HTTPException(status_code=404, detail="No such register here.")
    return register


def _rows(
    store: RegisterStore,
    register: Register,
    listing: dict[str, DocumentMetadata],
    *,
    values: bool = True,
) -> list[RegisterRow]:
    return rows_now(register, store.rows(register.id, values=values), listing)


class View:
    """The filters and the order asked for, as every reading of a register takes them."""

    def __init__(
        self,
        filters: Annotated[
            list[str],
            Query(
                alias="filter",
                max_length=MAX_FILTERS,
                description="A field, one of >= <= > < = ~ (contains) and an amount, a date or "
                "text: 'value >= 40,000 EUR'. All must fit. A document whose value is missing "
                "or can't be compared is kept, and names the field under `uncertain`.",
            ),
        ] = [],  # noqa: B006 - FastAPI's own copy per request
        sort: Annotated[
            str | None, Query(max_length=64, description="A field; by document without one.")
        ] = None,
        descending: bool = False,
    ) -> None:
        self._filters = filters
        self._sort = sort
        self._descending = descending

    def of(self, register: Register, rows: Sequence[RegisterRow]) -> list[ShownRow]:
        names = [each.name for each in register.fields]
        try:
            filters: list[RegisterFilter] = [parse_filter(each, names) for each in self._filters]
        except FilterError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        sort = named_field(self._sort, names) if self._sort else None
        if self._sort and sort is None:
            raise HTTPException(
                status_code=422,
                detail=f"This register has no field '{self._sort}'. It has: {', '.join(names)}.",
            )
        return shown_rows(rows, filters, sort, self._descending)


ViewDep = Annotated[View, Depends()]


@router.get(
    "/registers", response_model=RegisterListResponse, dependencies=[Depends(require_api_key)]
)
def list_registers(
    settings: SettingsDep, store: StoreDep, repository: VectorRepositoryDep
) -> RegisterListResponse:
    """This workspace's registers, newest first."""

    registers = store.of_workspace(workspace_of(settings))
    listing = repository.filename_metadata(settings) if registers else {}
    return RegisterListResponse(
        registers=[
            _response(each, _rows(store, each, listing, values=False), settings)
            for each in registers
        ]
    )


@router.post(
    "/registers",
    response_model=RegisterResponse,
    status_code=201,
    dependencies=[Depends(require_full_key)],
    responses={
        404: {"description": "No such extraction in this workspace, or registers are off."},
        409: {"description": "The extraction is still running, or the workspace is full."},
    },
)
def create_register(
    request: RegisterCreateRequest,
    http_request: Request,
    settings: SettingsDep,
    store: StoreDep,
    repository: VectorRepositoryDep,
    owner: TraceOwnerDep,
    grant: Annotated[KeyGrant, Depends(request_grant)],
) -> RegisterResponse:
    fields, filenames, rows = finished_extraction(request.extraction_id, settings, owner)
    try:
        register = store.add(
            workspace=workspace_of(settings),
            name=request.name,
            fields=fields,
            created_by=grant.name,
            filenames=None if request.tags or request.all_documents else filenames,
            tags=request.tags or (),
            rows=rows,
        )
    except RegisterLimitError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"This workspace already has {MAX_REGISTERS_PER_WORKSPACE} registers: "
            "delete some first.",
        ) from exc
    audit("register.create", workspace=register.workspace, register=register.id)
    _look_now(http_request)
    return _one(register, store, settings, repository)


def _look_now(http_request: Request) -> None:
    """Have the loop look now rather than within a minute."""

    updates = getattr(http_request.app.state, "registers", None)
    if isinstance(updates, RegisterUpdates):
        updates.resume()


def _one(
    register: Register, store: RegisterStore, settings: AppSettings, repository: VectorRepository
) -> RegisterResponse:
    rows = _rows(store, register, repository.filename_metadata(settings), values=False)
    return _response(register, rows, settings)


@router.get(
    "/registers/{register_id}",
    response_model=RegisterRowsResponse,
    dependencies=[Depends(require_api_key)],
)
def read_register(
    register_id: str,
    settings: SettingsDep,
    store: StoreDep,
    repository: VectorRepositoryDep,
    view: ViewDep,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_ROWS)] = DEFAULT_PAGE_ROWS,
) -> RegisterRowsResponse:
    """A page of the register's rows, one per document it covers."""

    register = _existing(store, register_id, workspace_of(settings))
    rows = _rows(store, register, repository.filename_metadata(settings))
    shown = view.of(register, rows)
    return RegisterRowsResponse(
        register_info=_response(register, rows, settings),
        rows=[_row_response(each) for each in shown[offset : offset + limit]],
        total=len(shown),
        uncertain=sum(bool(each.uncertain) for each in shown),
    )


@router.get(
    "/registers/{register_id}/csv",
    response_class=Response,
    dependencies=[Depends(require_api_key)],
    responses={200: {"content": {"text/csv": {}}}},
)
def register_csv(
    register_id: str,
    settings: SettingsDep,
    store: StoreDep,
    repository: VectorRepositoryDep,
    view: ViewDep,
) -> Response:
    """Every row the filters leave, as an extraction's CSV: the values, then where each
    was read, then what to know of the row."""

    register = _existing(store, register_id, workspace_of(settings))
    shown = view.of(register, _rows(store, register, repository.filename_metadata(settings)))
    names = [each.name for each in register.fields]
    out = io.StringIO()
    writer = csv.writer(out)
    header = ["document", *names, *(f"{name} (source)" for name in names), "note"]
    writer.writerow([_harmless(cell) for cell in header])
    for each in shown:
        values = {value["field"]: value for value in each.row.stored.values}
        cells = [
            each.row.filename,
            *(str(values.get(name, {}).get("value") or "") for name in names),
            *(_where(values.get(name)) for name in names),
            _note(each),
        ]
        writer.writerow([_harmless(cell) for cell in cells])
    return Response(
        out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": "attachment; "
            f"filename*=UTF-8''{quote(re.sub(r'[/\\\\]', '-', register.name))}.csv"
        },
    )


_PLAIN_NUMBER_RE = re.compile(r"-\d[\d.,]*\s?%?")


def _harmless(text: str) -> str:
    """``text`` with a leading ' where a spreadsheet would run it as a formula, as the
    CLI's and the UI's CSVs have it: a document can say "=HYPERLINK(...)"."""

    if text.startswith(("=", "+", "-", "@", "\t", "\r")) and not _PLAIN_NUMBER_RE.fullmatch(text):
        return f"'{text}"
    return text


def _where(value: dict[str, Any] | None) -> str:
    status = "not_read" if value is None else value["status"]
    if status in ("not_found", "not_read"):
        return status.replace("_", " ")
    if status == "unsupported":
        return "no source cited"
    assert value is not None
    pages = "; ".join(dict.fromkeys(f"p. {source['page']}" for source in value["sources"]))
    return f"{pages} doesn't state it" if status == "not_in_source" else pages


_STATE_NOTES = {
    "changed": "of an earlier version of the document",
    "waiting": "not read yet",
    "failed": "couldn't be read",
}


def _note(shown: ShownRow) -> str:
    stored = shown.row.stored
    notes = [
        _STATE_NOTES.get(shown.row.state, ""),
        stored.error or "",
        stored.incomplete or "",
        "reply cut off: fields after the cut may be missing" if stored.truncated else "",
        "the model read only part of the prompt: fields may be missing"
        if stored.prompt_cut
        else "",
        f"not compared: {', '.join(shown.uncertain)}" if shown.uncertain else "",
    ]
    return "; ".join(filter(None, notes))


@router.patch(
    "/registers/{register_id}",
    response_model=RegisterResponse,
    dependencies=[Depends(require_full_key)],
)
def rename_register(
    register_id: str,
    request: RegisterRenameRequest,
    settings: SettingsDep,
    store: StoreDep,
    repository: VectorRepositoryDep,
) -> RegisterResponse:
    register = _existing(store, register_id, workspace_of(settings))
    store.rename(register.id, request.name)
    audit("register.rename", workspace=register.workspace, register=register.id)
    return _one(_existing(store, register_id, register.workspace), store, settings, repository)


@router.post(
    "/registers/{register_id}/run",
    response_model=RegisterResponse,
    status_code=202,
    dependencies=[Depends(require_full_key)],
)
def run_register(
    register_id: str,
    http_request: Request,
    settings: SettingsDep,
    store: StoreDep,
    repository: VectorRepositoryDep,
) -> RegisterResponse:
    """Read what is waiting now, and the documents that couldn't be read once more."""

    register = _existing(store, register_id, workspace_of(settings))
    store.retry_failed(register.id)
    _look_now(http_request)
    return _one(register, store, settings, repository)


@router.delete(
    "/registers/{register_id}", status_code=204, dependencies=[Depends(require_full_key)]
)
def delete_register(register_id: str, settings: SettingsDep, store: StoreDep) -> Response:
    register = _existing(store, register_id, workspace_of(settings))
    store.delete(register.id)
    audit("register.delete", workspace=register.workspace, register=register.id)
    return Response(status_code=204)


def register(app: FastAPI) -> None:
    app.include_router(router)
