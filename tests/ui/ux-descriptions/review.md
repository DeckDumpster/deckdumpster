# Review Page UX Description

**URL:** `/recent` (also `/process` and `/disambiguate`)
**Source:** `mtg_collector/static/review.html`, `review.js`
**Title:** "deckdumpster — review"

## Purpose

Every photo not yet in the collection, listed by what it needs, and for each card read
the printing to file it as. Recognition's pick is a suggestion: nothing is filed until a
person confirms it.

## Layout

- Header: title, counts, Add photos, "File N cards…", and ⋯ (Add photos, Add by corners,
  Batches, recognition cost). On a phone ⋯ also holds File.
- Queue (left; a previous/next bar below 900px), newest photo first: To review, Ready to
  file, Skipped, Recognising, Failed.
- Open item: the crop (opens the whole photo), the name read and how sure, candidates most
  likely first (one price each; the thumbnail compares with the photo), finish, one search
  field (a name, or a set and number), Skip and Confirm, and the photo's ⋯ (trace, whole
  photo, Read it again, Delete).

## States

| Photo | Section | Offered |
|---|---|---|
| Picked by recognition | To review | candidates with the pick chosen, finish, search, Confirm, Skip |
| Read, no printing matched | To review | search, Skip |
| Confirmed by a person | Ready to file | the same, "Save change" |
| Already ingested | Ready to file | no candidates or search |
| Skipped | Skipped | Unskip |
| Being read | Recognising | the ⋯ menu only |
| Recognition off (no API key) | Recognising | search |
| No card found, or reading failed | Failed | search, Read it again, Delete, Skip |

## Keys

1–9 pick, F finish, Z compare, Enter confirm, S skip, J/K next and previous. None act
while typing in a field.
