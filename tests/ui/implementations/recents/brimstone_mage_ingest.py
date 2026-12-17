"""
Brimstone Mage is inserted by --demo as READY_FOR_OCR. The server (with
MTGC_FAKE_AGENT=1) processes it on startup: OCR runs locally, fake agent
returns two candidates. _resolve_candidates should match the ROE printing
despite the unicode artist name ("Volkan Bağa" in DB vs "Volkan Baga"
from agent). With only 1 candidate in the fixture DB, auto-disambiguation
selects it and the card goes directly to DONE.

Recognition's pick is a suggestion, so the card waits under To review with it chosen.

Requires MTGC_FAKE_AGENT=1 and ROE cached in the fixture DB.
"""


def steps(harness):
    # Brimstone Mage was inserted as READY_FOR_OCR by --demo.
    # Server processes it on startup. Wait for cards to appear.
    harness.navigate("/recent")
    harness.wait_for_visible("#queue .qi:has-text('Brimstone Mage')")

    # After the unicode artist fix, _resolve_candidates finds the ROE
    # printing. With 1 candidate, auto-disambiguation selects it: the card
    # opens with that printing chosen. Before the fix it had none.
    harness.click_by_selector("#queue .qi:has-text('Brimstone Mage')")
    harness.wait_for_visible("#item .cand[aria-checked='true']")

    harness.screenshot("final_state")
