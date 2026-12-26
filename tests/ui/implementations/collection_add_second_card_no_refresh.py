"""
Test that the Add button works on consecutive modal opens without page refresh.

Opens a card modal, adds a card via the Add form, closes the modal,
opens a second card's modal, and successfully adds via the same Add flow.
Verifies the form appears on the second click (regression for event
listener accumulation bug).
"""


def steps(harness):
    # Wait for collection to load.
    harness.wait_for_visible("#vtbody .trow")
    # Switch to grid view for direct card click handler.
    harness.click_by_selector("#view-grid-btn")
    # Click the first card in grid view to open the modal.
    harness.click_by_selector("#vgrid .tile[data-i]")
    # Wait for modal to appear.
    harness.wait_for_visible(".cardsheet", timeout=5_000)
    # Click the "Add" button to show the add form.
    harness.click_by_selector(".sheet [data-act='add-one']")
    # Fill in purchase details for the first card.
    # The printing has two finishes, so one has to be chosen.
    harness.select_by_label(".sheet-form [name='finish']", "Non-foil")
    harness.fill_by_selector(".sheet-form [name='price']", "1.00")
    harness.fill_by_selector(".sheet-form [name='source']", "TestFirst")
    # Confirm the addition.
    harness.click_by_selector(".sheet-form button[type=submit]")
    harness.screenshot("first_card_added")
    # Close the modal.
    harness.press_key("Escape")
    # Click the second card in grid view.
    harness.click_by_selector("#vgrid .tile[data-i]:nth-child(2)")
    # Wait for the modal to reappear.
    harness.wait_for_visible(".cardsheet", timeout=5_000)
    # Click "Add" again — this is the regression check.
    harness.click_by_selector(".sheet [data-act='add-one']")
    # The form must appear. Fill in details for the second card.
    # The printing has two finishes, so one has to be chosen.
    harness.select_by_label(".sheet-form [name='finish']", "Non-foil")
    harness.fill_by_selector(".sheet-form [name='price']", "2.00")
    harness.fill_by_selector(".sheet-form [name='source']", "TestSecond")
    # Confirm the second addition.
    harness.click_by_selector(".sheet-form button[type=submit]")
    harness.screenshot("second_card_added")
