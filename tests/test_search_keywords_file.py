"""The search vocabulary is one data file, and the parser reads it.

``mtg_collector/search/search_keywords.json`` holds the terms, and the parser's
alias table is built from it.
"""

import importlib.resources
import importlib.util
import json

from mtg_collector.search import keywords, transformer
from mtg_collector.search.ast_nodes import ComparisonNode
from mtg_collector.search.grammar import parse_query


def _file_with_an_added_alias(directory):
    """A copy of the vocabulary file in which ``type`` also answers to ``kind``."""
    entries = keywords.load_keywords()
    next(e for e in entries if e["canonical"] == "type")["aliases"].append("kind")
    edited = directory / "search_keywords.json"
    edited.write_text(json.dumps(entries), encoding="utf-8")
    return edited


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


def test_alias_table_is_what_it_was_before_the_file_plus_the_terms_added_since():
    assert len(ALIASES_AT_167B8DC3) == 63
    added = {"cube": "cube", "olen": "oracle_length", "box": "box", "frame": "frame", "layout": "layout",
             "include": "include", "friend": "friend"}
    assert keywords.KEYWORD_ALIASES == {**ALIASES_AT_167B8DC3, **added}


def test_the_most_useful_terms_come_first():
    # Consumers of the file read its order as usefulness order.
    assert [e["canonical"] for e in keywords.load_keywords()[:8]] == [
        "type", "oracle", "color", "color_identity",
        "mana_value", "rarity", "set", "format",
    ]


def test_an_alias_added_only_to_the_file_is_accepted_by_the_parser(tmp_path, monkeypatch):
    edited = _file_with_an_added_alias(tmp_path)

    table = keywords.alias_table(keywords.load_keywords(edited))
    monkeypatch.setattr(transformer, "KEYWORD_ALIASES", table)

    assert parse_query("KIND:elf") == ComparisonNode(keyword="type", operator=":", value="elf")


def test_the_parsers_table_is_loaded_from_the_packaged_file_at_import(tmp_path, monkeypatch):
    _file_with_an_added_alias(tmp_path)
    monkeypatch.setattr(importlib.resources, "files", lambda package: tmp_path)
    # A second, throwaway import: reloading would swap the table under other tests.
    spec = importlib.util.spec_from_file_location(
        "mtg_collector.search._keywords_reimport", keywords.__file__
    )
    reimported = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reimported)

    assert reimported.KEYWORD_ALIASES["kind"] == "type"
    assert transformer.KEYWORD_ALIASES is keywords.KEYWORD_ALIASES
