# DeckDumpster

A website, with MCP tools beside it, for one person's physical Magic: The Gathering collection: what they own, where each copy is, and what it is worth. Many people use it, each with their own data.

One Python server (`mtg_collector/`) over SQLite. Pages are plain HTML, CSS and JavaScript in `mtg_collector/static/`, with no build step. Card data and prices are loaded by nightly jobs; a request reads only the local database.

## Rules for every change

- **No fallbacks.** An error propagates and is seen. No silent default, no swallowed exception, no second source tried.
- **No outside calls while serving a request.** Scryfall, MTGJSON and TCGplayer are read only by the setup and nightly commands.
- **One rule in one place.** A page, an API route and an MCP tool that do the same thing call the same function. Look for the one that exists before writing another.
- **A person's agent can do what a page can.** A new ability on a page comes with its MCP tool.
- **Pages are built from the shared parts.** Nothing draws its own card, table, menu, dialog, badge or colour.
- **A copy is in one place:** a deck, a cube, a binder or a box. Move it with `move_cards()` or `move_copies()`.
- **A test for a bug fails until the bug is fixed.** Never assert the broken behaviour.

## Running things

Always `uv`; never `pip` or `python -m venv`.

```bash
uv sync
uv run ruff check mtg_collector/
uv run pytest tests/ --ignore=tests/ui --ignore=tests/integration   # unit tests, no container
uv run pytest tests/test_cube_page.py -q                            # one file
uv run mtg setup --demo --from-fixture tests/fixtures/test-data.sqlite
uv run mtg crack-pack-server                                        # http://localhost:8080
```

- A builder tests its committed branch with `testenv --suites lint,unit spira/<item> deckdumpster`, the same tiers CI runs.
- Before submitting, a builder runs the integration and browser tests that touch what it changed: one file with `bash deploy/test-file.sh tests/{integration,ui}/<file>`, a whole tier with `testenv --suites integration spira/<item> deckdumpster` (or `ui`). Both use throwaway containers with their own demo data.
- `deploy/setup.sh` and `deploy/deploy.sh` refuse to run on a builder's machine; do not work around that.
- CI runs `deploy/ci.sh` and nothing else. A new check goes there, and its tier in `.spira/testenv.toml`.

## Where things are

| Part | Place |
|---|---|
| Pages and the paths that serve them | `mtg_collector/cli/page_routes.py`; a page exists only as a row there, with a visible link from Home |
| API routes | `mtg_collector/routes/`, a module a family; `mtg_collector/asgi_app.py` puts them together |
| MCP tools | `mtg_collector/mcp_tools/`, one module a group; what they share is in `mcp_server.py` |
| Reads and writes of the database | the repositories in `mtg_collector/db/models.py` and the query modules beside it |
| Steps shared by routes and tools | `mtg_collector/services/` |
| Search language | `mtg_collector/search/` |
| Schema and migrations | `mtg_collector/db/schema.py` |
| Shared page parts | `static/components.js`, `card-parts.js`, `card-table.js`, `card-columns.js`, `card-entry.js`, `shared-add-copy.js`, `tokens.css`; see them at `/static/components.html` |

## The data in five lines

- `cards` (a card) → `printings` (one printing of it) → `collection` (one row for each physical copy).
- A copy's status is `owned`, `ordered`, `listed`, `sold`, `traded`, `gifted`, `lost` or `removed`. Which may follow which is one rule, in `CollectionRepository`.
- Each person has their own database file. The card catalogue and prices are one shared file, attached and read through views.
- `prices` joins on set code and collector number, never on `printing_id`.
- `colors`, `finishes`, `promo_types` and `keywords` are JSON text: use `json.loads()`.

## Read before you change it

| Changing | Read first |
|---|---|
| A page, its style or a shared part | `docs/agents/pages.md` |
| A query, an index, a sort, or anything that reads prices | `docs/agents/queries.md` |
| The schema, a migration, or where a table lives | `docs/agents/data.md` |
| An MCP tool | `docs/agents/mcp-tools.md` |
| Sign-in, tokens, people and their database files | `docs/agents/accounts.md` |
| Photo reading, orders, imports, sealed | `docs/agents/ingest.md` |
| Response headers, caching, asset addresses | `docs/agents/http.md` |
| Nightly jobs, set sizes, the price history | `docs/agents/nightly.md` |
| Anything in `deploy/` | `deploy/README.md` |
| Browser tests and their time limits | `docs/agents/browser-tests.md` |

When a change makes one of these files wrong, correct it in the same change. This file takes a new line only when the line is true of every change.
