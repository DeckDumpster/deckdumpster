"""Keyword alias registry, color maps, rarity ordering for the search engine."""

import json
from importlib.resources import files

from mtg_collector.access import sharing_enabled


def load_keywords(path=None) -> list[dict]:
    """The search vocabulary's entries, in the file's (usefulness) order.

    Reads the ``search_keywords.json`` shipped in this package unless ``path``
    names another file.
    """
    source = path or files(__package__) / "search_keywords.json"
    return json.loads(source.read_text(encoding="utf-8"))


def offered_keywords() -> list[dict]:
    """The entries the site offers in its help: those about friends only while it
    shares. The parser knows them either way, to say that sharing is off."""
    return [{k: v for k, v in e.items() if k != "sharing"}
            for e in load_keywords() if sharing_enabled() or not e.get("sharing")]


def alias_table(entries: list[dict]) -> dict[str, str]:
    """Map every alias, lowercased, to its entry's canonical name."""
    return {alias.lower(): e["canonical"] for e in entries for alias in e["aliases"]}


# Maps all Scryfall keyword prefixes to canonical internal names
KEYWORD_ALIASES = alias_table(load_keywords())

# Color values: single chars, full names, guild/shard/wedge names -> color letter strings
COLOR_MAP = {
    # Single chars
    "w": "W",
    "u": "U",
    "b": "B",
    "r": "R",
    "g": "G",
    "c": "C",
    "m": "M",
    # Full names
    "white": "W",
    "blue": "U",
    "black": "B",
    "red": "R",
    "green": "G",
    "colorless": "C",
    "multicolor": "M",
    # Guilds (2-color)
    "azorius": "WU",
    "dimir": "UB",
    "rakdos": "BR",
    "gruul": "RG",
    "selesnya": "WG",
    "orzhov": "WB",
    "izzet": "UR",
    "golgari": "BG",
    "boros": "WR",
    "simic": "UG",
    # Shards (3-color)
    "bant": "WUG",
    "esper": "WUB",
    "grixis": "UBR",
    "jund": "BRG",
    "naya": "WRG",
    # Wedges (3-color)
    "abzan": "WBG",
    "jeskai": "WUR",
    "sultai": "UBG",
    "mardu": "WBR",
    "temur": "URG",
    # Colleges
    "silverquill": "WB",
    "prismari": "UR",
    "witherbloom": "BG",
    "lorehold": "WR",
    "quandrix": "UG",
    # 4-color
    "chaos": "UBRG",
    "aggression": "WBRG",
    "altruism": "WURG",
    "growth": "WUBG",
    "artifice": "WUBR",
}

# Rarity ordering for comparison operators
RARITY_ORDER = {
    "common": 0,
    "c": 0,
    "uncommon": 1,
    "u": 1,
    "rare": 2,
    "r": 2,
    "mythic": 3,
    "m": 3,
    "special": 4,
    "s": 4,
    "bonus": 5,
}

# Rarity aliases for = matching
RARITY_ALIASES = {
    "c": "common",
    "u": "uncommon",
    "r": "rare",
    "m": "mythic",
    "s": "special",
    "common": "common",
    "uncommon": "uncommon",
    "rare": "rare",
    "mythic": "mythic",
    "special": "special",
    "bonus": "bonus",
}

# Valid status values for status: keyword
STATUS_VALUES = {
    "owned", "ordered", "listed", "sold", "removed", "traded", "gifted", "lost",
}
#: The same eight, in a fixed order, for a tool schema's enum.
STATUS_ORDER = tuple(sorted(STATUS_VALUES))
