"""Citations, calculations and the checks an answer carries."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

from api.calculation import MAX_FILTERS, PLACES_MAX, FilterTest, Operation, Period
from api.schemas.limits import CALCULATION_NAME_MAX_CHARS, REGISTER_ROW_MAX_CHARS


class CitationSpanResponse(BaseModel):
    """The passage of a cited chunk an answer's claim rests on (see api/citations.py)."""

    # Code-point offsets into the chunk's full text (GET /documents/{f}/content).
    start: int
    end: int
    # The passage itself: a client indexing strings differently finds it by search.
    quote: str


class CalculationFilter(BaseModel):
    """One condition on a sheet's rows. Numbers compare as numbers and dates
    (YYYY-MM-DD) as dates; text is matched whatever its letter case."""

    column: str = Field(min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)
    test: FilterTest = "equals"
    value: str = Field(min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)


class CalculationQuery(BaseModel):
    """A calculation over every row of a spreadsheet's sheet."""

    operation: Operation
    # The column to take it of; may be left out only for "count" (the rows themselves).
    # "count_distinct" is how many different values it holds.
    column: str | None = Field(default=None, min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)
    # May be left out when only one sheet has the columns named.
    sheet: str | None = Field(default=None, min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)
    filters: list[CalculationFilter] = Field(default=[], max_length=MAX_FILTERS)
    # A column to give one result for each value of.
    group_by: str | None = Field(default=None, min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)
    # With `group_by` naming a column of dates: one result for each month ("2026-03"),
    # quarter ("2026-Q1") or year.
    group_by_period: Period | None = None
    # Only the rows with the `top` largest values (or the `bottom` smallest): "max" (with
    # `bottom`, "min") lists them, "sum" and "average" take them together. With `group_by`,
    # the groups with the largest or smallest results. `nth`: the last of them alone, so
    # `top` 3 is the third largest.
    top: int | None = Field(default=None, ge=1, le=PLACES_MAX)
    bottom: int | None = Field(default=None, ge=1, le=PLACES_MAX)
    nth: bool = False
    # For "sum" and "count": the percentage that the rows passing `filters` are of those
    # passing these, which are some of `filters`. [] is all rows.
    share_of: list[CalculationFilter] | None = Field(default=None, max_length=MAX_FILTERS)
    # Two values of `group_by` (with `group_by_period`, "2026-03", "2026-Q1" or "2026"): how
    # far their results are apart.
    difference: (
        tuple[
            Annotated[str, Field(min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)],
            Annotated[str, Field(min_length=1, max_length=CALCULATION_NAME_MAX_CHARS)],
        ]
        | None
    ) = None


class CalculationGroupResponse(BaseModel):
    group: str
    # null: no row of the group has a number in the column.
    value: str | None
    rows_used: int
    # With `share_of`: the amount `value` is the percentage for.
    amount: str | None = None


class CalculationResponse(BaseModel):
    """POST /documents/{filename}/calculate."""

    filename: str
    # What was worked out, with the sheet and the columns as the file names them.
    query: CalculationQuery
    # As the sheet writes it ("$1,200.30", "25%"); null when no row had a number.
    value: str | None
    # Rows the filters let through, and those of them with no number in the column.
    rows_matched: int
    rows_skipped: int
    rows_used: int
    # Rows that are totals themselves, left out of the calculation.
    total_rows: int
    # The rows it was worked out from, by their number in the sheet: "4-9, 12".
    rows: str
    # With `group_by`: one result per value (or per month, quarter or year), the largest first.
    groups: list[CalculationGroupResponse] = []
    # "min" and "max": the first rows holding the value; with `top` or `bottom`, the rows taken.
    held_by: list[str] = []
    # With `top` or `bottom`: how many more rows (or groups) share the last one's value.
    tied: int = 0
    # What reading the file left out (hidden rows).
    notes: list[str] = []
    # The result in words, as an answer's source says it.
    text: str = ""


class CitedCalculation(BaseModel):
    """A figure an answer took from a calculation over the cited passage's whole sheet
    (SPREADSHEET_CALCULATIONS)."""

    query: CalculationQuery
    value: str | None
    rows_used: int
    rows_skipped: int
    # The calculation in words, as the model read it.
    text: str


class CitationResponse(BaseModel):
    """Citation metadata returned with an answer."""

    source_number: int
    filename: str
    page: int
    section: str
    chunk_id: str
    text: str
    # Empty in the `sources` frame (sent before the answer exists) and when no passage
    # matched the answer closely enough to point at.
    spans: list[CitationSpanResponse] = []
    # The last page when the passage crosses a page break (it starts on `page`).
    page_end: int | None = None
    # The cross-encoder's score for this passage, in [0, 1] (absent on answers cached
    # before it was recorded).
    rerank_score: float | None = None
    # On an answer across workspaces (`workspaces`): the workspace the passage is in
    # ("" the default); open it there.
    workspace: str | None = None
    # The figure was worked out over the passage's whole sheet, not read in it.
    calculation: CitedCalculation | None = None
    # Its row of a register (REGISTER_ANSWERS): the values, and how many rows fit.
    register_row: str | None = Field(default=None, max_length=REGISTER_ROW_MAX_CHARS)


class RegisterUseResponse(BaseModel):
    """What a register said on a question (REGISTER_ANSWERS), written by the server and
    not by the model; ``text`` says it in words."""

    register_id: str
    name: str
    # The question's conditions, as they were applied.
    filters: list[str]
    # Its documents within the question's scope, and how many fit.
    documents: int
    matched: int
    # The first of those, by name.
    fitting: list[str] = []
    # Of those, the ones the answer's prompt had no room for.
    left_out: int = 0
    # No value, or one that can't be compared; the first of them by name.
    uncompared: int = 0
    uncompared_documents: list[str] = []
    # Changed since they were read, and not read yet.
    changed: int = 0
    unread: int = 0
    text: str


class AnswerCheckResponse(BaseModel):
    """One sentence of an answer against the passages it cites (ANSWER_SELF_CHECK)."""

    sentence: str
    # "supported" / "numbers_differ" / "unsupported" / "no_claim", as /questions/verify,
    # and "other_language": written in another language than the passages it cites, so
    # only its figures were compared.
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
    # The source (its [n]) whose words support it, when one does.
    source_number: int | None = None
    quote: str | None = None
    missing_numbers: list[str] = []
