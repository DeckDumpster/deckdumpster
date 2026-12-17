"""
Hand-written implementation for sets_binder_pip_add_increments_in_place.

Clicks the nonfoil pip on spg's one owned card and verifies the count moves
in place -- no reload, no modal -- while the completion meter stays put.
"""


def steps(harness):
    # start_page: /sets/spg?q=is%3Ahave — auto-navigated by test runner.

    # is:have leaves exactly one tile, so every selector below is
    # unambiguous without indexing.
    harness.wait_for_text("1 of 165", timeout=5_000)
    harness.assert_element_count(".bt", 1)

    # One copy held, so the pip shows its letter; the count appears only
    # above one.
    assert harness.page.inner_text('.bt [data-pip="nonfoil"]').strip() == "N"
    before = harness.page.inner_text(".meters .progress:last-child .num").strip()
    assert before == "1 / 165", f"Unexpected starting meter: {before}"

    # A reload would clear this.
    harness.page.evaluate("window.__binderNoReload = true")

    # One click on the nonfoil pip. No sheet, no form.
    harness.click_by_selector('.bt [data-pip="nonfoil"]')

    # The batch link appears once the request lands, so a rejected add would
    # fail here rather than pass on the optimistic paint.
    harness.wait_for_visible("#batch-link", timeout=3_000)
    assert harness.page.inner_text('.bt [data-pip="nonfoil"]').strip() == "2"
    harness.assert_element_count(".pip-error", 0)
    harness.assert_hidden(".cardsheet")

    assert harness.page.evaluate("window.__binderNoReload === true"), (
        "The page reloaded — the add is supposed to be in place"
    )

    # A second copy fills nothing new.
    after = harness.page.inner_text(".meters .progress:last-child .num").strip()
    assert after == before, f"Meter moved on a second copy: {before} -> {after}"

    harness.screenshot("final_state")
