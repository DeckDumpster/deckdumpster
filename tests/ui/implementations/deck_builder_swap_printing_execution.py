"""
Hand-written implementation for deck_builder_swap_printing_execution.

Verifies that clicking an alternate printing swaps it in the deck.
"""


def steps(harness):
    # Create an idea deck with an expected card that has multiple printings.
    # Pick a card with >1 non-digital printing so the swap modal has alternatives.
    deck_id = harness.page.evaluate("""async () => {
        const res = await fetch('/api/decks', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({name: 'Swap Exec Test', format: 'jumpstart', state: 'idea'})
        });
        const deck = await res.json();
        const colRes = await fetch('/api/collection?limit=50');
        const cards = (await colRes.json()).rows;  // page envelope: {rows, total, limit, offset}
        // Find a card with multiple printings by checking the by-oracle endpoint
        for (const card of cards) {
            const pRes = await fetch('/api/printings/by-oracle/' + card.oracle_id);
            const printings = await pRes.json();
            if (printings.length > 1) {
                await fetch('/api/decks/' + deck.id + '/expected-cards/add', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({printing_ids: [card.printing_id]})
                });
                return deck.id;
            }
        }
        // Fallback: use first card even if only one printing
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
    before = harness.page.locator("#cards .trow [data-swap]").first.inner_text()
    harness.click_by_selector("#cards .trow [data-swap]")
    harness.click_by_selector('[data-printing][aria-current="false"] >> nth=0')
    harness.wait_for_hidden(".sheet")
    harness.wait_for_hidden(f'#cards .trow [data-swap]:text-is("{before}")')
    harness.click_by_selector("#cards .trow [data-swap]")
    harness.wait_for_visible('[data-printing][aria-current="true"]')
    harness.screenshot("final_state")
