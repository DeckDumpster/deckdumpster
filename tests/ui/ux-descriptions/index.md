# Homepage (`/`) -- index.html

## Page Purpose

The signed-in person's collection at a glance, and the way into every section. Built on the
design system (`tokens.css`, `components.css`, the shared site header); it has no page header
and no filter. The theme follows the header's ⚙ sheet.

## Layout, top to bottom

- **Value** (`#value`, labelled by `#value-label` with the price it is), the change over 30 days
  (`#change`) and one line (`#spark`) that reads any day under a pointer or a finger. With Card
  Kingdom the first price source, the headline is buylist and the line and change are retail
  (`#series-label`).
- **Counts** (`#counts`): cards, in decks and cubes, free, decks, sets begun and finished.
- **Orders awaiting delivery** (`#callout`), only when there are some; "See them" opens
  `/orders?status=pending`.
- **Links** (`a.lk`), each with a figure where there is one and a line:
  - Collection: Cards, Decks, Deck builder, Cubes, Binders, Boxes, Sealed, Orders, Batches
  - Add cards: Photos (`/upload`, with "N reading" while photos wait or process), Recent photos,
    Corners, By number, Import an order, Import a card list
  - Analysis: Open a pack, Booster sheets, Sets, Set value
- **Recent batches** (`#recent`): the five newest, then "All N batches".
- **Settings**: Card images (`#image-display`: Crop, Whole card) and Prices from
  (`#price-sources`: TCGplayer, Card Kingdom, each on its own). A save shows a "Saved" toast.

## Below 600px

Links go two a row without their lines; the header's nav folds into Menu.
