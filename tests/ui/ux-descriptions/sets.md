# Browse Sets — UX Description

Routes: `/sets` (set index) and `/sets/:set_code` (binder grid)
Sources: `mtg_collector/static/sets.html` + `sets.js` + `sets.css`,
`mtg_collector/static/set_browse.html` (self-contained; page script inline)
Served by: `crack_pack_server.py` — the index for `/sets`, `set_browse.html` for
`/sets/:set_code` (the set code is read from the path by the page itself, the way
`/card/:set/:cn` does it). A trailing slash is stripped before dispatch, so `/sets/`
is `/sets` — it is not a request for a set whose code is the empty string (de-y72).

Two pages, one feature, so they are documented together. `/sets` is the across-sets
list; `/sets/:set_code` is the single-set binder the list links into. Neither
filename collides with `sheets.md`, which documents the unrelated `/sheets` booster
sheet explorer.

---

## 1. Page Purpose

**`/sets`** lists every set whose card list is cached locally, grouped by set type in a
fixed order — Expansion, Core, Commander, … — with the sets inside each group newest
release first. A sticky 220 px jump rail down the left names every one of those groups
with its set count and scrolls to it; each group is collapsible, and only the top four
types by curated rank start expanded. Each set is a tile showing its keyrune symbol,
name, code, release date, and up to two completion meters — how much of the base set is
owned, and how much of the whole printing catalogue for that set is owned. It is the
entry point to the binder.

A **Sort** select beside the filter switches that layout for the one question the
grouping cannot answer: "which sets am I close to finishing?". The sets closest to
finished are spread across every set type, so **Completion** dissolves the groups (and
the rail, which has nothing left to jump between) into a single flat grid, drops the
sets nothing is owned from, and runs the rest fullest-first.

**`/sets/:set_code`** lays one set out as a binder page on the design system: every printing in
it, owned or not, with two completion meters, a search box that is the only filter, three views
(Compact, List, Grid), grouping, sorting, a finish pip per printing that adds a copy in a tap,
and buying what is missing.

---

## 2. Navigation

### Into the feature

| Element | Type | Target | Notes |
|---------|------|--------|-------|
| "Browse Sets" nav card | `<a>` | `/sets` | Homepage (`index.html`), Analysis group, immediately after "Explore Sheets". Sub-text: "Every set as a binder grid, with completion" |

### `/sets`

| Element | Type | Target | Notes |
|---------|------|--------|-------|
| "DeckDumpster" (header h1) | `<a>` | `/` | `.site` from `components.js` |
| Collection / Decks / Cubes / Build / Binders / Sealed / Orders / Sets | `<a>` | `/collection`, `/decks`, `/cubes`, `/deck-builder`, `/binders`, `/sealed`, `/orders`, `/sets` | The standard shared header links |
| Set tile | `<a class="set-tile">` | `/sets/{set_code}` | The whole tile is the link — symbol, name, sub-line and meters are all inside the anchor |
| Jump rail row | `<button class="rail-row">` | same page | Expands the group and scrolls to it. Not a link — there is no hash in the URL and nothing to restore |

### `/sets/:set_code`

