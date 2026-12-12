#!/usr/bin/env python3
"""Remove cards from a Jumpstart idea deck by name.

Usage:
    uv run python .claude/skills/jumpstart/scripts/jumpstart-remove-cards.py \
        --deck 22 "Cobra Trap" "Savage Thallid" "Ice Cream Kitty"
"""

import argparse
import sys

from mtg_collector.skill_client import call, call_each


def main():

    parser = argparse.ArgumentParser(
        description="Remove cards from a hypothetical Jumpstart deck"
    )
    parser.add_argument("cards", nargs="+", help="Card names to remove")
    parser.add_argument("--deck", required=True, type=int, help="Deck ID")
    args = parser.parse_args(sys.argv[1:])

    # get_deck also lists held copies, so a name can carry printings that are not
    # planned: drop every one, and believe what the server says it removed.
    lines = call("get_deck", id=args.deck)["lines"]
    printings = {}
    for line in lines:
        printings.setdefault(line["name"], []).append(line["printing_id"])
    named = [name for name in args.cards if name in printings]
    results = call_each("remove_planned_cards", [
        {"id": args.deck, "printing_ids": printings[name]} for name in named
    ]) if named else []
    removed = [name for name, result in zip(named, results) if result["removed"]]
    not_found = [name for name in args.cards if name not in removed]
    if results:
        lines = results[-1]["lines"]

    if removed:
        print(f"Removed {len(removed)} cards from deck {args.deck}:")
        for name in removed:
            print(f"  - {name}")

    if not_found:
        print(f"\nNot found in deck ({len(not_found)}):")
        for name in not_found:
            print(f"  ? {name}")

    # Show remaining count
    print(f"\nDeck now has {sum(line['qty'] for line in lines)} cards total")


if __name__ == "__main__":
    main()
