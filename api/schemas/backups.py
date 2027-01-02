"""Backups, restores, the consistency check, rebuilds and server moves."""

from __future__ import annotations

from pydantic import BaseModel, Field

from api.schemas.documents import DocumentJobAcceptedResponse


class BackupFileResponse(BaseModel):
    """One backup in BACKUP_DIR (GET /backups)."""

    name: str
    size: int
    created_at: float
    # Checked when it was written: true, false (``problems`` says why), or null when
    # it wasn't checked in this process (written before a restart, or by hand).
    verified: bool | None = None
    problems: list[str] = Field(default_factory=list)


class BackupListResponse(BaseModel):
    """GET /backups: this workspace's scheduled backups, newest first."""

    backups: list[BackupFileResponse]
    interval_hours: float
    keep: int


class BackupRunResponse(BaseModel):
    """POST /backups/run: a backup of this workspace was asked for; it is written on a
    pass that starts now (GET /backups lists it once written)."""

    workspace: str


class BackupDeleteResponse(BaseModel):
    """DELETE /backups/{name}: the stored backup that was deleted."""

    name: str


class DrillDocumentResponse(BaseModel):
    filename: str
    ok: bool
    # Passages its original makes now; as many as the backup says it had (null if not).
    chunks: int = 0
    chunks_then: int | None = None
    error: str | None = None


class BackupDrillResponse(BaseModel):
    """POST /backups/{name}/drill: a restore rehearsed — originals read, parsed and
    chunked, nothing indexed."""

    name: str
    # Documents the backup lists, and those the drill read (a sample, or all).
    listed: int
    checked: int
    failed: int
    documents: list[DrillDocumentResponse]
    problems: list[str] = []
    ok: bool


class BackupCheckResponse(BaseModel):
    """POST /backups/verify, /backups/{name}/verify: a backup read through without
    restoring anything."""

    ok: bool
    documents: int
    originals: int
    originals_missing: int
    versions: int
    feedback: bool
    problems: list[str]
    # By restore's own rules: documents it would queue, and those it would refuse
    # ("name: why"). Reported only: ok is about damage.
    would_restore: int = 0
    rejected: list[str] = []


class ConsistencyRepairRequest(BaseModel):
    """POST /admin/consistency/repair: which of the report's findings to put right
    (each off unless asked for)."""

    delete_orphan_originals: bool = False
    delete_orphan_versions: bool = False
    reindex_incomplete: bool = False
    # Delete orphan originals even when most originals are orphans (which is what a
    # lost index looks like, and then they are the only copies): 409 without it.
    delete_despite_lost_index: bool = False


class ConsistencyRepairResponse(BaseModel):
    originals_deleted: list[str]
    versions_deleted: list[str]
    reindex_jobs: list[DocumentJobAcceptedResponse]
    # Not touched: indexed again meanwhile, in flight, couldn't be removed, or couldn't
    # be queued for a re-index now (a full queue: try again).
    left: list[str]


class MigrateExportStartedResponse(BaseModel):
    """A migration bundle being written in the background: follow it with GET
    /documents/imports/{import_id}, then download it from GET
    /admin/migrate/export/{import_id}."""

    import_id: str


class MigrateImportResponse(BaseModel):
    """POST /admin/migrate/import: the bundle is being unpacked in the background."""

    # Follow it with GET /documents/imports/{import_id} (in the default workspace).
    import_id: str
    # The workspaces the bundle holds, in the order they are unpacked.
    workspaces: list[str]


class RebuildRequest(BaseModel):
    """POST /admin/rebuild's optional body."""

    # The workspace to rebuild, in place of X-Workspace's ("default" for the default
    # one). The way back for one whose collection is gone: the header can't name it.
    workspace: str | None = Field(default=None, max_length=64)


class RebuildResponse(BaseModel):
    """POST /admin/rebuild: stored originals with no document, being indexed again."""

    # Follow it with GET /documents/imports/{import_id}; None when there was nothing
    # to rebuild.
    import_id: str | None = None
    originals: int


class LostIndexResponse(BaseModel):
    """A workspace whose index holds no document while its originals are kept."""

    workspace: str
    originals: int


class LostIndexesResponse(BaseModel):
    """GET /admin/lost-indexes: what /health/ready's ``lost_indexes`` counts, by name."""

    lost: list[LostIndexResponse]


class ConsistencyResponse(BaseModel):
    """GET /admin/consistency: how the index and the stored originals agree. A report
    only: nothing is changed."""

    documents: int
    originals_kept: bool
    problems: int
    originals_without_document: list[str]
    documents_without_original: list[str]
    versions_without_document: list[str]
    incomplete: list[str]
    stale: list[str]
    duplicate_groups: list[list[str]]
    in_flight: list[str]
    # The stored original isn't the version that is indexed (an older one): upload the
    # current file again before re-indexing.
    originals_outdated: list[str] = []
