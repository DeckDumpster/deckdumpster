# Browser tests and their time limits

## Test tiers

```bash
uv run shot-scraper install                            # one-time: Chromium for Playwright

# 1. Unit tests: no container, no network (~2.5 min, includes generative fuzz)
uv run pytest tests/ --ignore=tests/ui --ignore=tests/integration

# 2. Targeted search tests: fast iteration (~20s)
uv run pytest tests/test_search_compiler.py tests/test_search_corpus.py -q

# 3. Integration tests: need a running container instance
uv run pytest tests/integration/ --instance <instance>

# MCP conformance: in tier 3's directory, needs no container, needs dumpster-kit's
# mcp-conformance on PATH (flake.nix pins it, deploy/runner-deps.sh installs it)
uv run pytest tests/integration/test_mcp_conformance.py

# 4. Scryfall comparison corpus: opt-in, cached in tests/.scryfall_cache.sqlite (~30s warm)
uv run pytest tests/test_search_scryfall.py --scryfall

# 5. UI scenario tests: Playwright + Claude Vision, needs ANTHROPIC_API_KEY (~15-20 min full suite)
uv run pytest tests/ui/ -v --instance <instance>
```

7 order-parser tests are always skipped: they need real vendor HTML files, which are not in the repo.

`deploy/setup.sh` and `deploy/deploy.sh` install only on ubuntu-mini-0 (`deploy/prod-host`) or a CI
runner that claims itself with `MTGC_CI_RUNNER`; anywhere else they refuse. A deploy-script change is
verified with the stub-driven `tests/test_deploy_*.py`. Never install an instance from a builder
worktree.

A builder runs the integration and ui tiers without an install. `tests/local_instance.py` runs the
app and MinIO as processes inside one throwaway test container, over the demo dataset, and gives the
tests that as `--instance local`:

```bash
bash deploy/test-file.sh tests/ui/test_scenarios.py -k <name>    # one file, this working tree
testenv --suites integration spira/<item> deckdumpster           # a whole tier, committed branch
testenv --suites ui spira/<item> deckdumpster
```

Neither is given an Anthropic key. What differs from CI: there is no built app image, Quadlet unit or
container network, and `deploy/handles.sh` and `tests/lake/tenant_zone.sh` run only in CI.

## UI scenario tests

Data-driven UX regression tests using Playwright + Claude Vision. Excluded from default `pytest` runs (expensive — each scenario fans out into multiple Claude calls). Run explicitly with a live container:

```bash
uv run pytest tests/ui/ -v --instance <instance>
```

A builder does not run `/qa-finish`: it installs an instance with `deploy/setup.sh`, which refuses
to run on a builder's machine. A builder runs the `tests/ui/` files that touch the change
(`deploy/test-file.sh`, above), and does this:

- Test the page in `tests/test_<page>_page.py`: the real HTML and JavaScript in Chromium, with the
  API answered by `page.route` or by the app itself over a fixture database
  (`tests/test_cube_page.py`, `tests/live_server.py`). These are in the unit tier, so
  `testenv --suites lint,unit spira/<item> deckdumpster` runs them. The browser's libraries are in
  the test image, not necessarily on the host.
- Look at the page: `testenv shots deckdumpster <path>...` captures it at phone and desktop widths
  over fixture data (`scripts/shots_serve.py`; a page with figures of its own adds
  `scripts/shots_<page>.py`). Open the captures next to the design.
- When a change moves a selector or a text that a scenario in `tests/ui/` names, update that
  scenario in the same change. Its `steps()` runs without an instance, through `ReplayHarness`
  (`tests/ui/replay.py`) against an in-process server.

Per-test DB isolation is via session-scoped `sqlite3.backup()` snapshot + per-test restore
(see `tests/ui/conftest.py`).

### Timeout budgets

