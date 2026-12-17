"""
Hand-written implementation for sets_index_completion_meters.

A meter is a fraction, so it is drawn only when there is something to be a
fraction of. Seventeen of the fixture's eighteen cached sets store a base
boundary and draw both meters; spg stores none — MTGJSON reports baseSetSize 0
for Special Guests — and must draw only the all-printings one rather than
render 0 / 0 as NaN%.

Both states in one page is the point: before de-1ov the fixture reached only
the hidden case, so nothing here could tell a correctly hidden meter from a
meter that never renders.
"""


def steps(harness):
    harness.wait_for_visible(".trow a[href='/sets/fdn']")
    harness.click_by_selector('[data-fold="type-masterpiece"]')
    harness.assert_text_absent("NaN")
    harness.assert_visible(".trow:has(a[href='/sets/fdn']) .c-base .bar")
    assert _meters(harness, "fdn") == ["12 / 291", "12 / 771"]
    # spg stores no base boundary, so only the all-printings meter is drawn.
    assert _meters(harness, "spg") == ["—", "1 / 165"]


def _meters(harness, set_code):
    return [
        " ".join(text.split())
        for text in harness.page.locator(
            f".trow:has(a[href='/sets/{set_code}']) :is(.c-base, .c-all)"
        ).all_inner_texts()
    ]
