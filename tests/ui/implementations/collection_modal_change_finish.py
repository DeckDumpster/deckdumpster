"""
Hand-written implementation for collection_modal_change_finish.

Opens a card modal from the collection page, switches the copy's
finish from nonfoil to foil via the inline select, and verifies the
modal refreshes in place — the new finish appears in the copy header
without navigating away.
"""


def steps(harness):
    # start_page: /collection
    harness.wait_for_visible("#vtbody .trow", timeout=5_000)
    # Filter down to the target card so click_by_text is unambiguous.
    harness.fill_by_placeholder("Search (e.g. t:creature c:r mv>=3)", "Beast-Kin")
    harness.press_key("Enter")
    harness.wait_for_text("Beast-Kin Ranger", timeout=5_000)
    harness.click_by_text("Beast-Kin Ranger")
    # Modal opens and loads copies asynchronously.
    harness.wait_for_visible(".cardsheet")
    harness.wait_for_visible(".copyrow", timeout=5_000)
    harness.click_by_selector(".copyrow >> nth=0")
    assert "Non-foil" in harness.page.inner_text(".copypanel .ph")
    harness.screenshot("modal_open_nonfoil")
    # Flip finish to foil — handler PUTs /api/collection/3, then
    # reloads the copies and the rows in place.
    harness.click_by_selector(".copypanel [data-act='copymore']")
    harness.click_by_selector('.menu-list button:has-text("Edit…")')
    harness.select_by_label(".change-finish-select", "Foil")
    # The same modal should now show the updated copy header.
    harness.page.wait_for_function("() => /Foil/.test(document.querySelector('.copypanel .ph').innerText)", timeout=5_000)
    harness.assert_visible(".copypanel")
    harness.screenshot("final_state")
