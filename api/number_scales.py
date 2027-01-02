"""The words and signs that multiply a number ("2.5 million", "€3 Mrd."), each with the
power of ten it stands for: one table for the figure checks and the calculations."""

from __future__ import annotations

THOUSANDS = dict.fromkeys(("k", "thousand", "tsd"), 3)
MILLIONS = dict.fromkeys(("mn", "mln", "mio", "million", "millions"), 6)
BILLIONS = dict.fromkeys(("bn", "mrd", "billion", "billions"), 9)
# A bare "m" or "b" is not here: "5 m" is five metres unless money stands beside it.
SCALES = {**THOUSANDS, **MILLIONS, **BILLIONS}
SCALE_NAMES = {3: "thousand", 6: "million", 9: "billion"}
