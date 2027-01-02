"""Watched-folder routes: what the watcher last saw, and a pass on demand (api/watch.py)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from fastapi import Body, Depends, FastAPI, HTTPException, Request

from api.audit import audit
from api.dependencies import request_grant, require_api_key, require_full_key
from api.keys import KeyGrant
from api.schemas import WatchFolderStatusResponse, WatchScanRequest, WatchStatusResponse
from api.watch import FolderWatcher


def _watcher(request: Request) -> FolderWatcher:
    watcher: FolderWatcher | None = getattr(request.app.state, "watcher", None)
    if watcher is None:
        raise HTTPException(status_code=404, detail="No folder is watched (WATCH_DIR is unset).")
    return watcher


def _watchers(request: Request, grant: KeyGrant) -> list[FolderWatcher]:
    """The watched folders whose workspace ``grant`` may use: a key limited to one
    workspace saw every other's folder path and file names."""

    watchers: list[FolderWatcher] | None = getattr(request.app.state, "watchers", None)
    allowed = [
        watcher
        for watcher in watchers or [_watcher(request)]
        if grant.can_use(getattr(watcher, "workspace", "") or "")
    ]
    if not allowed:
        raise HTTPException(
            status_code=404, detail="No folder is watched for this key's workspaces."
        )
    return allowed


def _workspace_name(watcher: FolderWatcher) -> str:
    return getattr(watcher, "workspace", "") or "default"


def _status(request: Request, grant: KeyGrant) -> WatchStatusResponse:
    """The first folder's status (the fields every client reads), and each folder's."""

    watchers = _watchers(request, grant)
    first = watchers[0]
    folders = [
        WatchFolderStatusResponse.model_validate(
            {
                **asdict(watcher.status()),
                "workspace": _workspace_name(watcher),
            }
        )
        for watcher in watchers
    ]
    return WatchStatusResponse.model_validate({**asdict(first.status()), "folders": folders})


def register(app: FastAPI) -> None:
    """Register the watched-folder routes."""

    # The folder's path, file names and errors: the read key may see them (as it sees
    # the document listing), but only the full key may start a pass.
    @app.get(
        "/watch",
        response_model=WatchStatusResponse,
        dependencies=[Depends(require_api_key)],
    )
    def watch_status(
        request: Request, grant: Annotated[KeyGrant, Depends(request_grant)]
    ) -> WatchStatusResponse:
        return _status(request, grant)

    # The folders of the key's own workspaces only.
    @app.post("/watch/scan", status_code=202, dependencies=[Depends(require_full_key)])
    def watch_scan_now(
        request: Request,
        grant: Annotated[KeyGrant, Depends(request_grant)],
        options: Annotated[WatchScanRequest | None, Body()] = None,
    ) -> WatchStatusResponse:
        options = options or WatchScanRequest()
        watchers = _watchers(request, grant)
        if options.workspace is not None:
            watchers = [w for w in watchers if _workspace_name(w) == options.workspace]
            if not watchers:
                raise HTTPException(
                    status_code=404,
                    detail=f"No watched folder indexes into workspace '{options.workspace}'.",
                )
        # Only where something is held: a yes is for names someone has seen.
        allowing = (
            [w for w in watchers if w.status().held_deletions] if options.allow_deletions else []
        )
        if len(allowing) > 1:
            raise HTTPException(
                status_code=409,
                detail="Several watched folders hold deletions; allow them one at a time, by "
                f"'workspace': {', '.join(_workspace_name(w) for w in allowing)}.",
            )
        for watcher in watchers:
            if watcher in allowing:
                watcher.scan_now(allow_deletions=True, names=options.names)
            else:
                watcher.scan_now()
        # Each folder's workspace (WATCH_DIRS feeds several), not WATCH_WORKSPACE alone.
        for workspace in dict.fromkeys(getattr(w, "workspace", "") for w in watchers):
            allowed = [w for w in allowing if getattr(w, "workspace", "") == workspace]
            if allowed:
                audit("watch.scan", workspace=workspace, allow_deletions=True)
            else:
                audit("watch.scan", workspace=workspace)
        # The status as of the previous pass: the new one runs on the watchers' threads.
        return _status(request, grant)
