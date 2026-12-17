"""
Generated from intent: collection_modal_close
Generated at: 2026-02-28T23:35:29Z
System version: d11cf4c
Intent hash: f6e5c44e1ec1f7e9
"""


def steps(harness):
    harness.click_by_selector("#vtbody .trow[data-i='0'] .nm")
    harness.wait_for_visible(".cardsheet")
    harness.press_key("Escape")
    harness.wait_for_hidden(".cardsheet")
    harness.screenshot("final_state")
