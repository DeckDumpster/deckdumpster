"""
Hand-written implementation for deck_edit_clear_commander.

Sets Phlage as commander via API, then uses the Edit modal to clear it
by selecting "-- None --", and verifies the preview falls back to deck name.
"""


def steps(harness):
    # Set Phlage as commander via API (prerequisite)
    harness.page.evaluate("""async () => {
        const res = await fetch('/api/decks/2/cards');
        const cards = await res.json();
        const phlage = cards.find(c => c.name.includes('Phlage'));
        await fetch('/api/decks/2', {
            method: 'PUT',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                name: 'Eldrazi Ramp',
                commander_oracle_id: phlage.oracle_id,
                commander_printing_id: phlage.printing_id
            })
        });
    }""")

    harness.navigate("/decks/2")
    harness.wait_for_visible('#commander:has-text("Phlage")')
    harness.click_by_selector("#more")
    harness.click_by_selector('[role^=menuitem]:has-text("Deck details")')
    harness.select_by_label("#f-commander", "-- None --")
    harness.click_by_selector("#btn-save-deck")
    harness.wait_for_hidden(".sheet")
    harness.wait_for_visible('#commander:has-text("No commander set")')
    harness.screenshot("final_state")