**Every timeout in `tests/ui/` comes from `tests/ui/budget.py`, and there are two of
them.** `INTERACTION_BUDGET_MS` (500) is the app's answer to an interaction on a page
that is already loaded — the deliberate UX budget the collection-payload work exists to
defend. `ROUND_TRIP_BUDGET_MS` (5 000) is anything that crosses to the server and back: a
page load, a text assertion backed by a fetch, and **any action that might navigate**,
because `page.click` blocks until a navigation the click started commits. A 500 ms click
timeout is a navigation budget wearing an interaction budget's clothes, and a
*successful* click can then fail a test.

**Both are scaled by `host_contention()` — runnable tasks per CPU, floored at 1.0.** A
wall-clock budget on a shared box measures the box. On the 4-CPU deployment box at load
average 61-85, a `tests/ui -k sets_` run gave 14 failures of which **14 were Playwright
timeouts and 0 were assertion failures**. A
suite that reds without a single assertion firing is measuring the other tenants. On a
quiet box the factor is 1.0 and every timeout is byte-identical to what it was before, so
a payload regression still reds on the machine where you actually measure. Do **not**
raise a base budget to make a scenario pass — that is the thing being measured. If a
scenario is slow because of its own *setup*, move that setup under the page-load budget (a
deep-link `start_page`), as `sheets_card_zoom_overlay` and `sheets_deep_link_url_hash` do.

`TIMEOUT_CEILING_MS` (30 000) is Playwright's own default action timeout — the line past
which contention stops being the explanation. It caps what contention may *add*; it never
shrinks a timeout a caller asked for outright. The factor is sampled **once per scenario**
and held: timeouts that drift step to step make a failure unreproducible from its own log.

`tests/test_ui_budget.py` is the guard, and it is default-deny in **both** directions — an
AST walk over `replay.py`, `harness.py` and `test_nav_reachability.py` fails a
timeout-bearing Playwright call that writes a number at the call site *or* omits the
timeout entirely. A literal per call site is the obvious half: with a 500 written twenty
times, raising the budget means finding all twenty, and the ones nobody found are the ones
that flake. **A missing timeout is the half that hides**, because there is nothing at the
call site to read — the call silently inherits Playwright's own 30 s, which no budget
scales. 

## Two-tenant tests

`tests/two_tenant_stack.py` runs the instance's own image the way prod does: a container,
a published port, `MTGC_MULTITENANT=1`, Access JWTs verified against a JWKS sidecar that
shares the container's network namespace. Tenant `alice` is the demo dataset moved on by
`mtg tenant legacy-migrate`; `bobby` is empty; the legacy `collection.sqlite` stays on the
volume as `MTGC_DB`, so a handler that falls back to the server's own file serves it to
everyone. `tests/integration/test_two_tenants.py` asks every API family and page the same
question through the published port (alice sees hers, bobby none), and
`tests/ui/test_two_tenant_pages.py` loads every `PAGE_ROUTES` page in a browser as bobby.
Both run in the existing integration and ui tiers of `deploy/ci.sh`. Under a local instance
`LocalTwoTenantStack` runs the server, its JWKS server and MinIO as processes instead. A new API family needs
a row in `LIST_FAMILIES` or `BY_ID`; a new page is swept automatically.

## Pitfalls

- **The integration and UI conftests resolve `podman` through the instance's Quadlet unit** (`tests/container_store.py`). A bare `podman` sees only the DEFAULT store, and `MTGC_STORE_ROOT` puts every non-prod instance in another one — so under the documented `setup.sh <inst> --test` + `pytest --instance <inst>` a bare `podman` finds no container, the tests skip, and the run reports `124 skipped … exit 0`, which reads as a pass. CI is not exposed: `ci.yml` activates the shim and exports it through `GITHUB_PATH`. The unit's `GlobalArgs=` records where the container actually is, and an unstamped unit names the default store just as definitely — which is what keeps `--instance prod` right on a box whose `store.env` opts everything else in. Do not re-derive the runroot; ask `store-lib.sh`. A named `--instance` that resolves to no container now **fails**; with no flag it still skips, so a plain `pytest tests/` stays a unit run.
