# Sign-in, tokens, people and their database files

## Tenants (registry and `mtg tenant`)

`$MTGC_HOME/registry.sqlite` (`db/registry.py`) is the control plane: `user` (opaque ULID
`database_id`, `retired_at`, `purged_at`), `user_identity` (invited email, and the account that
claimed it -> database_id), `tenant_key` (encrypted), `account_name`. Rules are schema CHECKs and partial unique
indexes (one active account per email and per OIDC account; purge only after detach), not just
function checks. `mtg_collector/tenancy/paths.py` is the **only** constructor of tenant paths and
takes a database_id, never an email; it refuses lowercase or malformed ULIDs.
`mtg tenant create <email>` makes an account and invites the address; `adopt`, `legacy-migrate` and
`import-archive` do the same for a database they bring in. Every other command names an account by
its database_id or an invited email (`registry.accounts_named`); a detached or purged account keeps
answering to the emails it was detached with, and `purge` and `mtg-erase` refuse an email that fits
more than one unpurged account. `mtg tenant
create|list|detach|reattach|purge|adopt|migrate|set-key|identity` is the lifecycle;
`migrate` needs an email or id, or `--all`, and reports every tenant. Keys are read from stdin and
encrypted under `MTGC_MASTER_KEY` / `MTGC_MASTER_KEY_FILE` (`tenancy/keycrypt.py`, stdlib
only), bound to the database_id. Serving is opt-in: `MTGC_MULTITENANT=1` (which needs
`MTGC_HTTP_PORT`, the loopback origin behind Cloudflare Access) resolves each request's verified
identity to a tenant through the registry (401 bad/absent JWT, 403 unbound, no tenant is
created on lookup). Unset, the one configured tenant serves everything, as before.

**The account decides, not its email.** `mtg tenant identity add <email or id> <email>` is an
invitation. The first Pocket ID account to arrive with that email claims it
(`registry.resolve_account`), and from then on its `(issuer, sub)` opens the tenant, so people
may change their email in Pocket ID freely. An email never opens a claimed invitation, and an
account that has a tenant never claims another, so taking over an address opens nothing. An
Access JWT names only an email, so it opens only an unclaimed one. Someone whose Pocket ID
account was deleted and made again is a new account: `identity remove` the address, then
`identity add` it. `identity list` shows the invited email and the one the account uses now.

## Names and the first-login page

A person's name is in the registry's `account_name` table, unique ignoring capitals
(`registry.set_name` holds the rule; `services/account_name.py` is what `/api/name` and the
`get_name` / `set_name` tools call). `open_registry` creates the table on every open, without a
new `user_version`, so the build before it still opens the registry. Detach keeps a name, purge
frees it. In multi-tenant mode every page leads to `/welcome` until the account's own
`first_login_shown` setting is `1` (`routes/pages.py`); the page writes it once it is visible.
Clear the setting to show the page once more. Single-tenant mode has neither page nor names.

## Friends and sharing

`MTGC_SHARING=1` (`access.sharing_enabled`, multi-tenant only) is the one switch for the
whole site; unset, the friends pages, routes and tools refuse and no link to them shows.
`services/friends.py` holds every rule, for `/api/friends`, `/api/invite` and the friends
tools. `may_see(viewer, owner)` is the one answer to whether a person may see another's
cards; anything that shows them asks it on each request. The rows are in
`$MTGC_HOME/sharing.sqlite` (`db/sharing.py`): in no backup or replica, deleted by
`deploy/restore.sh`, and cleared for an account by `detach`, `reattach` and `purge`.

`/invite/<token>` and `/draft` are the pages open to someone not signed in or with no account
(`PUBLIC_ROUTES`, GET only). `routes/pages.py` writes their stylesheets and scripts into the
document, `/static` being closed to them. Neither holds anything of anybody's for a stranger. A sign-in
refused for its group, coming from an invite, is answered with the same page.

### Friends' files

