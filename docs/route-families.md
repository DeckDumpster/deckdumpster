# Route families and the strangler (multi-tenancy N3)

The ASGI app (`mtg_collector/asgi_app.py`) is the only listener. A family is
**native** once its routes are FastAPI handlers in `mtg_collector/routes/<family>.py`
and registered in `create_app` ahead of the legacy catch-all; anything a native
family does not claim still falls through to `CrackPackHandler` via the adapter.
Route counts are `do_GET`/`do_POST`/`do_PUT`/`do_DELETE` branches in
`crack_pack_server.py` as of 2026-10-11 (page routes are `PAGE_ROUTES`, 28 of them).

| # | Family | Routes (prefix: branches) | Status |
|---|---|---|---|
| 1 | **collection** | `/api/collection*` (GET 4, POST 4, PUT 1, DELETE 2), `/api/search` alias | **native** (sp-5y2g2x) |
| 2 | **decks** + deck-builder | `/api/decks*`, `/api/deck-builder*`, `/api/deck-groups*`, `/api/cubes*`, `/api/precons*`, `/api/jumpstart*`, in `routes/decks.py`, `deck_builder.py`, `cubes.py`, `precons.py`, `jumpstart.py` | **native** (sp-pcgs1b) |
| 3 | binders + set-browse | `/api/binders*`, `/api/boxes*` in `routes/binders.py`, `boxes.py`; `set-browse` 1 | **native** (sp-o05qzq), except `set-browse` |
| 4 | ingest (OCR, corners, ids, import, batches) | `/api/ingest2*`, `/api/ingest/image/*`, `/api/source-image/*`, `/api/corners*`, `/api/ingest-ids*`, `/api/import*`, `/api/batches*`, `/api/corner-batches*`, in `routes/ingest.py`, `batches.py` | **native** (sp-ll4jpu) |
| 5 | orders | `/api/orders*`, `/api/order/*`, in `routes/orders.py` | **native** (sp-4yzt24) |
| 6 | sealed | `/api/sealed*`, `/api/products`, in `routes/sealed.py` | **native** (sp-4yzt24) |
| 7 | catalog reads | `sets`, `cached-sets`, `card`, `cards`, `printings`, `sheets`, `generate`, `set-value-data`, `price-history`, `prices-status`, `fetch-prices`, `search-suggest` | legacy |
| 8 | wishlist, views, settings, shorten | `/api/wishlist*`, `/api/views*` in `routes/wishlist.py`, `views.py`; `settings` 1/-/1, `shorten` | **native** (sp-o05qzq), except `settings` and `shorten` |
| 9 | pages and static | `PAGE_ROUTES`, `/static/*` | legacy |

The last bead deletes the adapter and `CrackPackHandler`.

## How a family is ported

- The handler logic becomes plain functions `(get_conn, ...) -> Json` in the family
  module. The native route calls them; the legacy `CrackPackHandler._api_*` method
  delegates to the same function (`_send_result`), so the two cannot drift while
  the existing suites (which drive the legacy methods) still run unchanged.
- Query parameters are read with `parse_qs`, exactly as before, so status codes and
  error bodies are unchanged; they are not turned into FastAPI-validated models
  (that would change 400s to 422s, a behaviour change this series does not make).
- Path ids use Starlette's `:int` convertor. A non-numeric id does not match the
  native route and falls through to the adapter, which answers as it always did.
- `Json`, and the reading of a request, are in `mtg_collector/native_reply.py`.
  JSON leaves through its `respond`, which applies the same `CACHE_API` / ETag /
  gzip policy as `CrackPackHandler._respond`.
- The connection comes from `tenant_opener(db_path)`, which calls `current_tenant()`
  first and so raises outside a resolved request.

## Expired sign-in on an in-page action (sp-3ojucg)

`OidcMiddleware` (`mtg_collector/oidc.py`) is where it is caught. A request with
`Sec-Fetch-Mode: navigate` (or, with no such header, a GET) gets the 303 to
`/auth/login?return_to=<path+query>`. Anything else (fetch/XHR) gets a 401 with
`X-Login-Required: 1`, since a fetch cannot follow a cross-origin redirect.
`static/session-guard.js`, injected first in `<head>` of every document by
`AssetHasher.rewrite`, wraps `fetch`/XHR and turns that 401 into
`/auth/login?return_to=<current page>`; login then returns there.
