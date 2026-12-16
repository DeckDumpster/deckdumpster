# Order Page UX Description

**Source file:** `mtg_collector/static/order_detail.html`
**URL pattern:** `/orders/:id`

## 1. Page Purpose

One order: where it stands (cards coming, overdue or all arrived), what it cost, and every
copy on it. The person receives cards, corrects the order and its copies, adds cards, and
deletes an order that has nothing left on the way.

## 2. Layout and controls

| Element | Selector | What it does |
|---|---|---|
| Header | `.phead` | Crumb "Orders /", seller as title (else "Order #n"), then order number, source, date, card count and standing |
| Receive N | `.phead .actions .btn-primary` | Only while copies are ordered; confirms, then all arrive |
| Edit | `.phead .actions` | "Edit order" sheet: seller, source, order number, date, shipping status, expected delivery, subtotal, shipping, tax, total, notes; only changed fields are saved |
| More | `.phead .actions .btn-icon` | Add a card, Copy the card list, Delete order (on a phone also Receive and Edit) |
| Money line, notes | `#receipt`, `#notes` | Sum paid for the cards and the order's amounts |
| Search | `#q`, `#tcount` | The only filter: names, `is:ordered`, `is:arrived`, `r:`, `s:`, `t:`, `mv=`, `is:foil` |
| Views | `#view button[data-view]` | `table` (List), `compact`, `grid` |
| Group and sort | `#viewmore` | Group by none, standing or rarity; sort by name, price paid, price now, standing |
| Cards | `.trow[data-i]`, `.tile[data-i]` | One row or tile per copy; click opens the card sheet |

## 3. Card sheet

The shared card sheet with an "On this order" section: condition, finish and price paid
(`[data-ed]`, saved as they change), Mark arrived (ordered copies), "Another printing…"
(`[data-act="replace"]`) and "Remove from order…" (`[data-act="remove"]`, confirmed).

## 4. States and refusals

- No cards: "No cards on this order yet." with an Add a card button.
- Search with no match: "No cards match …" with Clear search.
- A refused action shows the server's words in a toast (`.toast`).
- Delete order is disabled, saying why, while any card is still on the way.
