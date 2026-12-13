# Provenance of `search_keywords.json`

The collection search vocabulary: a JSON array with one entry per term, each
holding `canonical`, `aliases`, `operators` and `help`. File order is
usefulness order.

## Sources

- `canonical` and `aliases`: the `KEYWORD_ALIASES` dict literal in
  `mtg_collector/search/keywords.py` at commit `167b8dc3`.
- `operators`: what each term does in `mtg_collector/search/compiler.py`. An
  operator the compiler ignores or turns into match-everything is not listed.
- `olen` (`oracle_length`) is not from that literal: sp-7af91j added it, for the
  commander skill's utility-land search.
- `help`: the wording of `mtg_collector/static/search-help.html`. Terms that
  page does not describe are described from the compiler.

Bare words search the card name. That is not a keyword, so it has no entry.

## Readers

- `mtg_collector/search/keywords.py`: `load_keywords()` returns the entries,
  and `KEYWORD_ALIASES`, the parser's alias table, is built from them at import.
  `transformer.py` resolves every `keyword:` through that table.
- `tests/search_helpers/query_generator.py` reads `KEYWORD_ALIASES`.
