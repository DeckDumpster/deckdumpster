"""
Hand-written implementation for deck_edit_nominate_commander.

Opens Edit on a commander deck with no commander set, selects a legendary
creature from the Commander dropdown, saves, and verifies the preview updates.
"""


def steps(harness):
    # Ensure deck 2 has no commander set
    harness.page.evaluate("""async () => {
        await fetch('/api/decks/2', {
            method: 'PUT',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({name: 'Eldrazi Ramp', commander_oracle_id: null, commander_printing_id: null})
        });
    }""")

    harness.navigate("/decks/2")
    harness.wait_for_text("No commander set")
    harness.click_by_selector("#setcmd")
    harness.click_by_selector('[role^=menuitem]:has-text("Bonny Pall, Clearcutter")')
    harness.wait_for_visible('#commander:has-text("Bonny Pall, Clearcutter")')
    harness.screenshot("final_state")
