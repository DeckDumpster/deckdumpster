# Set value (`/set-value`) — Test Plan

Source: `tests/ui/ux-descriptions/set-value.md`

The page's figures, terms, splits, bins, list and phone layout are proven against known rows
in `tests/test_set_value_page.py`. The scenarios here walk the same page over a real instance
and the fixture's prices.

| Scenario | Proves |
|---|---|
| `set_value_initial_state` | Title, the two switches, the empty state and its action; no results yet. |
| `set_value_select_set_and_analyze` | Choosing a set shows totals, chart and list with nothing else pressed. |
| `set_value_remove_set_pill` | Two sets split by set; removing one takes its printings out; removing both brings the empty state back. |
| `set_value_filter_card_type_and_owned` | `is:special` and `is:owned` narrow together, and clearing restores the count. |
| `set_value_filter_rarity` | A rarity term lowers the count, and clearing restores it. |
| `set_value_split_by_rarity` | Splitting by rarity redraws the chart with four series. |
| `set_value_summary_stats` | Printings, priced, median, four tier shares and the two values over the fixture. |
