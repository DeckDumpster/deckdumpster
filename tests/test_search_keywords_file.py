"""The search vocabulary is one data file, and the parser reads it.

``mtg_collector/search/search_keywords.json`` is in dumpster-kit's keyword-file
format; the search help an agent is given is generated from the same entries the
parser's alias table is built from.
"""

import json

from mtg_collector.search import keywords, transformer
from mtg_collector.search.ast_nodes import ComparisonNode
from mtg_collector.search.grammar import parse_query

# The alias table as it stood on 167b8dc3, when it was a dict literal.
ALIASES_AT_167B8DC3 = {
    "c": "color",
    "color": "color",
    "colours": "color",
    "id": "color_identity",
    "identity": "color_identity",
    "ci": "color_identity",
    "t": "type",
    "type": "type",
    "o": "oracle",
    "oracle": "oracle",
    "fo": "fulloracle",
    "fulloracle": "fulloracle",
    "m": "mana",
    "mana": "mana",
    "mv": "mana_value",
    "manavalue": "mana_value",
    "cmc": "mana_value",
    "pow": "power",
    "power": "power",
    "tou": "toughness",
    "tough": "toughness",
    "toughness": "toughness",
    "pt": "powtou",
    "powtou": "powtou",
    "loy": "loyalty",
    "loyalty": "loyalty",
    "r": "rarity",
    "rarity": "rarity",
    "s": "set",
    "set": "set",
    "e": "set",
    "edition": "set",
    "b": "block",
    "block": "block",
    "st": "set_type",
    "cn": "collector_number",
    "number": "collector_number",
    "a": "artist",
    "artist": "artist",
    "ft": "flavor",
    "flavor": "flavor",
    "wm": "watermark",
    "watermark": "watermark",
    "kw": "keyword",
    "keyword": "keyword",
    "f": "format",
    "format": "format",
    "banned": "banned",
    "restricted": "restricted",
    "is": "is_flag",
    "not": "not_flag",
    "has": "has_flag",
    "produces": "produces",
    "year": "year",
    "date": "date",
    "order": "order",
    "direction": "direction",
    "unique": "unique",
    "status": "status",
    "added": "added",
    "price": "price",
    "deck": "deck",
    "binder": "binder",
}

# Every operator the grammar can produce.
GRAMMAR_OPERATORS = {":", "=", "!=", "<", ">", "<=", ">="}


def test_every_entry_is_complete_and_no_alias_is_claimed_twice():
    entries = keywords.load_keywords()

    for entry in entries:
        for field in ("canonical", "aliases", "operators", "help"):
            assert entry[field], f"{entry.get('canonical')}: empty {field}"
        assert set(entry["operators"]) <= GRAMMAR_OPERATORS, entry["canonical"]

    canonicals = [e["canonical"] for e in entries]
    assert len(canonicals) == len(set(canonicals))
    aliases = [a.lower() for e in entries for a in e["aliases"]]
    assert len(aliases) == len(set(aliases))


def test_alias_table_is_what_it_was_before_the_file():
    assert len(ALIASES_AT_167B8DC3) == 63
    assert keywords.KEYWORD_ALIASES == ALIASES_AT_167B8DC3


def test_the_most_useful_terms_come_first():
    # The kit reads file order as usefulness order.
    assert [e["canonical"] for e in keywords.load_keywords()[:8]] == [
        "type", "oracle", "color", "color_identity",
        "mana_value", "rarity", "set", "format",
    ]


def test_an_alias_added_only_to_the_file_is_accepted_by_the_parser(tmp_path, monkeypatch):
    entries = keywords.load_keywords()
    next(e for e in entries if e["canonical"] == "type")["aliases"].append("kind")
    edited = tmp_path / "search_keywords.json"
    edited.write_text(json.dumps(entries), encoding="utf-8")

    table = keywords.alias_table(keywords.load_keywords(edited))
    monkeypatch.setattr(transformer, "KEYWORD_ALIASES", table)

    assert parse_query("KIND:elf") == ComparisonNode(keyword="type", operator=":", value="elf")
