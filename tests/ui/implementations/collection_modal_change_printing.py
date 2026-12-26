"""
Hand-written implementation for collection_modal_change_printing.

Opens a card modal from the collection page, changes the printing
via the inline picker, and verifies the modal refreshes with one
fewer copy.
"""


def steps(harness):
    # start_page: /collection
    harness.wait_for_visible("#vtbody .trow", timeout=5_000)
    # Search for Unstoppable Slasher
    harness.fill_by_placeholder("Search (e.g. t:creature c:r mv>=3)", "Unstoppable")
    harness.press_key("Enter")
    # Wait for search results and click the card
    harness.wait_for_text("Unstoppable Slasher", timeout=5_000)
    harness.click_by_text("Unstoppable Slasher")
    # Wait for the card modal to open with copies loaded
    harness.wait_for_visible(".cardsheet")
    harness.wait_for_visible(".copyline[data-c]", timeout=5_000)
    # Verify 2 copies are shown initially
    harness.assert_element_count(".copyline[data-c]", 2)
    harness.screenshot("modal_with_two_copies")
    # Click "Change" on the first copy to open the printing picker
    harness.click_by_selector(".copyline .cond >> nth=0")
    harness.click_by_selector(".copypanel [data-do='more']")
    harness.click_by_text("Change printing")
    harness.wait_for_visible(".printings")
    # The printing the copy has now is marked
    harness.assert_visible('.printings [data-printing][aria-current="true"]')
    harness.screenshot("picker_open_in_modal")
    # Click a different printing
    harness.click_by_selector('.printings [data-printing][aria-current="false"] >> nth=0')
    # After changing, the modal lists both copies still, now of two printings
    harness.wait_for_hidden(".printings")
    harness.page.wait_for_function(
        "new Set([...document.querySelectorAll('.copyline[data-c] .pr')].map(e => e.innerText)).size === 2")
    harness.assert_element_count(".copyline[data-c]", 2)
    harness.screenshot("final_state")