Each person's `$MTGC_HOME/friends/<database_id>.sqlite` holds the cards they are allowed
to see. The `dumpster-kit-materializer` program (a second container) is its only writer;
`mtg_collector/friends_cards.toml` declares all that travels, and `db/friends_cards.py` reads it.
`db/friends_copy.py` is the site's side. Who is copied follows from the permissions:
while `MTGC_SHARING` is on, an active account that allows an active one is on, and is
copied into the file of each it allows and nowhere else, not into its own. `sync` gives an
account that is on the change log and triggers, takes them from every other, and lists
those on in `sharing.sqlite` (`copied`) for the program. The materializer's container runs
`sync` when it starts and whenever who is on changes, so allowing someone needs no setting
and no restart; the five-minute check runs it too. Between, its parent process sleeps until
`sharing.sqlite` or `registry.sqlite` (or either's `-wal`) is written (`db/file_writes.py`,
inotify), with no timed look. With `MTGC_SHARING` off nothing is on: the next start removes the copies and
logs and keeps the permissions. `detach` and `purge` raise until the account's cards are
gone from every friend's file.

"See what friends see" reads no copy: `show_own` (`db/friends_cards.py`) makes temporary
views of the person's own file in the copy's shape, from the same declaration, and the
page's queries read those.

A migration needs nothing extra: `init_db` puts the triggers back last. **Never
`REPLACE INTO` (or `OR REPLACE`) a logged table** — the removed row is not logged.

## Bring-your-own-key OCR

In multi mode a tenant's photo ingest runs on **that tenant's** Anthropic key, from the
registry (`mtg tenant set-key`, `tenancy/apikey.py`), and never on `ANTHROPIC_API_KEY` —
a tenant with no key gets a 503 naming the fix and its pending images are not queued;
everything else works. Single-tenant mode still reads the environment key. The agent's
`query_local_db` reads that tenant's own file (`tenancy/connection.py:database_of`), never
`MTGC_DB`, and recognition with no tenant id is refused in multi mode. The OCR pool is
`tenancy/fairpool.py`: 4 workers, at most one in-flight job per tenant, round-robin across
tenants, a job's exception stays that job's. There is no usage table or cap by design.

## Bearer tokens on /api and /mcp

With `MTGC_MCP_RESOURCE` set (unset or blank: off), the site is an OAuth resource server and
Pocket ID is the authorization server. `mtg_collector/mcp_auth.py` serves the RFC 9728 metadata
and validates access tokens, following `dumpster-kit-mcp-auth`; `OidcMiddleware` decides where
a bearer counts. `/mcp` is judged by the token alone (never the cookie, never a redirect,
always `no-store`), `/api/*` is when it presents a bearer, and pages stay cookie-only. The
resource URL is the one accepted audience. The middleware alone writes
`scope["mtgc.bearer_user"]`, and `MultiTenantResolver` binds it through the registry
like a session. Pocket ID access tokens carry only `sub`, and userinfo refuses a
resource-audienced token (never call it), so a website sign-in records `(issuer, sub) -> email`
in the registry's `subject_binding` and a bearer is named from that; its `sub` opens the tenant. An unlearned subject is a
403 `unknown_subject` telling the person to sign in once at `/auth/login`; renewing a session
teaches nothing. Where nothing states groups the registry decides; single-tenant mode refuses.
`tests/test_mcp_auth.py` is the gate.

## Changes come from the site's own pages

A request that can change something (not GET, HEAD or OPTIONS) and is let in by the session
cookie or a Cloudflare Access token is a 403 unless `Origin` is the scheme and host of
`MTGC_OIDC_REDIRECT_URL`, or, with no `Origin`, `Sec-Fetch-Site` is `same-origin`.
`OidcMiddleware` does this in front of every route, so a route adds nothing, and a route
that changes something is never a GET. The automation token, bearer tokens and `/auth/*`
are not checked. A test that signs in sends `Origin`.

