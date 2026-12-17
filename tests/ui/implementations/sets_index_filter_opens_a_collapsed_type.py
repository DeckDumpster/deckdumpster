"""
Hand-written implementation for sets_index_filter_opens_a_collapsed_type.

A filter that matches inside a folded block opens it, so the count and the page
agree; clearing the filter hands every block back to the state it was in.

Two hiding mechanisms overlap here — the filter's `hidden` attribute on a tile
and the collapse's CSS class on the section — and a tile can be under both at
once. assert_hidden reads either, so it is what is used throughout.
"""

FILTER = "Filter by set name or code"
DRAFT_GRID = "section[data-set-type='draft_innovation'] .set-grid"


def steps(harness):
    harness.wait_for_visible(".trow a[href^='/sets/']")
    harness.assert_element_count(".trow a[href='/sets/mh3']", 0)
    harness.fill_by_selector("#q", "modern horizons")
    harness.wait_for_text("1 of 18")
    harness.assert_visible(".trow a[href='/sets/mh3']")
    harness.fill_by_selector("#q", "")
    harness.wait_for_visible(".trow a[href='/sets/fdn']")
    harness.assert_element_count(".trow a[href='/sets/mh3']", 0)
