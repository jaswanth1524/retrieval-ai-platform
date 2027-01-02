"""Questions, batches, summaries, and a text or an answer checked again."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from api.citations import ANSWER_STATUSES
from api.documents import MAX_TAGS_PER_DOCUMENT
from api.schemas.answers import (
    AnswerCheckResponse,
    CalculationQuery,
    CitationResponse,
    RegisterUseResponse,
)
from api.schemas.limits import (
    MAX_QUESTION_CHARS,
    REGISTER_ROW_MAX_CHARS,
    REQUEST_CHUNK_IDS_MAX,
    REQUEST_FILENAMES_MAX,
    REQUEST_HISTORY_MAX_MESSAGES,
    REQUEST_HISTORY_MESSAGE_MAX_CHARS,
    REQUEST_MAX_CONTEXT_CHUNKS_MAX,
    REQUEST_RERANK_TOP_K_MAX,
    REQUEST_TEMPERATURE_MAX,
    REQUEST_TEMPERATURE_MIN,
    REQUEST_TRACE_ID_MAX_CHARS,
    SEARCH_SECTION_MAX_CHARS,
    SEARCH_WORKSPACES_MAX,
    RequestChunkId,
    RequestFilename,
    RequestProvider,
    RequestTag,
)
from api.schemas.traces import TimingsResponse, UsageResponse
from api.settings import SUMMARY_DOCUMENTS_LIMIT, AnswerFormat, normalize_answer_language


class PassageNarrowing(BaseModel):
    """Where in the documents to look, shared by POST /search and questions. Every field
    narrows the same hybrid search, fusion and rerank; none replaces them."""

    # Passages on a page in this range (either end optional): one that starts before
    # page_min but runs onto it (a passage crossing a page break) counts too.
    page_min: int | None = Field(default=None, ge=1)
    page_max: int | None = Field(default=None, ge=1)
    # Passages under exactly this section label (as citations show it).
    section: str | None = Field(default=None, min_length=1, max_length=SEARCH_SECTION_MAX_CHARS)
    # Documents to leave out.
    exclude_filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    # Only these passages, by chunk id.
    chunk_ids: list[RequestChunkId] | None = Field(
        default=None, min_length=1, max_length=REQUEST_CHUNK_IDS_MAX
    )
    # Passages to leave out, by chunk id ("answer again without this source").
    exclude_chunk_ids: list[RequestChunkId] | None = Field(
        default=None, min_length=1, max_length=REQUEST_CHUNK_IDS_MAX
    )
    # Documents uploaded in this range (Unix seconds, either end optional). Documents
    # indexed before upload times were recorded have none and are left out by it.
    uploaded_after: float | None = Field(default=None, ge=0)
    uploaded_before: float | None = Field(default=None, ge=0)
    # Documents whose own date (a PDF's or Office file's last-modified property) is in
    # this range. A document without one — most formats, and everything indexed before
    # dates were read, until re-indexed — is left out by either end.
    doc_date_after: float | None = Field(default=None, ge=0)
    doc_date_before: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _page_range_in_order(self) -> PassageNarrowing:
        if self.page_min is not None and self.page_max is not None:
            if self.page_min > self.page_max:
                raise ValueError("page_min must not be greater than page_max.")
        if self.uploaded_after is not None and self.uploaded_before is not None:
            if self.uploaded_after > self.uploaded_before:
                raise ValueError("uploaded_after must not be later than uploaded_before.")
        if self.doc_date_after is not None and self.doc_date_before is not None:
            if self.doc_date_after > self.doc_date_before:
                raise ValueError("doc_date_after must not be later than doc_date_before.")
        return self


class HistoryMessageRequest(BaseModel):
    """One prior turn of client-sent conversation history."""

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=REQUEST_HISTORY_MESSAGE_MAX_CHARS)


class QuestionRequest(PassageNarrowing):
    """Question-answering request."""

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    llm_provider: RequestProvider | None = None
    rerank_top_k: int | None = Field(default=None, ge=1, le=REQUEST_RERANK_TOP_K_MAX)
    max_context_chunks: int | None = Field(default=None, ge=1, le=REQUEST_MAX_CONTEXT_CHUNKS_MAX)
    llm_temperature: float | None = Field(
        default=None, ge=REQUEST_TEMPERATURE_MIN, le=REQUEST_TEMPERATURE_MAX
    )
    # Restricts retrieval to these documents only, when given. None/omitted searches
    # the whole collection — the pre-existing behavior. Capped like every other
    # list-valued request field here: it becomes a Qdrant MatchAny filter that gets
    # rebuilt once per query variant when query expansion is on, so an unbounded list
    # is unbounded server-side work driven entirely by the client.
    filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    # Prior turns of the conversation, oldest first. None/omitted (the pre-existing
    # behavior) skips the condense step entirely — the server itself stores no
    # conversation state, the client resends what it wants remembered each request.
    history: list[HistoryMessageRequest] | None = Field(
        default=None, max_length=REQUEST_HISTORY_MAX_MESSAGES
    )
    # Restricts retrieval to documents carrying any of these tags (and, with
    # `filenames`, also to those files).
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )
    # False skips the answer cache's lookup (Regenerate); the new answer is still cached.
    use_cache: bool = True
    # This answer's layout and language, over ANSWER_FORMAT / ANSWER_LANGUAGE.
    answer_format: AnswerFormat | None = None
    answer_language: str | None = Field(default=None, max_length=40)
    # Stricter answers, for checking what the documents say: only the matched passages
    # in the prompt (no neighbouring text), and no answer from weak matches (nothing
    # cleared the relevance bar: "not found", rather than the closest passages).
    passages_only: bool = False
    strong_matches_only: bool = False
    workspaces: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=SEARCH_WORKSPACES_MAX,
        description="Answer from these workspaces together (WORKSPACES_ENABLED; "
        '"default" is the default one) instead of the request\'s alone: each is '
        "searched with its own settings, the passages merged by rerank score, and each "
        "citation names its workspace. The request's workspace (X-Workspace) sets the "
        "model and answer settings. The key must be allowed every one. Not cached; an "
        "answer across workspaces can't be continued or rerun.",
    )

    @field_validator("answer_language", mode="after")
    @classmethod
    def _check_answer_language(cls, value: str | None) -> str | None:
        return None if value is None else normalize_answer_language(value)

    @model_validator(mode="after")
    def _validate_context_within_rerank(self) -> QuestionRequest:
        # Shape-level rule (both fields present and internally inconsistent) -> 422
        # via FastAPI's built-in validation error handler. This is distinct from the
        # fused_top_n business rule in RagPipeline.answer, which depends on live
        # server config and therefore surfaces as a 400 through RetrievalConfigError.
        if (
            self.rerank_top_k is not None
            and self.max_context_chunks is not None
            and self.max_context_chunks > self.rerank_top_k
        ):
            raise ValueError("max_context_chunks cannot exceed rerank_top_k.")
        return self


# Questions one POST /questions/batch answers (each its own retrieval and LLM call).
BATCH_MAX_QUESTIONS = 20


BatchQuestion = Annotated[str, StringConstraints(min_length=1, max_length=MAX_QUESTION_CHARS)]


class BatchQuestionRequest(QuestionRequest):
    """Several questions answered one after another, with the same scope and options
    (POST /questions/batch): a checklist of questions over a set of documents. No
    conversation history: each question stands alone."""

    question: str = Field(default="", max_length=0)
    questions: list[BatchQuestion] = Field(min_length=1, max_length=BATCH_MAX_QUESTIONS)
    history: list[HistoryMessageRequest] | None = Field(default=None, max_length=0)
    # One workspace per batch (its X-Workspace).
    workspaces: list[str] | None = Field(default=None, max_length=0)


class BatchAnswerResponse(BaseModel):
    question: str
    # The answer, or why this question failed (the others still ran).
    answer: QuestionResponse | None = None
    error: str | None = None


class BatchQuestionResponse(BaseModel):
    answers: list[BatchAnswerResponse]


class BatchJobStartedResponse(BaseModel):
    """POST /questions/batch/jobs: the job to follow (GET /questions/batch/jobs/{id})."""

    batch_id: str
    total: int


class BatchJobResponse(BaseModel):
    """A background batch: its answers so far, in question order."""

    batch_id: str
    # "queued", "running", "done", "cancelled" or "failed". Extensible.
    state: str = Field(
        json_schema_extra={
            "x-extensible-enum": ["queued", "running", "done", "cancelled", "failed"]
        }
    )
    total: int
    done: int
    answers: list[BatchAnswerResponse]
    created_at: float
    finished_at: float | None = None
    error: str | None = None


class QuestionResponse(BaseModel):
    """Grounded answer response."""

    answer: str
    sources: list[CitationResponse]
    timings: TimingsResponse | None = None
    trace_id: str | None = None
    # Served from the answer cache: no retrieval or generation ran for this request.
    cached: bool = False
    # "no_context": retrieval found nothing to use (nothing cleared the rerank bar, with
    # RERANK_FALLBACK_COUNT=0); "insufficient_context": the model said the documents
    # don't cover the question (citing nothing, or citing only to say so); "uncited": it
    # answered without citing a source. Extensible: show an unknown value as "answered".
    answer_status: str = Field(
        default="answered", json_schema_extra={"x-extensible-enum": list(ANSWER_STATUSES)}
    )
    # Best cross-encoder score (0-1) among the candidates, whether or not it was kept.
    top_rerank_score: float | None = None
    # The relevance bar the answer was given under (RERANK_MIN_SCORE or the
    # workspace's), to compare top_rerank_score with.
    rerank_min_score: float | None = None
    # No passage cleared RERANK_MIN_SCORE: the answer comes from the closest ones
    # (RERANK_FALLBACK_COUNT), which the model was told match the question only weakly.
    weak_matches: bool = False
    # The provider stopped at the token limit (LLM_MAX_TOKENS): the answer is cut off.
    truncated: bool = False
    # Continuing (POST /questions/continue) added nothing: the model replied empty or
    # only repeated the answer. It is still cut off; another Continue would most likely
    # do the same (raise LLM_MAX_TOKENS, or ask again).
    nothing_added: bool = False
    # The model cited nothing; its citations were added by matching its sentences to the
    # sources (CITATION_RETRY_MODE), so check them ("auto-cited" in the UI).
    citation_backfilled: bool = False
    unsupported_claims: int = 0
    unsupported_numbers: int = 0
    # The answer's LLM reply was reused from an identical earlier call (PROMPT_CACHE_SIZE).
    prompt_cached: bool = False
    # The provider read far less of the prompt than was sent: cut to fit its context
    # window, grounding rules first (raise OLLAMA_NUM_CTX).
    prompt_cut: bool = False
    # What was searched when it differs from the question: a follow-up's rewrite (the
    # stream's `done` frame carries the same).
    retrieval_query: str | None = None
    # Suggested next questions (FOLLOWUPS_ENABLED); empty when off or none were found.
    # Picked passages (chunk_ids) the prompt had no room for: past max_context_chunks,
    # past the reranker's candidates, or cut to fit the context window.
    passages_left_out: int = 0
    # What a register said on the question (REGISTER_ANSWERS).
    register_use: RegisterUseResponse | None = None
    followups: list[str] = []
    # None when the provider reported no usage, and on a cache hit.
    usage: UsageResponse | None = None
    # Each sentence against the passages it cites (ANSWER_SELF_CHECK); None when off or
    # the answer cites nothing.
    verification: list[AnswerCheckResponse] | None = None
    # The answer had more sentences than that check looks at (200).
    verification_more: bool = False


class ContinueRequest(BaseModel):
    """Continue an answer cut off at the token limit (POST /questions/continue)."""

    # The cut-off answer's trace (its `trace_id` from `done`).
    trace_id: str = Field(min_length=1, max_length=REQUEST_TRACE_ID_MAX_CHARS)


class SummaryRequest(BaseModel):
    """Summarize one whole document, compare two, or write one brief across several
    (POST /questions/summary)."""

    mode: Literal["summarize", "compare", "brief"]
    # One document to summarize, two (different ones) to compare, two up to
    # SUMMARY_MAX_DOCUMENTS (different ones) for a brief.
    filenames: list[RequestFilename] = Field(min_length=1, max_length=SUMMARY_DOCUMENTS_LIMIT)
    # What to concentrate on ("deadlines", "risks"); omitted for a general summary.
    instruction: str | None = Field(default=None, max_length=MAX_QUESTION_CHARS)
    llm_provider: RequestProvider | None = None
    llm_temperature: float | None = Field(
        default=None, ge=REQUEST_TEMPERATURE_MIN, le=REQUEST_TEMPERATURE_MAX
    )
    # False skips the answer cache's lookup (Regenerate); the new summary is still cached.
    use_cache: bool = True
    # Only part of the document (a summary of one document): a page range, or one
    # section by its exact label.
    page_min: int | None = Field(default=None, ge=1)
    page_max: int | None = Field(default=None, ge=1)
    section: str | None = Field(default=None, min_length=1, max_length=SEARCH_SECTION_MAX_CHARS)

    @model_validator(mode="after")
    def _validate_document_count(self) -> SummaryRequest:
        distinct = len(set(self.filenames))
        if distinct != len(self.filenames):
            raise ValueError("each document may be named once")
        if self.mode == "compare" and distinct != 2:
            raise ValueError("compare takes two different documents")
        if self.mode == "summarize" and distinct != 1:
            raise ValueError("summarize takes one document")
        if self.mode == "brief" and distinct < 2:
            raise ValueError("a brief takes two documents or more")
        narrowed = self.page_min is not None or self.page_max is not None or self.section
        if narrowed and self.mode != "summarize":
            raise ValueError("a page range or section narrows a summary of one document")
        return self


class SummaryResponse(QuestionResponse):
    """A summary or comparison: an answer, plus how much of the documents it read."""

    # Passages read, of the passages the documents hold. Fewer when a long document was
    # read at evenly spaced passages (SUMMARY_MAX_BATCHES parts per request).
    chunks_read: int = 0
    chunks_total: int = 0
    # Parts left out after their call failed twice, and parts whose notes stopped at
    # the token limit: the summary may miss what they held.
    parts_skipped: int = 0
    notes_truncated: int = 0


# A text sent to POST /questions/verify, at most (a page of an answer or an email).
VERIFY_MAX_CHARS = 8000


class VerifyRequest(BaseModel):
    """A text to check against the documents, sentence by sentence (no LLM call)."""

    text: str = Field(min_length=1, max_length=VERIFY_MAX_CHARS)
    filenames: list[RequestFilename] | None = Field(
        default=None, min_length=1, max_length=REQUEST_FILENAMES_MAX
    )
    tags: list[RequestTag] | None = Field(
        default=None, min_length=1, max_length=MAX_TAGS_PER_DOCUMENT
    )


class VerifySentenceResponse(BaseModel):
    sentence: str
    # "supported" (a passage says it: ``quote``), "numbers_differ" (a passage says
    # it with other numbers: ``missing_numbers`` are the sentence's it lacks),
    # "unsupported" (no passage found says it), "no_claim" (too short to check).
    # A recheck also has "other_language" (see AnswerCheckResponse).
    # Extensible.
    status: str = Field(
        json_schema_extra={
            "x-extensible-enum": [
                "supported",
                "numbers_differ",
                "unsupported",
                "no_claim",
                "other_language",
            ]
        }
    )
    filename: str | None = None
    page: int | None = None
    section: str | None = None
    chunk_id: str | None = None
    quote: str | None = None
    rerank_score: float | None = None
    missing_numbers: list[str] = []


class VerifyResponse(BaseModel):
    sentences: list[VerifySentenceResponse]
    # The text had more sentences than are checked at once (the first ones were).
    more: bool = False
    # The scope (filenames, tags) names no indexed document: nothing was searched, and
    # ``sentences`` is empty — a typo'd name, not text the documents don't support.
    empty_scope: bool = False


# Sources a recheck looks at (an answer cites at most max_context_chunks of them).
RECHECK_MAX_SOURCES = 50


class RecheckSource(BaseModel):
    source_number: int = Field(ge=1)
    filename: RequestFilename
    chunk_id: str = Field(min_length=1, max_length=128)
    # The source's calculation (its `query`), done again over the document as it is now.
    calculation: CalculationQuery | None = None
    # Its row of a register, as the answer had it.
    register_row: str | None = Field(default=None, max_length=REGISTER_ROW_MAX_CHARS)


class RecheckRequest(BaseModel):
    """A saved answer and the passages it cited, checked against the documents now."""

    answer: str = Field(min_length=1, max_length=VERIFY_MAX_CHARS)
    sources: list[RecheckSource] = Field(min_length=1, max_length=RECHECK_MAX_SOURCES)


class RecheckSourceResponse(BaseModel):
    source_number: int
    filename: str
    chunk_id: str
    # "unchanged" (the passage is still indexed as it was), "changed" (its document
    # was re-indexed or uploaded again: the passage reads differently now), "deleted"
    # (the document is gone). Extensible.
    state: str = Field(json_schema_extra={"x-extensible-enum": ["unchanged", "changed", "deleted"]})


class RecheckResponse(BaseModel):
    sources: list[RecheckSourceResponse]
    # Each sentence against the cited passages as they are now (a changed document's
    # closest passages, searched within it).
    sentences: list[VerifySentenceResponse]
    # No cited document is gone and no sentence is unsupported or states other numbers
    # (false when the answer had more sentences than were checked, or a cited passage
    # changed and the answer is in another language than it).
    still_holds: bool
    # The answer had more sentences than one recheck looks at (MAX_VERIFY_SENTENCES).
    more: bool = False
