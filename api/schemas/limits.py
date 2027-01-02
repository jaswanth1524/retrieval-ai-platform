"""Bounds on what a request may carry, and the item types that hold to them."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import StringConstraints

from api.calculation import NAME_MAX_CHARS

# Bounds for per-question retrieval/generation overrides accepted by QuestionRequest.
# rrf_k and fused_top_n stay server-only (hybrid retrieval / RRF fusion is spec-pinned
# by CLAUDE.md) — only these fields are ever user-adjustable per request.
REQUEST_RERANK_TOP_K_MAX = 50


REQUEST_MAX_CONTEXT_CHUNKS_MAX = 20


REQUEST_TEMPERATURE_MIN = 0.0


REQUEST_TEMPERATURE_MAX = 2.0


# One question's text (and a search query, and a rated question). The frontend's
# MAX_QUESTION_CHARS (src/utils/limits.ts) must match; tests/test_schemas_limits.py checks.
MAX_QUESTION_CHARS = 4000


# Providers a question may name per request (routes/questions.py's allowlist reads these).
RequestProvider = Literal["ollama", "openai", "openai_compatible", "anthropic"]


# Bounds for the client-sent conversation history on QuestionRequest. The server
# also has its own conversation_max_history_messages setting for further truncation;
# these are the hard request-shape limits enforced regardless of server config.
REQUEST_HISTORY_MAX_MESSAGES = 12


REQUEST_HISTORY_MESSAGE_MAX_CHARS = 4000


# Upper bound on the per-request search scope. Generous relative to any realistic
# self-hosted corpus — this exists to stop an unbounded client-supplied list, not to
# constrain legitimate scoping.
REQUEST_FILENAMES_MAX = 500


# A section filter on POST /search; stored labels are capped well below it
# (parsers.common.MAX_SECTION_CHARS).
SEARCH_SECTION_MAX_CHARS = 200


# Per-item caps on client-sent lists, which were capped only in count: one feedback row
# could carry ~1 MB of filenames, and question scopes are copied into every trace and
# answer-cache key. Generous on purpose: uploads cap names at 255 bytes, but documents
# indexed before that may carry longer ones; stored tags are at most 40 characters, but
# question tags are whitespace-collapsed before matching, so a padded one still works.
REQUEST_FILENAME_MAX_CHARS = 1024


REQUEST_TAG_MAX_CHARS = 128


# Names one POST /documents/missing may ask about (the body stays under the JSON cap).
MISSING_DOCUMENTS_MAX = 2000


# The most documents one page of GET /documents returns.
DOCUMENT_PAGE_MAX = 5000


# Trace ids are 32 hex characters (uuid4().hex).
REQUEST_TRACE_ID_MAX_CHARS = 64


# Feedback limits, shared with a backup restore (api/restore.py) so a restored row is one
# POST /feedback could have stored. A citation number is an answer's [n]: a few dozen at
# most, and an unbounded int overflowed sqlite's INTEGER into a 500.
FEEDBACK_EXCERPT_MAX_CHARS = 2000


FEEDBACK_CITED_FILENAMES_MAX = 50


FEEDBACK_CITATION_NUMBER_MAX = 1000


# Passages a question or search may be narrowed to (picked in the Search panel). Chunk
# ids are 20 hex characters (documents.build_chunk_id).
# A URL document's own refresh interval is at most a year (in minutes).
MAX_REFRESH_MINUTES = 525_600


REQUEST_CHUNK_IDS_MAX = 100


REQUEST_CHUNK_ID_MAX_CHARS = 64


RequestFilename = Annotated[str, StringConstraints(max_length=REQUEST_FILENAME_MAX_CHARS)]


RequestTag = Annotated[str, StringConstraints(max_length=REQUEST_TAG_MAX_CHARS)]


RequestChunkId = Annotated[
    str, StringConstraints(min_length=1, max_length=REQUEST_CHUNK_ID_MAX_CHARS)
]


# A sheet's or column's name, or a value, in a calculation's request.
CALCULATION_NAME_MAX_CHARS = NAME_MAX_CHARS


# A source's row of a register, as a saved answer sends it back.
REGISTER_ROW_MAX_CHARS = 4000


FEEDBACK_LIST_MAX_LIMIT = 500


# Workspaces one search or answer may span (each is a full search and rerank).
SEARCH_WORKSPACES_MAX = 10
