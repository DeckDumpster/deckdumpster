"""
Hand-written implementation for sheets_initial_load_and_set_select.

Loads the Sheets tab, waits for set input to enable, searches for
Bloomburrow, selects it, and verifies product buttons appear.
"""


def steps(harness):
    # start_page: /sheets — auto-navigated by test runner.

    # Wait for sets to finish loading (input becomes enabled)
    harness.wait_for_visible("#set-input:not([disabled])")

    # The enabled field is what says the sets have loaded
    harness.wait_for_visible('#set-input[placeholder="Search sets"]:enabled')

    # Type partial name to filter the dropdown
    harness.fill_by_selector("#set-input", "Bloom")
    harness.wait_for_visible("#set-dropdown button")

    # Select the first matching set (Bloomburrow)
    harness.click_by_selector("#set-dropdown button")

    # Wait for the product buttons
    harness.wait_for_visible("#products button")

    # Verify the input now shows the selected set
    assert harness.page.input_value("#set-input") == "Bloomburrow (BLB)"

    harness.screenshot("final_state")
