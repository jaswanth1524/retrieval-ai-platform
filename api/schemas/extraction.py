"""Fields read out of documents, and the registers they are kept as."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, model_validator

from api.documents import MAX_TAGS_PER_DOCUMENT
from api.schemas.answers import CitationResponse
from api.schemas.limits import RequestFilename, RequestTag


class ExtractionFieldRequest(BaseModel):
    # How the value is named in the table (letters, digits, spaces, _ and -).
    name: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[\w -]+$")]
    # What to look for, for the model ("the total contract value, with its currency").
    description: Annotated[str, StringConstraints(max_length=300)] = ""


class ExtractionRequest(BaseModel):
    """POST /extractions: these fields read out of each of these documents."""

    fields: Annotated[list[ExtractionFieldRequest], Field(min_length=1, max_length=20)]
    filenames: Annotated[list[RequestFilename], Field(min_length=1, max_length=50)]


class ExtractedValueResponse(BaseModel):
    field: str
    # "found" (a value citing the document), "unsupported" (a value citing none of its
    # passages), "not_in_source" (its figure isn't in the passages it cites), "not_found"
    # or "not_read" (its model call failed; the row's ``incomplete`` says why). Extensible.
    status: str = Field(
        json_schema_extra={
            "x-extensible-enum": [
                "found",
                "unsupported",
                "not_in_source",
                "not_found",
                "not_read",
            ]
        }
    )
    value: str | None = None
    sources: list[CitationResponse] = []


class ExtractionRowResponse(BaseModel):
    filename: str
    values: list[ExtractedValueResponse] = []
    # Why this document couldn't be read (the others still were).
    error: str | None = None
    # The model's reply stopped at the token limit: fields after the cut read as
    # not found (a smaller field list per run, or a higher LLM_MAX_TOKENS, reads them).
    truncated: bool = False
    # The model server read only part of a prompt (raise OLLAMA_NUM_CTX): fields whose
    # passages it never saw read as not found.
    prompt_cut: bool = False
    # Fields whose model call failed, and why, when others were read.
    incomplete: str | None = None


class ExtractionStartedResponse(BaseModel):
    """POST /extractions: the job to follow (GET /extractions/{id})."""

    extraction_id: str
    total: int


class ExtractionResponse(BaseModel):
    """An extraction: its rows so far, in the order the documents were asked for."""

    extraction_id: str
    # "queued", "running", "done", "cancelled" or "failed". Extensible.
    state: str = Field(
        json_schema_extra={
            "x-extensible-enum": ["queued", "running", "done", "cancelled", "failed"]
        }
    )
    fields: list[str]
    total: int
    done: int
    rows: list[ExtractionRowResponse]
    created_at: float
    finished_at: float | None = None
    error: str | None = None


RegisterName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]


class RegisterCreateRequest(BaseModel):
    """POST /registers: a finished extraction kept as a register. It covers the documents
    the extraction read, unless told to cover more: each one costs model calls."""

    name: RegisterName
    extraction_id: str = Field(max_length=64)
    # Every document with any of these tags, now and later.
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )
    # Every document of the workspace, now and later.
    all_documents: bool = False

    @model_validator(mode="after")
    def _validate_one_scope(self) -> RegisterCreateRequest:
        if self.tags and self.all_documents:
            raise ValueError("Give tags or all_documents, not both.")
        return self


class RegisterRenameRequest(BaseModel):
    name: RegisterName


class RegisterFieldResponse(BaseModel):
    name: str
    description: str = ""


class RegisterResponse(BaseModel):
    id: str
    name: str
    fields: list[RegisterFieldResponse]
    # What it covers: these documents, those with any of the tags, or every one.
    filenames: list[str] | None = None
    tags: list[str] = []
    all_documents: bool = False
    created_at: float
    # The name of the key that made it.
    created_by: str
    # The indexed documents it covers, and of them those not read (again) yet and those
    # that couldn't be.
    documents: int
    waiting: int
    failed: int
    # Whether new and changed documents are read (EXTRACTION_ENABLED).
    updating: bool


class RegisterListResponse(BaseModel):
    registers: list[RegisterResponse]


class RegisterSourceResponse(BaseModel):
    """The passage a value was read from."""

    page: int
    section: str
    chunk_id: str
    quotes: list[str] = []


class RegisterValueResponse(BaseModel):
    field: str
    # As an extracted value's (ExtractedValueResponse). Extensible.
    status: str = Field(
        json_schema_extra={
            "x-extensible-enum": [
                "found",
                "unsupported",
                "not_in_source",
                "not_found",
                "not_read",
            ]
        }
    )
    value: str | None = None
    sources: list[RegisterSourceResponse] = []


class RegisterRowResponse(BaseModel):
    """One document of a register."""

    filename: str
    # "read"; "changed": its values are of an earlier version, and it is read again;
    # "waiting": not read yet; "failed": it couldn't be read (``error``). Extensible.
    state: str = Field(
        json_schema_extra={"x-extensible-enum": ["read", "changed", "waiting", "failed"]}
    )
    values: list[RegisterValueResponse] = []
    error: str | None = None
    # As an extraction's row.
    truncated: bool = False
    prompt_cut: bool = False
    incomplete: str | None = None
    read_at: float | None = None
    # The version of the document the values were read from.
    content_sha256: str | None = None
    # The filtered fields this document can't be held against: no value, one its document
    # doesn't surely state, another currency, or one that isn't an amount or a date as it
    # stands. It is shown all the same.
    uncertain: list[str] = []


class RegisterRowsResponse(BaseModel):
    """GET /registers/{id}: a page of its rows, filtered and sorted."""

    register_info: RegisterResponse
    rows: list[RegisterRowResponse]
    # The rows the filters leave, on every page, and how many of them are uncertain.
    total: int
    uncertain: int
