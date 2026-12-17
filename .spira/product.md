# DeckDumpster: product brief

## Purpose

DeckDumpster is the UI over an API- and MCP-first toolkit for managing a large physical collection of Magic: The Gathering cards. Users, and their agents, manage their cards by adding and removing them using tools that have physical analogues: looking through sets, taking pictures of cards, and even adding them individually while browsing cards they don't own. It includes tools for organizing those cards, for example into decks or cubes, that adapt easily to different physical organization methods they may employ. It helps users understand the value of that collection and its parts. Uniformity across similarly-intentioned pages is important so that users know exactly what to expect even on a new page. Because there is inherently drift between what happens to a physical collection and a digital one, the site always tries to make it easy to reconcile those differences: a card is lost and then found, some cards are ordered but still in the mail, or a card is in a binder instead of a box. The site is human-scale for one user and horizontal across users.

## The seven promises

Each is a sentence of the purpose, stated so a change can be judged against it.

1. **Toolkit first.** Anything a person can do on a page, their agent can do through a tool. A page sits over a tool; it is not the only way in.
2. **Adding and removing have physical analogues.** Looking through a set, photographing cards, and adding one card while browsing cards you don't own.
3. **Organizing follows the physical collection.** Decks, cubes, binders and boxes, however the person stores them.
4. **Value.** The value of the collection and of each of its parts.
5. **Uniformity.** Pages with the same intent behave the same.
6. **Reconciliation.** Wherever a copy is shown, its state and location are shown, and can be corrected in place.
7. **Human-scale and horizontal.** Sized for one person's collection; many people, each with their own, nothing shared between them.

## Rulings

- 2026-12-04, Ryan, on the cube page: "there are multiple existing UXs for listing cards and this builder just ignored them". Applies to every page that lists cards: use the existing one.
- 2026-12-04, Ryan: "i think the cube list should look and feel like the deck page, with the caveat that certain things will scale poorly and those are the things that need care".
- 2026-12-05, statute `law-no-data-lives-in-code`: "In every dumpster, the dataset is the product and no data lives in code."
- 2026-12-06, Ryan: "the CLI is unused--it can't be used because the service is hosted. however, the mtg-cube repo has mcp and api tools that effectively replace the cli".
- 2026-12-06, Ryan, approving the purpose and promises above. With them: Crack-a-pack and Explore sheets belong, as pages for browsing cards you may not own, so they offer to add a card; and a box is modelled, as a container like a binder ("seems reasonable as a tool even if someone opts not to use it").

## Facts a builder needs

- **Data.** One database file per person; a shared file for the card catalogue and prices. Nothing is shared between people.
- **A copy** is one row with a status (owned, ordered, listed, sold, removed, traded, gifted, lost). It is in at most one place, a deck, a cube, a binder or a box, and may belong to one order.
- **Prices** come from MTGJSON (Card Kingdom and TCGplayer) and TCGCSV for sealed, refreshed daily by timers, with each person's collection value history recorded after.
- **Scale.** Collection pages show 250 rows, at most 1,000; an index is tuned for about 121,000 owned copies.
- **How to see it from a branch.** `testenv shots deckdumpster <path>...` serves the site over fixture data and writes an image per path. There is no second way.
