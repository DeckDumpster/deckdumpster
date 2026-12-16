"""
Hand-written implementation for decks_import_expected_and_completeness.

Opens Bolt Tribal (standalone deck detail page at /decks/1), imports an
expected list with one card present (Beast-Kin Ranger) and one missing
but unassigned (Cathar Commando), then verifies the completeness section
shows both groups.
"""


def steps(harness):
    harness.click_by_text("Bolt Tribal")
    harness.wait_for_visible('h1:has-text("Bolt Tribal")')
    harness.click_by_selector("#more")
    harness.click_by_selector('[role^=menuitem]:has-text("Import expected list")')
    harness.fill_by_selector("#f-expected-list", "1 Beast-Kin Ranger (FDN) 100\n1 Cathar Commando (FDN) 139")
    harness.click_by_selector("#btn-import-expected-confirm")
    harness.wait_for_hidden(".sheet")
    harness.click_by_selector('#tabs [data-tab="stats"]')
    harness.wait_for_visible("#p-expected")
    harness.assert_text_present("Present")
    harness.assert_text_present("Beast-Kin Ranger")
    harness.assert_text_present("Missing")
    harness.assert_text_present("Cathar Commando")
    harness.assert_text_present("Unassigned")
    harness.screenshot("final_state")
