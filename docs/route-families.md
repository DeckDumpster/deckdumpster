# Route families

The ASGI app (`mtg_collector/asgi_app.py`) is the only listener, and every route is a FastAPI
handler in `mtg_collector/routes/<family>.py`, registered in `create_app`. Starlette matches in
registration order; `routes/pages.py` goes last and takes what is left: pages (`PAGE_ROUTES`),
`/static/*`, and a JSON 404.

## How a family is written

- The handler logic is plain functions `(get_conn, ...) -> Json` in the family module. The route
  calls them.
- Query parameters are read with `parse_qs`, so a bad one is a 400 with an error body; they are not
  FastAPI-validated models, which would answer 422.
- Path ids use Starlette's `:int` convertor, and a non-numeric id is then the JSON 404. A few
  routes take the segment as `:path` and `int()` it themselves, so a non-number is a 500, as their
  callers have always had it.
- Some routes read the rest of the path as sent, still percent-encoded (`raw_path`).
- `Json`, and the reading of a request, are in `mtg_collector/native_reply.py`. JSON leaves through
  its `respond`, with the `CACHE_API` / ETag / gzip policy.
- The connection comes from `tenant_opener(db_path)`, which calls `current_tenant()` first and so
  raises outside a resolved request.

## Expired sign-in on an in-page action (sp-3ojucg)

`OidcMiddleware` (`mtg_collector/oidc.py`) is where it is caught. A request with
`Sec-Fetch-Mode: navigate` (or, with no such header, a GET) gets the 303 to
`/auth/login?return_to=<path+query>`. Anything else (fetch/XHR) gets a 401 with
`X-Login-Required: 1`, since a fetch cannot follow a cross-origin redirect.
`static/session-guard.js`, injected first in `<head>` of every document by
`AssetHasher.rewrite`, wraps `fetch`/XHR and turns that 401 into
`/auth/login?return_to=<current page>`; login then returns there.
