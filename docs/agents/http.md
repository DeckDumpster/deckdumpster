# Response headers, caching and asset addresses

## HTTP response semantics — one door, policy keyed on the response

Every body that carries a validator leaves through `send` in `mtg_collector/native_reply.py`, and the caching rules
follow from **what the response is**, not from a string the caller passed.
`mtg_collector/http_cache.py` holds the decisions as pure functions.

Four policies, and there is no fifth: `CACHE_DOCUMENT` (`public, no-cache`) for
HTML and for any `/static/*` URL carrying no digest, `CACHE_HASHED_ASSET`
(`public, max-age=31536000, immutable`) for a content-addressed asset URL,
`CACHE_IMMUTABLE` for the ingest-image path (whose headers are unchanged, at
`public, max-age=86400, immutable`), `CACHE_API` (`private, no-cache`) for JSON.
SSE sets its own headers and is untouched.

**`immutable` is a promise about the URL, not about the bytes.** The ingest-image
path rests on a convention — the upload handler refuses a name that already
exists — which is why its window stays a day and not a year; a hash in the URL is
what would earn more. A bare `/static/app.css` rests on nothing at all: it is
rewritten by every deploy, so a long max-age on it is the same bug the pages had.
A page served `public, max-age=86400` with no validator is
held for a day by the edge of the Cloudflare tunnel in front of `magic.dumpster.cards`, and a
deploy does not show; a hard refresh defeats the browser cache, not the edge.

**The ETag varies with the encoding** — `"<h>"` identity, `"<h>-gzip"` — plus
`Vary: Accept-Encoding`. One tag for two representations is how a cache serves
gzipped bytes to a client that asked for none, or satisfies a byte range out of
the wrong representation; two tags makes that unrepresentable. For the same
reason **a Range request forces identity**, and `Accept-Ranges` is advertised
only on identity responses.

The ETag is a hash of the body, never the mtime: "did this page change on disk"
is what it has to answer, and it stays correct across a container rebuild, which
resets every mtime without changing a byte. There is deliberately **no
`Last-Modified`** — `If-None-Match` already wins whenever a client sends both,
so a second validator would be a second date-parsing error path with no caller.

An unparseable or multi-range `Range` is *ignored* (200), which is what RFC 9110
requires; only a well-formed range outside the representation is a 416.

**Verifying this needs the CDN.** `deploy/cdn-check.sh` compares the edge's ETag
with the origin's: a localhost check passes while the
public site is stale. See `deploy/README.md` → "CDN deploy check".

## Content-addressed assets (`/static/shared.<digest>.css`)

`mtg_collector/static_assets.py` is what puts a hash in the URL, and it is the
only reason any asset may be `immutable`. Pages keep naming their assets by the
path on disk; **the digest is minted as the document goes out**, so there is no
build step, no manifest to regenerate, and an edit is live on the next page load.
`deck.html` names 15 subresources — unhashed, each is a conditional round trip on
a warm load, and hashed, none is.

- **The digest goes in the filename, never in a path segment.**
  `vendor/keyrune/keyrune.min.css` asks for `url('fonts/keyrune.woff2')`, which
  resolves against the directory it was served from. Hashing a directory would
  404 every glyph — the same break `tests/test_vendored_fonts.py` exists to
  prevent, arrived at from the other side.
- **HTML is never content-addressed.** A document's bytes on the wire change
  whenever an asset it names changes, while its own file does not; a digest taken
  from that file would be a promise about bytes nobody sent. Documents stay
  `no-cache` — a document being re-fetched is what makes a deploy visible at all.
- **A stale digest is a 404, never today's bytes.** Serving current content under
  a URL that asked for older content is how a client ends up holding the wrong
  thing under a promise it cannot revalidate away. The only window is a page
  whose HTML predates the deploy, and that HTML is `no-cache`.
- **An unhashed `/static/*` URL still works and still revalidates**, as
  any document does. An asset opts *into* immutability by existing on disk, so a
  reference naming no file stays the visible 404 it always was, and the two JS
  files that build `/static/card_back.jpeg` in a string keep today's behaviour.
