"""
Generated from intent: binders_create_and_manage
Generated at: 2026-03-01T00:12:41Z
System version: d11cf4c
Intent hash: af906972c09537c8
"""


def steps(harness):
    harness.click_by_selector('.phead button:has-text("New binder")')
    harness.fill_by_placeholder("My Trade Binder", "Test Binder")
    harness.fill_by_placeholder("e.g. blue, black ultra pro", "red")
    harness.click_by_selector(".sheet .foot .btn-primary")
    harness.wait_for_visible('#binder-name:text-is("Test Binder")')
    harness.click_by_selector('.phead button:has-text("Add cards")')
    harness.fill_by_selector("#picker-search", "Preacher")
    harness.click_by_selector('#picker-cards .picker-card:has-text("Preacher of the Schism")')
    harness.click_by_selector("#add-picked")
    harness.wait_for_hidden("#add-cards-form")
    harness.screenshot("final_state")
