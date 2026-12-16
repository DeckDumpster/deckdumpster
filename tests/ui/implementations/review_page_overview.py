"""
The queue and the open item. The demo photos were picked by recognition only.
"""


def steps(harness):
    harness.wait_for_visible("#queue section")
    harness.assert_text_present("To review")
    harness.assert_text_present("Canyon Wildcat")
    harness.click_by_selector("#queue .qi:has-text('Canyon Wildcat')")
    harness.wait_for_visible("#item .cand[aria-checked='true']")
    harness.assert_visible("#item .finishrow")
    harness.assert_visible("#item .searchrow input")
    harness.assert_visible("#item [data-act='confirm']")
    harness.assert_visible("#item [data-act='skip']")

    harness.screenshot("final_state")
