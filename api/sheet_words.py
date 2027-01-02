"""What a sheet's columns are called and hold, compared with the words of a question."""

from __future__ import annotations

import re

from api.table_query import SheetColumns, looks_like_a_date, parse_amount, sums_up


def samples(sheet: SheetColumns | None, column: str | None) -> tuple[str, ...]:
    """What a column of ``sheet`` holds, without the labels of its total rows."""

    if sheet is None or column is None:
        return ()
    held = [cells for name, cells in sheet.columns if name.casefold() == column.casefold()]
    return tuple(cell for cell in held[0] if not sums_up(cell)) if len(held) == 1 else ()


def every_value(sheet: SheetColumns, column: str) -> frozenset[str]:
    """Every value of a column of words, or the few known where the sheet wasn't read for it."""

    held = [cells for name, cells in sheet.values.items() if name.casefold() == column.casefold()]
    if len(held) != 1:
        return frozenset(samples(sheet, column))
    return frozenset(cell for cell in held[0] if not sums_up(cell))


def holds_dates(sheet: SheetColumns | None, column: str | None) -> bool:
    held = samples(sheet, column)
    return bool(held) and all(looks_like_a_date(cell) for cell in held)


def holds_numbers(sheet: SheetColumns | None, column: str | None) -> bool:
    held = samples(sheet, column)
    return bool(held) and all(parse_amount(cell) is not None for cell in held)


def singulars(name: str) -> set[str]:
    """ "Country" as "countries" may stand for it, beside what ``singular`` makes of it."""

    return {singular(name), re.sub(r"ies$", "y", " ".join(name.casefold().split()))}


def singular(name: str) -> str:
    return re.sub(r"(?<=[^s])s$", "", " ".join(name.casefold().split()))
