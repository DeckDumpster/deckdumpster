"""What GET /api/card/page answers, for a page test that stands in for the server."""


def card_page(printing, copies, **facts):
    """The card modal's one read: ``printing`` (a row of a page's card list) and its ``copies``.
    A copy lacks only what the test has no word on."""
    base = {"finish": "nonfoil", "condition": "Near Mint", "status": "owned", "purchase_price": None,
            "allowed_statuses": ["listed", "sold"], "status_allows_delete": True, "status_history": [],
            "landed_at": "2026-01-01"}
    return {
        "card": {"oracle_id": "o-1", "oracle_text": "", "keywords": [], **facts},
        "printings": [{
            "tcg_price": None, "ck_price": None, "rarity": "common", "finishes": '["nonfoil"]', "layout": "normal",
            "image_uri": None, **printing,
            "copies": [{**base, "printing_id": printing["printing_id"],
                        **{k: v for k, v in c.items() if v is not None or k not in base}} for c in copies]}],
    }
