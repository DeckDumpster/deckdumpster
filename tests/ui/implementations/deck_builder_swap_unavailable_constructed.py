"""
Hand-written implementation for deck_builder_swap_unavailable_constructed.

Verifies swap button does not appear on constructed decks but does
appear on idea decks.
"""


def steps(harness):
    # Create an idea deck with expected cards via API
    deck_id = harness.page.evaluate("""async () => {
        const res = await fetch('/api/decks', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({name: 'Swap Vis Test', format: 'jumpstart', state: 'idea'})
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
    harness.navigate("/decks/1")
    harness.click_by_selector("#edit")
    harness.wait_for_visible("#cards .trow .stepper")
    harness.assert_hidden("[data-swap]")
    harness.screenshot("constructed_no_swap")
    harness.navigate("/decks/" + str(deck_id))
    harness.click_by_selector("#edit")
    harness.assert_visible("#cards .trow [data-swap]")
    harness.screenshot("final_state")
