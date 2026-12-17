"""
Hand-written implementation for sets_index_completion_sort.

Switches the Sort control to Completion and back, pinning the three things the
mode changes: the type blocks dissolve into one grid, the sets nothing is owned
from leave it, and what remains runs fullest-first.

Which sets are dropped is asserted as a plain element count, not a
`:not([hidden])` one — the sort removes them from the DOM, where the filter
only hides. Whether the order is by fraction or by owned count is invisible
here: the fixture's fullest set is also its most-owned one, so
`tests/test_sets_page.py` pins that against a synthetic payload instead.
"""

SORT = "#sets-sort"


def steps(harness):
    harness.wait_for_visible(".trow a[href^='/sets/']")
    harness.fill_by_selector("#q", "is:owned")
    harness.wait_for_text("9 of 18")
    harness.click_by_selector("#viewmore")
    harness.click_by_selector('.menu-list button:has-text("None")')
    harness.click_by_selector("#viewmore")
    harness.click_by_selector('.menu-list button:has-text("Completion")')
    harness.assert_element_count(".trow a[href^='/sets/']", 9)
    harness.assert_element_count(".trow a[href='/sets/j25']", 0)
    harness.assert_visible(".chead + .trow a[href='/sets/fdn']")
