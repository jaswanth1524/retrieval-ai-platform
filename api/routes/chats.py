"""Chat history on the server (api/chat_history.py): what changed, read, save, delete.

Any key reaches its own history and no other (as ``/shares``: keeping a conversation is
like asking). A conversation belongs to the workspace it was asked in, and is only
shown to, and taken from, a key that may use that workspace.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query

from api.chat_history import (
    CHAT_ID_RE,
    MAX_REVISION,
    TOMBSTONE_DAYS,
    ChatHistoryStore,
    ChatLimitError,
    StaleRevision,
    StoredChat,
    is_conversation,
    shared_owner,
)
from api.dependencies import (
    check_workspace_access,
    get_app_settings,
    get_chat_history_store,
    request_grant,
    require_api_key,
)
from api.keys import KeyGrant
from api.routes.deps import QdrantClientDep
from api.schemas import (
    ChatChangesResponse,
    ChatRecordResponse,
    ChatRevisionResponse,
    ChatSaveRequest,
)
from api.settings import AppSettings
from api.whole_text import whole_text
from api.workspaces import workspace_exists

router = APIRouter()

SettingsDep = Annotated[AppSettings, Depends(get_app_settings)]
GrantDep = Annotated[KeyGrant, Depends(request_grant)]


def _store(
    store: Annotated[ChatHistoryStore | None, Depends(get_chat_history_store)],
) -> ChatHistoryStore:
    if store is None:
        raise HTTPException(
            status_code=404, detail="Chat history on the server is off (CHAT_HISTORY_ENABLED)."
        )
    return store


StoreDep = Annotated[ChatHistoryStore, Depends(_store)]
_CHANGED: dict[int | str, dict[str, Any]] = {
    409: {"description": "It changed on the server since: read it, merge, try again."}
}


def _record(chat: StoredChat) -> ChatRecordResponse:
    return ChatRecordResponse(
        id=chat.id,
        revision=chat.revision,
        deleted_at=chat.deleted_at,
        conversation=chat.conversation,
    )


def _own(store: ChatHistoryStore, grant: KeyGrant, chat_id: str) -> StoredChat | None:
    """The key's own conversation; None for none, or one it may no longer see."""

    chat = store.get(grant.name, chat_id) if CHAT_ID_RE.fullmatch(chat_id) else None
    return chat if chat is not None and grant.can_use(chat.workspace) else None


def _changed(exc: StaleRevision) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail=f"The conversation changed on the server since (revision {exc.revision}).",
    )


@router.get("/chats", response_model=ChatChangesResponse, dependencies=[Depends(require_api_key)])
def chat_changes(
    store: StoreDep, grant: GrantDep, since: Annotated[int, Query(ge=0, le=MAX_REVISION)] = 0
) -> ChatChangesResponse:
    """This key's conversations saved or deleted after revision ``since``, a page at a
    time (``more``: ask again from ``revision``)."""

    found = store.changes(grant.name, since, grant.can_use)
    return ChatChangesResponse(
        owner=grant.name,
        shared=shared_owner(grant),
        history=found.history,
        revision=found.revision,
        more=found.more,
        tombstone_days=TOMBSTONE_DAYS,
        chats=[_record(chat) for chat in found.chats],
    )


@router.get(
    "/chats/{chat_id}", response_model=ChatRecordResponse, dependencies=[Depends(require_api_key)]
)
def read_chat(chat_id: str, store: StoreDep, grant: GrantDep) -> ChatRecordResponse:
    chat = _own(store, grant, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="No such conversation.")
    return _record(chat)


@router.put(
    "/chats/{chat_id}",
    response_model=ChatRevisionResponse,
    dependencies=[Depends(require_api_key)],
    responses={**_CHANGED, 507: {"description": "CHAT_HISTORY_MAX_CONVERSATIONS reached."}},
)
def save_chat(
    chat_id: str,
    request: ChatSaveRequest,
    settings: SettingsDep,
    client: QdrantClientDep,
    store: StoreDep,
    grant: GrantDep,
) -> ChatRevisionResponse:
    conversation = request.conversation
    if not is_conversation(conversation) or conversation["id"] != chat_id:
        raise HTTPException(status_code=422, detail="That is not a conversation with this id.")
    workspace = whole_text(conversation.get("workspace") or "")
    check_workspace_access(grant, workspace)
    if workspace and not (
        settings.workspaces_enabled
        and workspace_exists(client, settings.qdrant_collection, workspace)
    ):
        raise HTTPException(status_code=404, detail=f"No workspace named '{workspace}'.")
    try:
        revision = store.save(grant.name, chat_id, workspace, conversation, request.base_revision)
    except (ValueError, OverflowError) as exc:
        raise HTTPException(status_code=422, detail="That conversation isn't valid JSON.") from exc
    except StaleRevision as exc:
        raise _changed(exc) from exc
    except ChatLimitError as exc:
        raise HTTPException(
            status_code=507,
            detail=f"The server keeps at most {settings.chat_history_max_conversations} "
            "conversations: delete some first.",
        ) from exc
    return ChatRevisionResponse(revision=revision)


@router.delete(
    "/chats/{chat_id}",
    response_model=ChatRevisionResponse,
    dependencies=[Depends(require_api_key)],
    responses=_CHANGED,
)
def delete_chat(
    chat_id: str,
    store: StoreDep,
    grant: GrantDep,
    at: Annotated[float, Query(gt=0, allow_inf_nan=False)],
) -> ChatRevisionResponse:
    """Delete it as of ``at`` (milliseconds): one edited after that is kept (409).
    Revision 0 when this key has none of that id: it is as gone as was asked for."""

    if _own(store, grant, chat_id) is None:
        return ChatRevisionResponse(revision=0)
    try:
        revision = store.delete(grant.name, chat_id, at)
    except StaleRevision as exc:
        raise _changed(exc) from exc
    return ChatRevisionResponse(revision=revision or 0)


def register(app: FastAPI) -> None:
    app.include_router(router)
