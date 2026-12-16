"""The ``q`` search over decks, cubes, binders and boxes.

The query language is the index pages' search box's (design/system's lists.html).  It
is matched here in Python, over the rows each repository's ``list_all`` already
returns, so it never reaches SQL.

Terms are separated by spaces and every one must match; a double-quoted run, alone
or after ``key:``, is one term; a leading ``-`` negates.  ``is:<flag>`` and
``key:value`` (or ``key=value``) use the kind's flags and field terms; anything
else, an unknown flag or key included, is looked for in the kind's text fields.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

Row = Dict[str, Any]

_TERM = re.compile(r'-?(?:[a-z-]+[:=])?"[^"]*"|\S+')
_FIELD_TERM = re.compile(r"([a-z]+)[:=](.+)")

# The DeckRepository's states, as ``state`` names them.
_DECK_STATES = ("idea", "ready", "constructed")


@dataclass(frozen=True)
class SearchKind:
    text: tuple
    terms: Dict[str, Callable[[Row, str], bool]] = field(default_factory=dict)
    flags: Dict[str, Callable[[Row], bool]] = field(default_factory=dict)


def _fold(value: Optional[str]) -> str:
    return (value or "").casefold()


def _main_colours(deck_colors: Optional[str]) -> set:
    """The colours with at least a sixth of the pips in ``R:6,U:1``; the rest splash."""
    pips = [(c, int(n)) for c, n in (p.split(":") for p in (deck_colors or "").split(",") if p)]
    total = sum(n for _, n in pips)
    return {c.casefold() for c, n in pips if n * 6 >= total}


def _has_colours(deck: Row, value: str) -> bool:
    main = _main_colours(deck["deck_colors"])
    return not main if value == "c" else set(value) <= main


def _has_format(deck: Row, value: str) -> bool:
    if value == "none":
        return not deck["format"]
    return _fold(deck["format"]).startswith(value)


DECKS = SearchKind(
    text=("name", "description", "origin_theme"),
    terms={
        "f": _has_format,
        "format": _has_format,
        "state": lambda d, v: d["state"].startswith(v),
        "c": _has_colours,
        "group": lambda d, v: v in _fold(d["deck_group"]),
        "cube": lambda d, v: v in _fold(d["cube_name"]),
        "s": lambda d, v: _fold(d["origin_set_code"]) == v,
    },
    flags={
        "precon": lambda d: bool(d["is_precon"]),
        "custom": lambda d: not d["is_precon"],
        "grouped": lambda d: bool(d["deck_group"] or d["cube_id"]),
        "empty": lambda d: not d["card_count"],
        **{state: lambda d, state=state: d["state"] == state for state in _DECK_STATES},
    },
)

CUBES = SearchKind(
    text=("name", "description"),
    terms={"s": lambda c, v: bool(c["source_rule"]) and _fold(c["source_rule"]["set_code"]) == v},
    flags={
        "rule": lambda c: bool(c["source_rule"]),
        "packs": lambda c: bool(c["packs"]),
        "short": lambda c: c["to_buy"] > 0 or c["on_order"] > 0,
    },
)

BINDERS = SearchKind(
    text=("name", "description", "storage_location"),
    terms={
        "type": lambda b, v: v in _fold(b["binder_type"]),
        "color": lambda b, v: v in _fold(b["color"]),
    },
)

BOXES = SearchKind(text=("name", "description"))


def _matches(kind: SearchKind, row: Row, term: str) -> bool:
    if term.startswith("is:") and term[3:] in kind.flags:
        return kind.flags[term[3:]](row)
    keyed = _FIELD_TERM.fullmatch(term)
    if keyed and keyed[1] in kind.terms:
        return kind.terms[keyed[1]](row, keyed[2])
    return any(term in _fold(row[name]) for name in kind.text)


def search(kind: SearchKind, rows: List[Row], q: Optional[str]) -> List[Row]:
    """The ``rows`` matching every term of ``q``, in their order; all of them for no
    or a blank ``q``."""
    terms = []
    for raw in _TERM.findall(_fold(q)):
        term = raw.replace('"', "")
        negated = term.startswith("-")
        terms.append((term[1:] if negated else term, negated))
    return [row for row in rows
            if all(_matches(kind, row, term) != negated for term, negated in terms)]
