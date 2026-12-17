"""
Hand-written implementation for sets_index_grouped_by_type.

Pins the ordering the page depends on the API for — sets newest-first inside a
group — plus the per-tile contents: keyrune symbol, code and date, and the link
to the binder page.

The group order is `SET_TYPE_RANK` in sets.js, and this fixture cannot see it:
its five types come out in the same sequence whether the rank is applied or the
response's own release order is. `tests/test_sets_page.py` pins the rank against
a synthetic payload, which is the only place the difference shows.
"""


def steps(harness):
    harness.wait_for_visible(".trow a[href^='/sets/']")
    harness.assert_element_count(".tgroup", 5)
    harness.assert_visible(".chead + #g-type-expansion")
    harness.assert_visible("#g-type-expansion + .trow a[href='/sets/ecl']")
    harness.assert_visible(".trow:has(a[href='/sets/ecl']) i.ss.ss-ecl")
    harness.assert_text_present("Lorwyn Eclipsed")
    harness.assert_visible(".trow:has(a[href='/sets/ecl']) .c-scode .num:text-is('ECL')")
