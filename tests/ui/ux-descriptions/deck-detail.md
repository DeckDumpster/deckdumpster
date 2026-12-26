# Deck page (`/decks/:id`)

The header holds the deck's name, format (and precon), card count against the format's
size, value, state, deck group (a link), legality, and on a commander deck its commander or
"No commander set" with a Set commander menu. Add cards, Edit and ⋯ sit beside it; on a
phone ⋯ holds all three.

Two tabs, Cards and Stats.

**Cards.** The search box is the only filter (name, `t:`, `c:`, `zone:`, `is:tobuy`,
`is:ordered`, `is:short`, `is:extra`, `is:held`). Three views: Compact (a decklist in
columns), List (rows with art) and Grid (card images, with a cards-a-row control); the view
and the count are kept across reload. Lines group by zone (commander first, sideboard last)
and by type, each with its count. A planned deck's lines say what they lack ("to buy", "on
order", "short") "extra" or "not in the plan", and a banner offers to buy what is missing.

**Edit mode** gives each line a quantity stepper, a remove button and, on an unconstructed
deck, a printing swap.

**The card modal** (tap a card) has a section named for the deck (In Bolt Tribal): quantity, Another printing,
Move to, Make commander and Remove, and a link to the card page.

**Stats.** Mana curve, colours, lands, legality, types, value, and the expected list with
completeness and reassembly.

**⋯** also holds Deck details, Copy a link, Import expected list, Build from my collection,
Add expected cards to the collection, Bling, Release the cards and Delete deck.
