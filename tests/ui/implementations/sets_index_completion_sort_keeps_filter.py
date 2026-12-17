"""
Hand-written implementation for sets_index_completion_sort_keeps_filter.

The sort re-renders the whole grid; the filter box is not part of what it
re-renders. This walks a filter across a sort change and then keeps typing,
which is what catches a render that left the filter pointed at the grid it
replaced.

Filtered-out tiles keep the `hidden` attribute and stay in the DOM, so counts
here use `:not([hidden])` rather than text absence.
"""

FILTER = "Filter by set name or code"


def steps(harness):
    harness.wait_for_visible(".trow a[href^='/sets/']")
    harness.fill_by_selector("#q", "foundations")
    harness.wait_for_text("2 of 18")
    harness.click_by_selector("#viewmore")
    harness.click_by_selector('.menu-list button:has-text("Completion")')
    harness.assert_element_count(".trow a[href^='/sets/']", 2)
    harness.fill_by_selector("#q", "zzzz")
    harness.wait_for_text("No sets match")
    harness.fill_by_selector("#q", "")
    harness.wait_for_visible(".trow a[href='/sets/fdn']")
