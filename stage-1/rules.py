"""The arithmetic of spec §3 (versions, ranges) and §9 (fix-by)."""
from __future__ import annotations


def vkey(text: str) -> tuple[int, int, int]:
    """A valid version as comparable numbers."""
    a, b, c = text.split(".")
    return int(a), int(b), int(c)


def inside(v: tuple, ranges: list[dict]) -> bool:
    """Whether version `v` (as numbers) lies inside any of `ranges` (spec §3)."""
    for r in ranges:
        if (r["introduced"] is None or v >= vkey(r["introduced"])) and \
                (r["fixed"] is None or v < vkey(r["fixed"])):
            return True
    return False


BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))


def fix_by(opened_day: int, severity: int) -> int:
    return opened_day + next(days for floor, days in BANDS if severity >= floor)
