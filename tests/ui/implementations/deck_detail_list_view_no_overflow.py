"""
Implementation for deck_detail_list_view_no_overflow.

Navigates to a deck detail page in list view and verifies that the
type-grouped card columns fit within the viewport without overflow
at both desktop and mobile widths.
"""


def _assert_no_overflow(harness, label):
    overflow = harness.page.evaluate(
        "document.body.scrollWidth > document.body.clientWidth"
    )
    if overflow:
        scroll_w = harness.page.evaluate("document.body.scrollWidth")
        client_w = harness.page.evaluate("document.body.clientWidth")
        raise AssertionError(
            f"Horizontal overflow at {label}: scrollWidth={scroll_w} > clientWidth={client_w}"
        )


def steps(harness):
    harness.page.evaluate("localStorage.setItem('dd-deck-view', 'list')")
    harness.navigate("/decks/1")
    harness.wait_for_visible("#cards .trow")
    _assert_no_overflow(harness, "desktop (1280px)")
    harness.screenshot("desktop")
    harness.page.set_viewport_size({"width": 390, "height": 844})
    _assert_no_overflow(harness, "mobile (390px)")
    harness.screenshot("final_state")
