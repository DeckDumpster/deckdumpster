"""
Hand-written implementation for sets_binder_second_add_joins_the_batch.

Two pip adds in one page visit, on two different tiles, and one batch holding
both -- not one batch per click.
"""

BINDER_BADGES = """() => [...document.querySelectorAll('.trow .c-bkind')]
    .filter(b => b.textContent.trim() === 'Binder').length"""


def steps(harness):
    # start_page: /sets/spg?q=is%3Aneed — auto-navigated by test runner.

    harness.wait_for_text("164 of 165", timeout=5_000)
    harness.assert_hidden("#batch-link")

    # First add: creates the visit's batch.
    harness.click_by_selector(".bgrid .bt:nth-child(1) [data-pip]:first-of-type")
    harness.wait_for_visible("#batch-link", timeout=3_000)
    first = harness.page.get_attribute("#batch-link", "href")

    # Second add, a different card, same visit. The first card has left the
    # is:need view, so the next one is now first.
    harness.click_by_selector(".bgrid .bt:nth-child(1) [data-pip]:first-of-type")
    harness.wait_for_text("162 of 165", timeout=3_000)
    harness.page.wait_for_function(
        "document.querySelector('#visit b').textContent === '2'", timeout=3_000)
    harness.assert_element_count(".pip-error", 0)
    second = harness.page.get_attribute("#batch-link", "href")

    assert second == first, (
        f"The second add opened another batch: {first} -> {second}"
    )

    harness.navigate("/batches")
    harness.wait_for_visible(".trow")

    binder = harness.page.evaluate(BINDER_BADGES)
    assert binder == 1, f"Expected 1 Binder batch for the pass, found {binder}"

    harness.assert_text_present("Special Guests binder")
    harness.assert_element_count('.trow:has-text("Special Guests binder") .c-cards .num:text-is("2")', 1)

    harness.screenshot("final_state")
