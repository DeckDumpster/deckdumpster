# Set value — UX Description

## Page Purpose

`/set-value` compares the printings of one or more sets by price. Picking a set shows its
totals, a price histogram and the dearest printings at once; changing the sets, the price
source or the finish reads again by itself. One search box narrows everything. The design is
`docs/design/system/set-value.html` on `design/system`.

## Layout, top to bottom

| Part | Selector | Behaviour |
|---|---|---|
| Site header | `.site` | The shared header; Sets is current. |
| Page header | `#phead` | "Sets /" trail, "Set value", then: number of sets, printings, value owned, value to buy. |
| Set row | `#pick` | A chip per set (`#chips .chip`, ✕ removes it), the field that adds one (`#set-search`), then Price source (`#source`: TCGplayer market, CK buylist) and Finish (`#finish`: Non-foil, Foil). |
| Empty state | `#empty .empty-state` | No set chosen: "No analysis yet." and "Choose sets", which puts the cursor in the set field. |
| Loading | `#loading` | Shown while there are no figures for the chosen source and finish. |
| Search | `#q`, `#tcount` | Terms applied as typed; `?` lists them in a sheet. |
| Totals | `#stats .stat` | Printings (and how many have a price), Median price, the four price tiers as shares of the priced (`.tiers`). |
| Prices panel | `#split`, `#cview`, `#legend`, `#chart`, `#binnote` | Split by None, Set, Rarity, Colour or Owned; Chart or Table; ten price bins. |
| Dearest panel | `#toph`, `#top` | The shared card table (`.trow` rows). Rank, card, set and number, rarity, treatments, copies owned, price. Twenty rows, then "Show all N". |

## Adding a set

Typing a name or code lists up to twelve matching sets with their release year, the exact code
and names that start with the text first, from `GET /api/sets/index` (every cached set).
Enter adds the highlighted one; a click adds any. `/set-value?s=<code>` opens on that set,
and repeated `s` opens on several.

## Search terms

Every term must hold. `is:owned`, `is:unowned` or `-is:owned`, `is:special` (extended-art,
showcase or full-art frame effect, borderless, promo or any promo type), `is:normal`,
`price` with `>=`, `<=`, `>`, `<` or `=` (leaves out unpriced printings), `r:` and `c:`
(several letters mean any of them; `c:` takes `w u b r g` for one colour, `c` colourless,
`m` multicolour), `s:`, and words of a name. Typing clears a chosen bin.

## Figures

Only common, uncommon, rare and mythic printings count. The median of an even count is the
higher of the two middle prices. Value owned is price times copies owned; value to buy is one
of each printing with no copy. A price on a bin's edge falls in the upper bin. The two value
sums in the header show in whole dollars from $100 up; every other price shows in full.

## The chart and a bin

Two or more sets start split by set, one set unsplit; a choice of split is kept. Past eight
series the colours repeat. Hovering a bar shows its counts by series. Choosing a bar, or its
row in the table view, marks the bin and lists only its printings; the totals and chart still
show every bin. The page then says how many it lists, offers "Show every price", and links to
those cards on Scryfall by sets, finish (`usd` or `usd_foil`) and price range. Choosing the
bin again, or typing in the search box, clears it.

## Links

A card's name, or its row, opens `/card/:set/:cn`. Its price opens the card on Scryfall in a new tab.

## Data

| Endpoint | When |
|---|---|
| `GET /api/sets/index` | On page load |
| `POST /api/set-value-data` `{sets, source, price_type}` | On every change of sets, source or finish; only the last request's answer is drawn |

`owned` counts every recorded copy of a printing, as the `get_set_values` tool does.

## Phone

No sideways scroll. A row of the dearest list is the name, one price, and a line with set,
rarity, treatments and copies owned. The table view uses
short series names, and wraps each bin's counts when there are more than seven series.
