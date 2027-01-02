"""The words and signs that multiply a number ("2.5 million", "€3 Mrd."), each with the
power of ten it stands for: one table for the figure checks and the calculations, and the
arithmetic on numbers written out."""

from __future__ import annotations

import re

THOUSANDS = dict.fromkeys(("k", "thousand", "tsd"), 3)
MILLIONS = dict.fromkeys(("mn", "mln", "mio", "million", "millions"), 6)
BILLIONS = dict.fromkeys(("bn", "mrd", "billion", "billions"), 9)
# A bare "m" or "b" is not here: "5 m" is five metres unless money stands beside it.
SCALES = {**THOUSANDS, **MILLIONS, **BILLIONS}
SCALE_NAMES = {3: "thousand", 6: "million", 9: "billion"}


def plain_decimal(whole: str, decimals: str) -> str:
    """ "3.50" and "3.5" as one, and "3.0" as "3"."""

    return f"{whole.lstrip('0') or '0'}.{decimals}".rstrip("0").rstrip(".")


def shifted(number: str, power: int) -> str:
    """``number`` with its decimal point moved: no arithmetic, which rounds a long one."""

    whole, _, decimals = number.partition(".")
    if power < 0:
        padded = whole.rjust(1 - power, "0")
        return plain_decimal(padded[:power], padded[power:] + decimals)
    decimals = decimals.ljust(power, "0")
    return plain_decimal(whole + decimals[:power], decimals[power:])


def digits_of(written: str) -> str:
    """ "1,200.50" and "1,5" as digits with a point."""

    if re.fullmatch(r"\d+,\d{1,2}", written):
        written = written.replace(",", ".")
    whole, _, decimals = written.replace(",", "").partition(".")
    return plain_decimal(whole, decimals)
