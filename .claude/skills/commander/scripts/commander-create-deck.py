#!/usr/bin/env python3
"""Create a new commander deck.

Usage: uv run python .claude/skills/commander/scripts/commander-create-deck.py "<commander name query>"

Searches the collection for legendary creatures matching the query,
then creates an idea commander deck for the best match.
If multiple matches, prints all and exits — re-run with a more specific query.
"""
import sys

from mtg_collector.skill_client import call

query = sys.argv[1] if len(sys.argv) > 1 else ""
if not query:
    print("Usage: commander-create-deck.py <commander name query>")
    sys.exit(1)

# Search for commanders
matches = call("find_commanders", q=query)["commanders"]
if not matches:
    print(f"No legendary creatures found matching '{query}' in your collection.")
    sys.exit(1)

if len(matches) > 1:
    print(f"Multiple commanders match '{query}':")
    for m in matches:
        ci = m.get("color_identity") or "[]"
        print(f"  {m['name']} ({m.get('mana_cost', '')}) — Color Identity: {ci}")
        print(f"    oracle_id: {m['oracle_id']}")
    print("\nRe-run with a more specific query or use oracle_id directly.")
    sys.exit(0)

match = matches[0]
result = call("create_commander_deck", commander_oracle_id=match["oracle_id"])
deck_name = result["name"]
deck_id = result["deck_id"]
ci = result["color_identity"]

print(f"Created deck: {deck_name}")
print(f"  Deck ID: {deck_id}")
print(f"  Color Identity: {ci}")
print("  Format: Commander (idea)")
