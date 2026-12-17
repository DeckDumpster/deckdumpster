"""
Hand-written implementation for manual_id_page_initial_state.

The By number tab as it first loads.
"""


def steps(harness):
    # start_page: /import?k=ids (from the hint)
    harness.wait_for_visible("#qcn")
    harness.assert_text_present("Add by number")
    harness.assert_text_present("0 cards")
    harness.assert_text_present("None yet.")
    harness.assert_text_present("Add cards by rarity, number and set, then Find them.")
    harness.assert_visible("[data-tab=ids][aria-selected=true]")
    harness.assert_visible("#qr")
    harness.assert_visible("#qset")
    harness.assert_visible("#qfoil")
    harness.assert_visible("#cond")
    harness.assert_visible("[data-act=read][disabled]")
    harness.assert_visible(".site")

    harness.screenshot("final_state")
