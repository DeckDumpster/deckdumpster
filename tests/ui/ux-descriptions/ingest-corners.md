# Add by corners UX Description

**URL:** `/ingest-corners`
**Source:** `mtg_collector/static/ingest_corners.html`
**Title:** deckdumpster — add by corners

## 1. Purpose

Add cards by photographing their bottom-left corners, fanned in a row. Claude Vision reads the
set, number and rarity of each; the person checks the cards, fixes what is wrong, chooses where
they go and adds them. A session is one batch.

## 2. Layout

The design system's site header and page header ("Add by corners", "New session", a menu with
Add photos, Review and Batches), then two panels: capture on the left, results on the right. Below
900px they stack. Below 600px the camera comes first, each card takes two lines, and the commit
bar is fixed at the bottom; the menu also holds New session and, with cards, Discard.

## 3. Capture panel

- **Before a photo:** a drop zone with "Use camera" ("Open camera" on a phone) and "Choose photo…",
  and a line on how to fan the cards.
- **Camera open:** the live view, "N captured", "Capture" and "Close camera". It stays open through
  the reading. Space or Enter captures. A device with no live camera opens its camera app.
- **After a photo:** the photo, "Reading" or "Read", and "Next photo" and "Choose…".
- **This session:** one line per commit (count, where, time) and "Open the batch".

## 4. Results panel

- **Before a reading:** one line saying the cards show here. While reading, "Reading the corners…".
- **Notes:** errors (the server's own words, each dismissable); a Jumpstart face card's theme, and
  whether its deck was chosen or made; one note per corner read but not found, with "Find it…" and
  "Dismiss"; one note for the corners read without a set or number, with "Add by hand…" and
  "Dismiss".
- **Cards read:** art, name, set and number, rarity, "Wrong card?", Non-foil/Foil, condition
  (NM, LP, MP, HP, DMG) and remove. "All: Finish ▾ / Condition ▾" changes every card. A fixed or
  hand-added card is marked ✎. A card a commit refused is highlighted.
- **Commit:** "Put them in" (Collection only, a deck, binder, box or cube, or "+ New deck…" with name and
  format), a chosen deck's zone (Main, Side, Commander), "Discard" and "Add N cards".

## 5. Finding a printing

"Wrong card?", "Find it…" and "Add by hand…" open one search sheet over the catalogue, by card
name or set and number (`FIN 182`). A fixed card keeps its place, finish and condition.

## 6. API

| Endpoint | When |
|---|---|
| `GET /api/decks`, `/api/binders`, `/api/boxes`, `/api/cubes` | Page load, and after a deck is made |
| `POST /api/corners/detect` | Each photo (`cards`, `unresolved`, `errors`, `jumpstart`, `image_key`) |
| `POST /api/ingest2/search-card` | The search sheet |
| `GET /api/decks/by-origin`, `POST /api/decks` | A Jumpstart face card; a new deck |
| `POST /api/corners/commit` | "Add N cards"; a refusal carries `card_index` |

Reading a photo needs `ANTHROPIC_API_KEY` (in multi-tenant mode, the person's own key). Without
it the page shows the server's refusal.