| From | To |
|---|---|
| Breadcrumb `.crumb a` | `/sets` |
| ⋯ → Set value | `/set-value?s={code}` |
| ⋯ → Open a booster… | `/crack#set={code}` |
| ⋯ → Build a set cube… | `/cubes?set={code}` (New cube opens on that set's rule) |
| Review this pass `#batch-link` | `/batches/{id}` |
| Card modal → Card page | `/card/{set}/{cn}` |

---

## 3. Interactive Elements

### `/sets`

| Element | ID | Type | Description |
|---------|----|------|-------------|
| Set filter | `#set-filter` | `<input type="text">` | Placeholder "Filter by set name or code". `autocomplete="off"`, `spellcheck="false"`. Filters entirely in the browser — it never re-queries the server. Matches a case-insensitive substring of `"{set_name} {set_code}"` |
| Sort | `#sets-sort` | `<select>` | Labelled "Sort". `released` ("Release date", default) / `completion` ("Completion"). Changing it re-renders the body and clears the rail; it never re-queries the server |
| Result count | `#sets-count` | `<span>` | Read-only. `"{N} sets"`, or `"{shown} of {N} sets"` while a filter is active. *N* is the current sort's population — every cached set in Release date, only the owned ones in Completion |
| Group heading | `.set-group-header` | `<h2 role="button" tabindex="0">` | Release date mode only. The collapse control — click, Enter or Space toggles `.open` on the section and flips `aria-expanded`. Holds a rotating caret (a `::before`, so the heading's text still starts with the label), the set-type label, a `.group-count` and a `.group-owned` roll-up, both of which track the filter |
| Group heading (Completion) | `.set-group h2` | `<h2>` | Not interactive — Completion has one section, not one per type. Reads "Owned sets" plus a `.group-count` that tracks the filter |
| Jump rail | `#sets-rail` | `<aside>` | `aria-label="Jump to set type"`. One `.rail-row` button per rendered group, in the same order as the sections. Empty in Completion mode — nothing to jump between |
| Jump rail row | `.rail-row` | `<button>` | `data-set-type` names its group. Carries `.rail-label` and a `.rail-count` that tracks the filter; gains `.is-empty` (dimmed) when the filter left its group with nothing |
| Set tile | `.set-tile` | `<a>` | Navigates to the binder for that set. Hover raises the border to the accent colour |
| No-match empty state | `#sets-no-match` | `<div>` | Hidden unless the filter matches zero sets |

### `/sets/:set_code`

| Element | Selector | Notes |
|---|---|---|
| Buy N missing ▾ | `.actions .btn-primary` | TCGplayer Mass Entry, Card Kingdom (copies the list and opens the builder), Add the N to the wishlist. With nothing missing: `.actions .badge-ok` "Complete" |
| ⋯ | `.actions [aria-label="More"]` | Copy the missing list, Set value, Open a booster…, Build a set cube…; on a phone it holds Buy too |
| Meters | `.meters .progress` | "Set" (absent with no base size) and "All printings"; count printings, unmoved by a search |
| Search | `#q`, count `#tcount` | The only filter: names, `is:have`, `is:need`, `is:want`, `is:foil`, `section:base\|extended\|promo`, `r:`, `t:`, `c:`, `mv=`, `cn:` |
| Cards a row | `#gridsize` | Grid only; on a phone it is in the ⇅ menu (default 3, up to 4) |
| View | `#view [data-view]` | compact, list, grid |
| ⇅ | `#viewmore` | Group by Section (default), Rarity, Have / need, None; Sort by Number, Name, Rarity, Price, Copies; direction |
| Condition | `#cond`, visit line `#visit` | What a pip adds, kept for the visit |
| Tile | `.bt[data-tile]`: `.art`, `[data-pip]` (`.on` when held), `.cn`, `.pr`, `.tr .tag` | `.need` not owned, `.want` wishlisted; a failed add says so in `.pip-error` |
| Card modal | `.cardsheet` | Opened by the art or a list row: the card modal, with a stepper per finish `[data-act="take-<finish>"]`, `[data-act="drop-<finish>"]`, `[data-count]` in `.placebar` |

---

## 4. User Flows

### Flow 1: Find a set

1. User opens `/sets` from the homepage nav. Body shows a spinner and "Loading sets…".
2. `GET /api/sets/index` returns every cached set, newest release first.
3. Tiles render grouped by set type, the groups in `sets.js`'s curated `SET_TYPE_RANK`
   order — Expansion leads whatever was released most recently, and a set type the rank
   has never heard of renders last rather than dropping out. Within a group the sets
   stay newest-first, the order the response arrives in. Count reads `"{N} sets"`.
   Expansion, Core, Commander and Masters are expanded; every other group is collapsed
   to its heading.
4. The jump rail lists the same groups in the same order with their counts. User clicks
   **Token**: the group expands and the page scrolls to it.
5. User types `fin` (or `Final Fantasy`) into the filter. Tiles hide on every keystroke;
   each group heading's count and roll-up update, as does each rail row's count; a group
   that lost every set hides entirely and its rail row dims; a group holding a match
   opens whether it was collapsed or not.
6. Count reads `"{shown} of {N} sets"`. Clearing the filter hands every group back to the
   expanded/collapsed state the user left it in.
7. User clicks a tile and lands on `/sets/{code}`.

### Flow 1b: Find the set nearest to complete

1. From `/sets`, user picks "Completion" in the Sort select.
2. The set-type sections vanish; one `.set-group[data-sort="completion"]` grid replaces
   them, headed "Owned sets" with a count.
3. Only sets with `owned_all > 0` are in it — at prod scale 133 of 993 — ordered by
   `owned_all / total_all` descending, so the fullest set leads.
4. Any filter text stays applied across the switch, and the count's denominator becomes
   the owned population.
5. Picking "Release date" again restores the sections and every set.

### Flow 2: Reconcile a physical binder (the reason the feature exists)

1. Open `/sets/{code}`; search `is:need` to see only the empty pockets.
2. Choose the condition once, then tap a pip per card found. The count, the meters and the
   tile move at once; a refused add is taken back and said on the tile.
3. "Review this pass" opens the one batch the visit's adds joined.

### Flow 3: Inspect a pocket, and step its copies

Tap the art. The card modal shows the printing, your copies, and − n + per finish. − removes
the newest copy of that finish.

### Flow 4: Share or restore a view

The address carries `q`, `view`, `group`, `sort`, `dir` and `cols`, each elided at its default.

---

## 5. Dynamic Behavior

### `/sets` — on page load

- `loadSets()` calls `fetch('/api/sets/index')`. The response is unpaginated and already
  ordered newest-first, so the whole index arrives in one request.
- Rows are grouped into a `Map` keyed on `set_type`, then sorted by `SET_TYPE_RANK`.
- `set_type` is title-cased for display (`draft_innovation` → "Draft Innovation") rather
  than mapped through a hand-kept label table, because the types come straight from
  Scryfall and there are dozens of them.
- `wireControls()` picks the renderer from `#sets-sort`'s value: `renderGroupedMode()` or
  `renderCompletionMode()`. Each renders its own DOM and returns its own filter `apply`
  pass; `wireControls` holds that in one variable, reassigned on every sort change, so the
  filter input's single listener always drives whichever render is current instead of a
  fresh listener stacking on each switch.
- Grouped mode: the rail and the sections are rendered from one group array, so a rail row
  cannot name a section that is not on the page and their counts cannot drift apart. A type
  with no cached sets has no row, because it would jump nowhere; at prod scale all 24
  ranked types are present. Each group carries its own tiles, its own search haystacks and
  its own owned flags, paired by position within the group — there is no page-wide running
  index over the tiles, which is exactly what a collapsed or removed section would break.

### `/sets` — collapsing

- `.open` on the `section.set-group` is the whole mechanism: `.set-grid` is
  `display: none` until then. Collapsing never removes a tile, so the filter still sees,
  hides and counts the tiles inside a collapsed group.
- Default-expanded is the first `DEFAULT_OPEN_RANKS` (4) entries of `SET_TYPE_RANK`:
  Expansion, Core, Commander, Masters — 211 of ~995 sets at prod scale. Reordering the
  rank moves the default with it; there is no second list. Deliberately *not*
  collapse-unless-owned: 13 of 24 MTG set types hold something, and that rule would
  default-expand Token and Promo, over half the catalogue.
- A rail row click expands its group and `scrollIntoView({behavior: 'smooth'})`s to it.
  A row whose group the filter emptied does nothing.
- The rail has no `overflow` of its own. If 24 rows stop fitting a laptop, the accepted
  fix is folding promo/token/memorabilia/minigame into one "Other products" row — not a
  scrollbar.

### `/sets` — the completion sort

- `renderCompletionMode()` clears `#sets-rail` — nothing to jump between — filters to
  `owned_all > 0`, sorts by `owned_all / total_all` descending, and emits one
  `<section class="set-group" data-sort="completion">`.
- Sets nothing is owned from are **dropped from the DOM**, not hidden: they are not sets
  you are close to finishing, and at prod scale the 860 of them would tie for last and
  bury the answer. That filter also makes the division safe — a set cannot own a printing
  it has none of, so `total_all` is at least 1 for every row that survives.
- The sort is stable, so sets tied on percentage (1 / 1 and 100 / 100 are both 100%) keep
  the response's newest-first order among themselves.
- Filtering in this mode is one flat pass (`wireFlatFilter()`) over the single section's
  tiles — no groups, no rail sync, the thing grouped mode's per-group filter exists for.
- A sort change re-renders `#sets-body` and rebuilds the filter's `apply` pass. The input
  and the select live outside `#sets-body` and are wired exactly once by `wireControls`, so
  the filter text survives the switch and no listener is left behind on the grid that was
  replaced.
- No backend change: `owned_all` / `total_all` are already in the `/api/sets/index`
  payload, so there is no second query surface to keep in step.

### `/sets` — filtering

- Search haystacks (`"{name} {code}"`, lowercased) are built once at wire-up, not per
  keystroke.
- Each `input` event runs one pass over the tiles: `tile.hidden` is set, the group's
  visible count and owned roll-up are recomputed, its rail row's count follows, a group
  with zero visible sets sets `hidden` on itself and dims its rail row, and
  `#sets-no-match` un-hides when nothing matched anywhere.
- While a filter is active it, not the user, decides what is open: a group with a match
  opens so the count and the page agree. Clearing the filter restores each group to
  whatever the user last chose, defaulting to the rank cutoff.
- No debounce and no network call — 993 sets at prod scale filter fast enough in the DOM.

### `/sets` — completion meters

- Two per tile: **"Set"** = `owned_base / total_base`, **"All"** = `owned_all / total_all`.
- A meter renders only when its total is `> 0`. `total_base` is null exactly when
  `sets.base_set_size` is — a permanent, legitimate state for a set no source reports a
  boundary for — and `null > 0` is false, so those sets show the All meter alone rather
  than a `0 / 0` bar reading NaN%.
- A meter at or above 100% gets `.complete` on its fill, which swaps the accent colour for
  the success colour.

### `/sets/:set_code`

The page reads the whole set once (`/api/set-browse/:code?limit=1000`, paged if a set is
larger); search, sort and grouping are applied in the page. A pip add is optimistic and posts
`{printing_id, finish, condition, source: "binder", batch}`; the batch's uuid is minted on the
first add, so browsing creates none. The card modal reads `/api/card/by-set-cn`,
`/api/collection/copies` and `/api/price-history` when it opens.

---

## 6. Data Dependencies

### API endpoints called

| Endpoint | Method | Page | When | Returns |
|----------|--------|------|------|---------|
| `/api/sets/index` | GET | `/sets` | Page load | Bare JSON **array**, one object per cached set, newest release first |
| `/api/settings` | GET | `/sets/:set_code` | Page load, before the first grid fetch | `{key: value}` over the whole `settings` table; only `price_sources` is read |
| `/api/set-browse/:set_code` | GET | `/sets/:set_code` | Page load | Page envelope `{rows, total, limit, offset}` plus `set` and the four completion counts when `offset == 0` |
| `/api/collection` | POST | `/sets/:set_code` | A pip click, or the sheet's `+` | `{id, batch_id}` for the created entry, or `{error}` with a non-2xx status. Body carries `condition`; an unrecognised one is a 400 |
| `/api/collection/copies` | GET | `/sets/:set_code` | The sheet's `−`, to name the copy | A bare JSON **array** of copies, ordered `acquired_at DESC` |
| `/api/wishlist/bulk` | POST | `/sets/:set_code` | Add the N to the wishlist | `{added, errors}` |
| `/api/collection/:id?confirm=true` | DELETE | `/sets/:set_code` | The sheet's `−`, once the copy is named | `{ok: true}`, or `{error}` with a non-2xx status |

### `/api/sets/index` row

```json
{
  "set_code": "fin",
  "set_name": "Final Fantasy",
  "set_type": "expansion",
  "released_at": "2025-06-13",
  "digital": 0,
  "base_set_size": 309,
  "total_set_size": 599,
  "owned_base": 118,
  "total_base": 311,
  "owned_all": 140,
  "total_all": 599
}
```

`owned_base` / `total_base` are **null** exactly when `base_set_size` is. `total_base` is
a count of printings at or below the boundary, not the boundary value — `fin` has
`base_set_size = 309` but 311 printings there, because suffixed numbers (`123a`, `123b`)
sit inside the base range.

### `/api/set-browse/:set_code` request parameters

| Param | Default | Accepted |
|-------|---------|----------|
| `limit` | 250 (the page always sends 1000) | 1 … `COLLECTION_LIMIT_MAX` (1000) |
| `offset` | 0 | ≥ 0 |
| `sort` | `number` | `number`, `name`, `rarity`, `price`, `qty` |
| `order` | `asc` | `asc`, `desc` |
| `filter` | `all` | `all`, `have`, `need` |
| `sections` | `base,extended,promo` | comma-separated subset of `base`, `extended`, `promo` |
| `q` | *(none)* | free text; matched as `card.name LIKE %q%` |

Every unrecognised value is a **400 with an explanatory `{error}`**, never a silent clamp
or a fallback to the default — a view that quietly ignored `sort=collector` would hand back
a grid in the wrong order and look broken.

### `/api/set-browse/:set_code` response

Shape, with one illustrative row:

```json
{
  "rows": [
    {
      "printing_id": "…", "set_code": "fin", "collector_number": "6",
      "number_sortable": 600, "section": "base",
      "name": "Ambrosia Whiteheart", "rarity": "uncommon",
      "image_uri": "https://cards.scryfall.io/…", "layout": "normal",
      "mana_cost": "{2}{W}", "type_line": "Legendary Creature — …", "cmc": 3.0,
      "frame_effects": "[\"legendary\"]", "border_color": "black",
      "full_art": false, "promo": false,
      "finishes": ["nonfoil", "foil"],
      "foil_kinds": ["surgefoil"],
      "owned": [{"finish": "nonfoil", "qty": 2}, {"finish": "foil", "qty": 0}],
      "qty": 2,
      "wishlist_id": null, "wishlist_priority": null,
      "tcg_price": "0.35", "ck_price": "0.49",
      "ck_url": "https://www.cardkingdom.com/…"
    }
  ],
  "total": 599, "limit": 1000, "offset": 0,
  "set": {"set_code": "fin", "set_name": "Final Fantasy", "released_at": "2025-06-13",
          "base_set_size": 309, "total_set_size": 599},
  "owned_base": 118, "total_base": 311, "owned_all": 140, "total_all": 599
}
```

Contract points the page relies on:
- **One row per printing, never per copy.** `qty` is the total; `owned` breaks it down per
  finish and includes the finishes with zero copies, because that is the pip row the grid
  draws.
- `set` and the completion counts appear **only when `offset == 0`**, which is why the page
  guards `if (body.set)` before touching the header.
- Prices key on the *printing's* `finishes`, not on a held copy's finish — the pocket this
  view exists to show you is the one you have not filled, and it has no copy to take a
  finish from.

### Data that must exist

- At least one row in `sets` with `cards_fetched_at IS NOT NULL`, or `/sets` renders
  "No sets yet. Run: mtg cache all".
- The requested set must be cached, or the binder 404s. Nothing here falls back to Scryfall.
- `sets.base_set_size` decides the base/extended boundary. It is **stored, never derived**;
  NULL is permanent and legitimate for a set no source reports a size for, and both pages
  hide the base meter rather than render `0 / 0`.
- `printings.number_sortable` provides collector-number order and the base/extended split.
- `latest_prices` supplies `tcg_price` / `ck_price`; `mtgjson_printings` supplies `ck_url`.
  Missing prices render as a bare "SF" / "CK" badge, not an error.
- Card images come from the Scryfall CDN via `printings.image_uri` (external network), but
  every number on both pages is local.

---

## 7. Visual States

### `/sets`

| State | Appearance |
|-------|------------|
| **Loading** | Body is a single `.empty-state` with a spinner and "Loading sets…". `#sets-count` is blank |
| **Loaded (Release date)** | A 220 px sticky `#sets-rail` and, beside it, one `.set-group` per set type — a heading with a caret, count and owned roll-up over a responsive `.set-grid` of `minmax(280px, 1fr)` tiles. `#sets-count` reads `"{N} sets"` |
| **Group collapsed** | Caret points right, `.set-grid` is `display: none`, tiles stay in the DOM. Everything below the top four ranked types starts here |
| **Group expanded** | Caret rotated 90°, grid shown |
| **Rail row** | Label left, count right, dimmed to 35% opacity when the filter left the group with nothing |
| **Narrow (≤700px)** | One column: the rail goes static above the grid and its rows wrap as bordered chips instead of standing 24 tall; tiles go one per row |
| **Completion sort** | `#sets-rail` empty. A single `.set-group[data-sort="completion"]`, headed "Owned sets" with the owned count, holding one `.set-grid` of the same tiles fullest-first. No `[data-set-type]` section is present |
| **Completion, nothing owned** | The grid is replaced by "No owned sets yet." with an "Upload photos" link; `#sets-no-match` stays hidden, because the filter is not what emptied it |
| **Tile** | Keyrune symbol at 2× on the left, spanning both text rows; set name (bold, ellipsised on overflow); sub-line `"{CODE} · {released_at}"`, or `"{CODE} · unreleased"` when `released_at` is null; then the meters across the full tile width |
| **Meter** | 3.2rem label ("Set" / "All"), a 6 px bar filled to the rounded percentage in the accent colour, and a tabular `"{owned} / {total}"` |
| **Meter complete** | Fill switches from accent to the success colour at 100% |
| **No base size** | The "Set" meter is absent entirely; only "All" renders |
| **Filtering** | Non-matching tiles and emptied groups get `hidden`; group counts show the visible number; `#sets-count` reads `"{shown} of {N} sets"` |
| **No match** | Every group hidden and `#sets-no-match` visible: "No matching sets yet." with a "Clear filter" button |
| **Nothing cached** | "No sets yet. Run: mtg cache all"; count reads "0 sets" |
| **Load error** | Body replaced by the server's `error` message, or `"Could not load sets (HTTP {status})"` |

### `/sets/:set_code`

| State | What shows |
|---|---|
| Loading | "Loading…" |
| Unknown or uncached set | the server's error, and "All sets" |
| Nothing matches | "No printings match …" and "Clear search" |
| Nothing missing | "Complete" in place of Buy |
