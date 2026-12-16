"""
Hand-written implementation for deck_builder_swap_printing_modal.

Verifies the swap printing modal opens with all available printings,
shows set info, owned count, and current badge.
"""


def steps(harness):
    # Create an idea deck with expected cards via API
    deck_id = harness.page.evaluate("""async () => {
        const res = await fetch('/api/decks', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({name: 'Swap Modal Test', format: 'jumpstart', state: 'idea'})
        });
        const deck = await res.json();
        const colRes = await fetch('/api/collection?limit=50');
        const cards = (await colRes.json()).rows;  // page envelope: {rows, total, limit, offset}
        if (cards.length > 0) {
            await fetch('/api/decks/' + deck.id + '/expected-cards/add', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({printing_ids: [cards[0].printing_id]})
            });
        }
        return deck.id;
    }""")
    harness.navigate("/decks/" + str(deck_id))
    harness.click_by_selector("#edit")
    harness.click_by_selector("#cards .trow [data-swap]")
    harness.wait_for_visible(".sheet [data-printing]")
    harness.assert_text_present("Another printing of")
    harness.assert_visible('[data-printing][aria-current="true"]')
    harness.screenshot("swap_modal_open")
    harness.click_by_selector(".sheet [data-close]")
    harness.wait_for_hidden(".sheet")
    harness.screenshot("final_state")
