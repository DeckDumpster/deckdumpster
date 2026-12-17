"""
Hand-written implementation for sets_binder_first_add_creates_one_batch.

Browses spg without adding anything, then clicks one pip, and checks the
batches page: exactly one Binder batch, named for the set, holding one card.
"""

# The fixture ships two Corner batches, and the binder batch's NAME contains
# the word "binder" too — so the Binder batches are counted off the type badge
# element, whose text is exactly "Binder".
BINDER_BADGES = """() => [...document.querySelectorAll('.trow .c-bkind')]
    .filter(b => b.textContent.trim() === 'Binder').length"""


def steps(harness):
    # start_page: /sets/spg?q=is%3Aneed — auto-navigated by test runner.

    harness.wait_for_text("164 of 165", timeout=5_000)

    # Nothing has been added, so there is no pass to review yet.
    harness.assert_hidden("#batch-link")

    # Browse: sort, search, and flip the direction. None of it posts anything,
    # so none of it may open a batch.
    harness.click_by_selector("#viewmore")
    harness.click_by_selector('.menu-list button:has-text("Name")')
    harness.fill_by_selector("#q", "Atlantis")
    harness.wait_for_text("1 of 165", timeout=5_000)
    harness.fill_by_selector("#q", "is:need")
    harness.wait_for_text("164 of 165", timeout=5_000)
    harness.click_by_selector("#viewmore")
    harness.click_by_selector('.menu-list button:has-text("Descending")')

    harness.assert_hidden("#batch-link")

    # One click on one pip — the first add of the visit.
    harness.click_by_selector(".bgrid .bt:nth-child(1) [data-pip]:first-of-type")

    # The link appears with the add that lands, not on page load: before that
    # there is no batch to link to.
    harness.wait_for_visible("#batch-link", timeout=3_000)
    harness.assert_element_count(".pip-error", 0)
    href = harness.page.get_attribute("#batch-link", "href")
    assert href and href.startswith("/batches/"), f"Unexpected review link: {href!r}"

    harness.navigate("/batches")
    harness.wait_for_visible(".trow")

    # Exactly one, from exactly one add. Browsing having opened batches of its
    # own would show up here as several.
    binder = harness.page.evaluate(BINDER_BADGES)
    assert binder == 1, f"Expected 1 Binder batch, found {binder}"

    harness.assert_text_present("Special Guests binder")
    harness.assert_element_count('.trow:has-text("Special Guests binder") .c-cards .num:text-is("1")', 1)

    harness.screenshot("final_state")