## What the virtual table's page may read

`GET /api/play/decks` and `GET /api/play/decks/{id}` answer the person's own decks to a
page at `MTGC_TABLE_URL`. Each deck in both carries `format`, what the deck page's format
menu stored (or the text a tool gave), null for none; and `half`: true for a half-deck, one
shuffled together with another before it is played, which is a deck of format `jumpstart`
or a precon whose `origin_theme` starts with `Beginner Box`, however many cards it has
(`is_half`, `services/deck_text.py`).

`GET /api/play/cubes` and `GET /api/play/cubes/{id}` answer the person's own cubes, in the
shape "The cube, from deckdumpster" in DeckDumpster/remote-magic `docs/drafting.md` sets
(`services/table_cubes.py`): owned copies only, by printing and finish, in the cube's packs
or in none, each with the number a draft may deal. No price, order, purchase, other holder
or other cube; an id that is not one of the person's cubes is a 404.

`table_access.py` is the only place a response names another origin as allowed to read it,
and only on those four paths; nothing is added for any other. Signed out they answer 401,
never the redirect to sign-in. `tests/test_table_decks.py` and `tests/test_table_cubes.py`
are the gate.

## What the virtual table's server may write

`PUT /api/play/drafts/{table_id}` (`TABLE_WRITE_PATH` in `table_access.py`, handler in
`routes/drafts.py`, rules in `services/drafts.py`) lets the virtual table's server write a
draft and its packs here, and nothing else. `TABLE_PATH` is untouched: no browser origin
gets CORS headers on `/api/play/drafts/*`, and a browser's cookie, Access token, MCP
bearer, machine token or `MTGC_AUTOMATION_TOKEN` never opens it.

**Key and delivery.** The caller sends `Authorization: Bearer <MTGC_TABLE_KEY>`. Without
`MTGC_TABLE_KEY` set (or blank), `TABLE_WRITE_PATH` answers `404 {"error": "Not found"}`.
With it set, `table_write_refusal` compares the bearer in constant time and answers
`401 {"error": "unauthorized"}` to anything else (same answer whether or not the draft
exists). The key opens only `TABLE_WRITE_PATH` and never appears in a log or an answer.
`deploy/oidc-env.sh` reads the optional Secrets Manager secret
`<MTGC_SECRET_PREFIX:-mtgc>/<instance>/table` (`{"MTGC_TABLE_KEY": "..."}`) into
`oidc.env` without printing it; `deploy/oidc_env_keys.py` marks `MTGC_TABLE_KEY` optional
so instances without it still deploy.

**Request body.** JSON object, at most `262144` bytes (larger is `413`), with exact keys
(any missing or extra key is `400`):

```json
{
  "v": 1,
  "rev": 1,
  "owner": "<OIDC sub of the cube's owner>",
  "cube": 1,
  "kind": "booster",
  "made": "2027-01-01",
  "state": "under_way",
  "players": [
    {"seat": 0, "name": "You", "bot": false},
    {"seat": 1, "name": "Bo", "bot": false}
  ],
  "packs": [
    {
      "number": 1,
      "round": 1,
      "seat": 0,
      "state": "sealed",
      "cards": [
        {"printing": "<printing_id>", "finish": "nonfoil", "taken_by": null, "pick": null}
      ]
    }
  ],
  "half_decks": []
}
```

- `table_id` (path): 1–100 non-whitespace chars, no `/`.
- `v`: integer `1`. `rev`: integer `>= 1` that grows with each change to the draft; a send
  with `rev <= current` succeeds with `200 {"draft_id": id, "rev": current, "changed": false}`
  and changes nothing.
- `owner`: the cube owner's OIDC `sub` (1–200 chars), resolved through `registry.sqlite`
  (`registry.resolve_subject_tenant`). Unknown, detached or purged accounts get `403`.
