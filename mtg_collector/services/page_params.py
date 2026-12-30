"""limit / offset / known_total, read the same way by every paged read."""

# Page bounds for /api/collection. Measured on the real payload (108,630 rows
# for is:unowned): a 250-row page is 212 KB raw / 28 KB gzipped and 434 round
# trips to walk the catalog; 1000 is 855 KB / 103 KB and 108 trips. There is no
# unbounded escape hatch and no sentinel — every caller takes these semantics.
COLLECTION_LIMIT_DEFAULT = 250
COLLECTION_LIMIT_MAX = 1000


class PageParamError(ValueError):
    """A limit/offset the caller must fix. Surfaced as a 400, never clamped."""


def _parse_page_params(params: dict) -> tuple[int, int]:
    """Return (limit, offset) from query params, or raise PageParamError."""
    limit = _page_int(params, "limit", COLLECTION_LIMIT_DEFAULT)
    offset = _page_int(params, "offset", 0)
    if not 1 <= limit <= COLLECTION_LIMIT_MAX:
        raise PageParamError(f"limit must be between 1 and {COLLECTION_LIMIT_MAX}")
    if offset < 0:
        raise PageParamError("offset must be 0 or greater")
    return limit, offset


def _parse_known_total(params: dict) -> int | None:
    """Return the whole-result count the caller already holds, or None.

    `total` describes the result, not the window, so a client walking a result
    it is holding on screen receives the same number over and over -- and every
    window after the first re-derives it by walking the entire grouped body.
    Measured on 110,018 printings, one window at offset=50000 of an is:unowned
    result: 2251 ms for the page, 929 ms to count what the client already had
    (de-j9b).

    A caller that has the number says so and is given it back. Absent, the
    server counts as it always did -- a caller that opens a window cold has no
    number to echo, and taking `total` off later windows entirely would leave
    it no way to get one.
    """
    if not params.get("known_total", [""])[0].strip():
        return None
    total = _page_int(params, "known_total", 0)
    if total < 0:
        raise PageParamError("known_total must be 0 or greater")
    return total


def _page_int(params: dict, name: str, default: int) -> int:
    raw = params.get(name, [""])[0].strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise PageParamError(f"{name} must be an integer") from None
