"""
Generated from intent: collection_modal_close
Generated at: 2026-02-28T23:35:29Z
System version: d11cf4c
Intent hash: f6e5c44e1ec1f7e9
"""


def steps(harness):
    harness.click_by_selector("#main > table > tbody > tr:nth-of-type(1) > td:nth-of-type(1)")
    harness.wait_for_visible(".card-modal-overlay.active")
    harness.click_by_selector(".card-modal-close")
    harness.wait_for_hidden(".card-modal-overlay.active")
    harness.screenshot("final_state")