- `cube`: positive integer cube id. Checked as belonging to `owner` (else `404`), and the
  `deal` limit (`services/table_cubes.py:deals_of`) checked across all packs, **only when
  the draft first arrives**. Later sends of a draft already kept are not refused if the
  cube was changed or deleted since.
- `kind`: lowercase word `[a-z][a-z0-9]{0,19}` (`packs`, `solomon`, `booster`, `pick2`,
  `quick`). `made`: `YYYY-MM-DD`.
- `state`: `"under_way"`, `"over"`, or `"abandoned"`. Once `"over"`, a newer `rev` cannot
  go back to `"under_way"` or `"abandoned"` (`409`); once `"abandoned"`, a newer `rev`
  cannot change state (`409`).
- `players`: 1–16 objects with exact keys `seat` (`0..15`, unique), `name` (1–60 chars),
  `bot` (`true`/`false`).
- Card drafts (`kind != "packs"`): `half_decks` must be `[]`. `packs` has 0–100 objects
  (at least 1 while `state == "under_way"`), exact keys `number` (`1..100`, unique),
  `round` (`1..50`), `seat` (`null` or a player's seat), `state` (`"sealed"` or `"unused"`
  when `under_way`; `"drafted"` or `"unused"` when `over`; `"unused"` when `abandoned`),
  `cards` (1–100 objects). Each card has exact keys `printing` (known printing id),
  `finish` (valid finish of that printing), `taken_by` (`null` or a player's seat), `pick`
  (`null` or `1..100`); `taken_by` and `pick` are set together and both `null` on `"unused"`
  packs.
- Pack drafts (`kind == "packs"`): `packs` must be `[]` (no pack container is made).
  `half_decks` has 1–100 objects with exact keys `deck_id` (unique; must be one of the
  cube's packs on first arrival) and `taken_by` (`null` or a player's seat).
- A draft previously saved from `/draft#…` under the same `table_id` is updated in place
  with its existing decks, group and pull-list ticks preserved.

**Answers:** `200 {"draft_id": int, "rev": int, "changed": bool}`; `400 {"error": ...}`
(malformed/invalid payload, unknown printing/finish, exceeds `deal`, unknown half-deck);
`401 {"error": "unauthorized"}` (missing/wrong table key); `403 {"error": "unknown account"}`;
`404 {"error": "Not found"}` (no key configured) or `404 {"error": "cube not found"}`;
`409 {"error": ...}` (kind/cube mismatch or disallowed state transition);
`413 {"error": "request body is too large"}`. No error or response names any dealt card or
printing.

**Sealed means sealed.** While `state == "under_way"`, `GET /api/drafts`,
`GET /api/drafts/{id}`, `list_drafts`, `get_draft`, pull-list reads and refusals never
disclose any card or printing in any pack (`cards` is `null`; only `number`, `round`,
`seat`, `state` and `card_count` are shown). `tests/test_table_drafts.py` is the gate.

## Legacy upgrade path (`mtg tenant legacy-migrate` / `legacy-rollback`)

`tenancy/upgrade.py` moves a pre-tenancy `collection.sqlite` onto a ULID tenant. The legacy
file is **never written**: the catalogue is copied to `$MTGC_HOME/shared.sqlite` (kept if
present, never rewritten), the user file is copied via `sqlite3.backup()` onto a fresh ULID,
the catalogue is dropped from the copy, and the served `collection_view` digest must match
or the copy is detached and purged. Each step is idempotent and refuses a write-locked
database. Before touching anything it measures what it will write (catalogue copy + tenant copy + 25% prune/VACUUM headroom) and refuses with "needs N G, has M G free on <fs>"; `legacy-migrate --check-space` runs only that check, for the cutover runbook *before* production is stopped . Rollback is a detach; migrating again makes a *new* copy of the legacy file. Nothing
here is imported by the server (never a startup gate) and nothing touches backups, so the old
backup prefix stays addressable. `tests/test_upgrade_path.py` is the gate.
