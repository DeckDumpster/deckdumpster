"""
Hand-written implementation for crack_pack_product_selection.

Selects a set, verifies product buttons appear with first auto-selected,
buttons become enabled, then switches to a different product.
"""


def steps(harness):
    # Harness auto-navigates to /crack (from hint start_page)
    harness.wait_for_visible("#set-input")

    # Wait for sets to finish loading (placeholder changes from "Loading sets...")
    harness.wait_for_visible('#set-input[placeholder="Search sets"]:enabled')

    # Search for and select Foundations
    harness.fill_by_selector("#set-input", "Foundations")
    harness.wait_for_visible("#set-dropdown button")
    harness.click_by_selector("#set-dropdown button")

    # Wait for the product buttons
    harness.wait_for_visible("#products button")

    # Open a pack is enabled and the Sheets tab is there
    harness.assert_hidden("#open-btn[disabled]")
    harness.assert_visible('[data-tab="sheets"]')

    # The first product is selected
    harness.assert_visible('[data-product="beginner"][aria-pressed="true"]')
    harness.assert_text_present("Beginner")

    # Click a different product to switch
    harness.click_by_selector('[data-product="collector"]')

    # The selection moved
    harness.assert_visible('[data-product="collector"][aria-pressed="true"]')
    harness.assert_text_present("Collector")

    harness.screenshot("final_state")
