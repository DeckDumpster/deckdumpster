# Boosters page, Open a pack tab: UX description

Source: `mtg_collector/static/boosters.html`
Routes: `/crack` (opens this tab), `/sheets?k=open`

## Purpose

A virtual booster: choose a set and product, open a pack, turn its cards over, pick
favourites and record copies you own.

## Page layout

- The shared site header (Sets is current).
- "Boosters", the set field and the product buttons, shared with the Sheets tab.
- Tabs: Open a pack, Sheets. Changing tab keeps the set and product.
- The pack bar: the pack's facts, Surprise, Reveal all, cards a row (not below 600px),
  Open a pack.
- "A tap on a pip adds a copy in" with the condition, then what this visit added.
- The pack's cards as tiles, and the Picks panel (below them on a narrow screen).

## Elements

| Element | Selector | Behaviour |
|---|---|---|
| Set field | `#set-input` | Disabled "Loading sets..." until loaded, then "Search sets". A chosen set reads `Name (CODE)`. Going back selects the text and lists every set. Arrows, Enter, Escape. |
| Set list | `#set-dropdown` (`.open` while shown) | One button per set with booster data. |
| Product | `#products button[data-product]` | The first is selected; `aria-pressed`. |
| Facts | `#pack-header` | "Select a set and open a pack" before a pack; then set, product, card count, variant and its chance, total price, the age of the prices. |
| Surprise | `#surprise` | Applies to the pack on screen: ticked, cards not yet turned over are face down. |
| Reveal all | `#reveal-all-btn` | Disabled while no card is face down. |
| Cards a row | `.cols` stepper ("Fewer a row" / "More a row") | 5, or 3 on a phone; kept on the device. |
| Open a pack | `#open-btn` | Disabled until a set's products have loaded. |
| Condition | `#cond` | What every add uses, the card sheet's too; held for the visit. |
| Visit | `.visit-line`, `#batch-link` | Copies added this visit, all in one batch; "Review this pass" opens it. |

## A card

A tile with art, Foil and treatment tags, its number, a pip per finish
(a tap adds a copy), an "i" button for the card sheet, and one price linking to its
vendor. The rarity edge is on the
card in the card sheet. Face down it shows only the card back. A tap on the art turns it over; a tap on
a face-up card picks it.

The card sheet is the shared one: the card with its rules, flavor and artist, Buy (both
vendors) and Sell, "in <condition>" with a stepper per finish (minus removes the newest
copy of that finish), Pick, the printing's copies, its price history, Want and "Card page".

## Picks

The count, the total, one row per pick with its price, remove, Copy (one line per pick,
`1 <name> (<SET>) <number>`) and Clear all. Kept in the browser until removed.

## The address

`#set=…&product=…&seed=…&surprise=…&revealed=…` reopens the pack with the same cards
face up. The same names are read from the query string, with `pick=` (card indices to
pick); the page then writes them after the `#` and drops them from the query.
