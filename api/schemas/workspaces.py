"""Workspaces: their settings, word list and answer cache."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from api.glossary import MAX_ENTRIES as GLOSSARY_MAX_ENTRIES
from api.glossary import MAX_MEANING_CHARS as GLOSSARY_MEANING_MAX_CHARS
from api.glossary import MAX_TERM_CHARS as GLOSSARY_TERM_MAX_CHARS
from api.schemas.limits import REQUEST_RERANK_TOP_K_MAX
from api.settings import AnswerFormat, normalize_answer_language


class WorkspaceCreateRequest(BaseModel):
    """Create a workspace (POST /workspaces); see api/workspaces.py for the name rule."""

    name: str = Field(min_length=1, max_length=64)


class WorkspaceResponse(BaseModel):
    name: str


class CachedQuestionResponse(BaseModel):
    question: str
    age_seconds: float


class AnswerCacheResponse(BaseModel):
    """GET /answer-cache: this workspace's cached answers (ANSWER_CACHE_SIZE)."""

    enabled: bool
    entries: list[CachedQuestionResponse]
    total_entries: int
    max_entries: int
    ttl_seconds: float
    in_flight: int


class AnswerCacheClearResponse(BaseModel):
    removed: int


class WorkspaceSettingsRequest(BaseModel):
    """A workspace's own relevance and answer settings (PUT /workspaces/{name}/settings).
    Each one unset (null) is the server's; the PUT replaces them all."""

    rerank_min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    recency_boost_weight: float | None = Field(default=None, ge=0.0, le=1.0)
    answer_language: str | None = Field(default=None, max_length=40)
    answer_format: AnswerFormat | None = None
    rerank_fallback_count: int | None = Field(default=None, ge=0, le=20)
    rerank_relative_floor: float | None = Field(default=None, ge=0.0, le=1.0)
    max_context_chunks: int | None = Field(default=None, ge=1, le=REQUEST_RERANK_TOP_K_MAX)
    followups_enabled: bool | None = None

    @field_validator("answer_language")
    @classmethod
    def _check_answer_language(cls, value: str | None) -> str | None:
        return None if value is None else normalize_answer_language(value)


class WorkspaceSettingsResponse(BaseModel):
    """A workspace's own settings (``settings``; unset ones null), and what its requests
    run with (``effective``: those, else the server's)."""

    workspace: str
    settings: WorkspaceSettingsRequest
    effective: WorkspaceSettingsRequest


class GlossaryItem(BaseModel):
    """One word-list entry: people ask with ``term``, the documents say ``meaning``."""

    term: str = Field(min_length=1, max_length=GLOSSARY_TERM_MAX_CHARS)
    meaning: str = Field(min_length=1, max_length=GLOSSARY_MEANING_MAX_CHARS)


class GlossaryRequest(BaseModel):
    """A workspace's word list (PUT /workspaces/{name}/glossary), replaced whole."""

    entries: list[GlossaryItem] = Field(max_length=GLOSSARY_MAX_ENTRIES)


class GlossaryResponse(BaseModel):
    workspace: str
    entries: list[GlossaryItem]
    # False: only in the server's memory (no GLOSSARY_PATH), so a restart loses it.
    kept: bool = True


class WorkspaceListResponse(BaseModel):
    """The workspaces besides the default one (which has no name and is always there)."""

    enabled: bool
    workspaces: list[str]
