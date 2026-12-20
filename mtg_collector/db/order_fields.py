"""What an order's date, shipping and link fields hold, and how a source's text becomes them.

One place for the rules: every writer of an order (import, the order page, MCP) and the
migration call these.
"""

from datetime import date, datetime
from typing import Optional
from urllib.parse import quote

SHIPPING_STATUSES = ("not_confirmed", "shipped", "canceled")

#: How a person reads each status. Pages say this, never the stored word.
SHIPPING_STATUS_LABELS = {
    "not_confirmed": "Shipping not confirmed",
    "shipped": "Shipped",
    "canceled": "Canceled",
}

_TEXT_DATE_FORMATS = ("%B %d, %Y", "%b %d, %Y")


def iso_date(value: Optional[str]) -> Optional[str]:
    """An order date as ``YYYY-MM-DD``: ISO or "December 14, 2026" in; blank is None.

    Raises ValueError for any other text.
    """
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        pass
    for fmt in _TEXT_DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"{text!r} is not a date; use YYYY-MM-DD")


def shipping_status(value: Optional[str]) -> Optional[str]:
    """A shipping status as stored: one of SHIPPING_STATUSES, or None for blank."""
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    if text not in SHIPPING_STATUSES:
        raise ValueError(f"shipping_status must be one of {', '.join(SHIPPING_STATUSES)}")
    return text


def legacy_shipping_status(text: Optional[str]) -> Optional[str]:
    """The status an old free-text ``shipping_status`` said, or None when it said none."""
    lowered = (text or "").strip().lower()
    if lowered.startswith("shipping not confirmed"):
        return "not_confirmed"
    if lowered.startswith("shipped"):
        return "shipped"
    if lowered.startswith(("canceled", "cancelled")):
        return "canceled"
    return None


def tracking_url(source: Optional[str], tracking_number: Optional[str]) -> Optional[str]:
    """Where a tracking number is followed, or None when the source has no tracker."""
    if source == "tcgplayer" and tracking_number:
        return f"https://tcgp.shipment.co/track/{quote(tracking_number, safe='')}"
    return None


def order_link(source: Optional[str], order_number: Optional[str]) -> Optional[str]:
    """The order on the seller's site, or None where the source has no known site."""
    if source == "tcgplayer" and order_number:
        return ("https://store.tcgplayer.com/myaccount/orderhistory?SearchString="
                + quote(order_number, safe=""))
    if source == "cardkingdom" and order_number:
        return "https://www.cardkingdom.com/myaccount/invoice/" + quote(order_number, safe="")
    return None
