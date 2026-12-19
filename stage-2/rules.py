"""The arithmetic of the spec: versions of each ecosystem and their order (stage 2,
"Versions"), ranges (§3) and fix-by days (§9).

`parse(ecosystem, text)` gives a comparable key; two texts are the same version exactly when
their keys are equal (and so hash alike).
"""
from __future__ import annotations

import functools
import re

ECOSYSTEMS = ("plain", "wren", "heron", "crane")
LONGEST = 64
_N = r"(?:0|[1-9][0-9]{0,8})"                       # a number
_IDENT = r"[0-9A-Za-z-]+"
PLAIN = re.compile(rf"({_N})\.({_N})\.({_N})")
WREN = re.compile(rf"({_N})\.({_N})\.({_N})(?:-({_IDENT}(?:\.{_IDENT})*))?"
                  rf"(?:\+{_IDENT}(?:\.{_IDENT})*)?")
HERON = re.compile(rf"(?:({_N})!)?({_N}(?:\.{_N}){{0,4}})(?:(a|b|rc)({_N})|\.(post|dev)({_N}))?")
CRANE = re.compile(rf"(?:({_N}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
HERON_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}


def _plain(text: str) -> tuple:
    found = PLAIN.fullmatch(text)
    if not found:
        raise ValueError(text)
    return tuple(int(n) for n in found.groups())


def _wren(text: str) -> tuple:
    found = WREN.fullmatch(text)
    if not found:
        raise ValueError(text)
    core = tuple(int(n) for n in found.groups()[:3])
    if found[4] is None:
        return core, 1, ()
    ids = []
    for ident in found[4].split("."):
        if ident.isdigit():
            if not re.fullmatch(_N, ident):
                raise ValueError(text)
            ids.append((1, int(ident), ""))
        else:
            ids.append((0, 0, ident))
    return core, 0, tuple(ids)


def _heron(text: str) -> tuple:
    found = HERON.fullmatch(text)
    if not found:
        raise ValueError(text)
    epoch, release, pre, pre_n, other, other_n = found.groups()
    numbers = [int(n) for n in release.split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    kind, n = (pre, pre_n) if pre else (other, other_n)
    return int(epoch or 0), tuple(numbers), HERON_RANK[kind], int(n or 0)


def _char(c: str) -> int:
    """crane: `~` < end of a run < letters (as strings) < `.` < `+`."""
    if c == "~":
        return 0
    if c == ".":
        return 1000
    if c == "+":
        return 1001
    return 2 + ord(c)


_END = 1
_PAD = ((_END,), 0)            # an empty non-digit run and an empty digit run


@functools.total_ordering
class CranePart:
    """One upstream part or revision of a crane version, compared as the spec says."""
    __slots__ = ("runs",)

    def __init__(self, text: str):
        runs = [(tuple(_char(c) for c in letters) + (_END,), int(digits or 0))
                for letters, digits in re.findall(r"([^0-9]*)([0-9]*)", text)
                if letters or digits]
        while runs and runs[-1] == _PAD:
            runs.pop()
        self.runs = tuple(runs)

    def __eq__(self, other):
        return isinstance(other, CranePart) and self.runs == other.runs

    def __hash__(self):
        return hash(self.runs)

    def __lt__(self, other):
        a, b = self.runs, other.runs
        for i in range(max(len(a), len(b))):
            x = a[i] if i < len(a) else _PAD
            y = b[i] if i < len(b) else _PAD
            if x != y:
                return x < y
        return False


def _crane(text: str) -> tuple:
    found = CRANE.fullmatch(text)
    if not found or re.search(r"[0-9]{10}", text):
        raise ValueError(text)
    epoch, upstream, revision = found.groups()
    return int(epoch or 0), CranePart(upstream), CranePart(revision or "0")


_PARSERS = {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}


@functools.lru_cache(maxsize=200_000)
def parse(ecosystem: str, text: str) -> tuple:
    """The order key of `text` as a version of `ecosystem`; ValueError when it is not one."""
    if not isinstance(text, str) or len(text) > LONGEST or not text.isascii():
        raise ValueError(text)
    return _PARSERS[ecosystem](text)


def inside(v, ranges: list[tuple]) -> bool:
    """Whether version key `v` lies inside any of `ranges`, each (introduced key or None,
    fixed key or None) (spec §3)."""
    for low, high in ranges:
        if (low is None or not v < low) and (high is None or v < high):
            return True
    return False


BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))


def fix_by(opened_day: int, severity: int) -> int:
    return opened_day + next(days for floor, days in BANDS if severity >= floor)
