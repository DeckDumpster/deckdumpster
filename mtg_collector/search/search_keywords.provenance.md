# Provenance of `search_keywords.json`

The collection search vocabulary, in dumpster-kit's keyword-file format
(`canonical`, `aliases`, `operators`, `help`; kit `v0.1.9`,
`crates/dumpster-kit-mcp/src/keywords.rs`). Entries are in usefulness order,
which the kit reads from file order.

## Sources

- `canonical` and `aliases`: the `KEYWORD_ALIASES` dict literal in
  `mtg_collector/search/keywords.py` at commit `167b8dc3`.
- `operators`: what each term does in `mtg_collector/search/compiler.py`. An
  operator the compiler ignores or turns into match-everything is not listed.
- `help`: the wording of `mtg_collector/static/search-help.html`. Terms that
  page does not describe are described from the compiler.

Bare words search the card name. That is not a keyword, so it has no entry.

## Readers

- `mtg_collector/search/keywords.py`: `load_keywords()` returns the entries,
  and `KEYWORD_ALIASES`, the parser's alias table, is built from them at import.
  `transformer.py` resolves every `keyword:` through that table.
- `tests/search_helpers/query_generator.py` reads `KEYWORD_ALIASES`.
