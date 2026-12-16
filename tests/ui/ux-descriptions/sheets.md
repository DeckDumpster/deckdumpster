# Boosters page, Sheets tab: UX description

Source: `mtg_collector/static/boosters.html`
Routes: `/sheets` (opens this tab), `/crack?k=sheets`

## Purpose

What a booster product is made of: its variants, its sheets and the odds of each card.
The set field, product buttons and tabs are those of the Open a pack tab
(see [crack.md](crack.md)).

## Content

- Before a set is chosen: "No booster sheets yet." with a "Choose a set" button.
- **Variants** (`.sec[data-variants]`, open): each variant's number, chance and contents
  as pills (`.vpill`, `.vpill.foil` for a foil sheet).
- One folded section per sheet (`.sec[data-sheet]`): name, card count, a Foil badge, and
  the variants that use it. Opening it reads that sheet's cards, once per product.
- An open sheet groups its cards by set, rarity and weight, the main set first, rarer and
  heavier first: "Mythic: 1/121 each (0.83%) · 15 cards".
- Each card is the same tile as in a pack, with its pull rate and no "i" button: a tap on
  the art opens the card sheet. Cards a row is one more than on the Open a pack tab.

Choosing another product reads its sheets and replaces those on screen when they arrive.

## The address

`/sheets#set=…&product=…`. `open=<sheet,…>` (query or hash) opens those sheets.
