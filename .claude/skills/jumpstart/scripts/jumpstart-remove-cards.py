#!/usr/bin/env python3
"""Remove cards from a Jumpstart idea deck by name.

Usage:
    uv run python .claude/skills/jumpstart/scripts/jumpstart-remove-cards.py \
        --deck 22 "Cobra Trap" "Savage Thallid" "Ice Cream Kitty"
"""

import argparse
import sys

from mtg_collector.skill_client import call


def main():

    parser = argparse.ArgumentParser(
        description="Remove cards from a hypothetical Jumpstart deck"
    )
    parser.add_argument("cards", nargs="+", help="Card names to remove")
    parser.add_argument("--deck", required=True, type=int, help="Deck ID")
    args = parser.parse_args(sys.argv[1:])

    # Planned cards by name, to their printing_ids
    lines = call("get_deck", id=args.deck)["lines"]
    name_to_pid = {line["name"]: line["printing_id"] for line in lines}

    removed = [name for name in args.cards if name in name_to_pid]
    not_found = [name for name in args.cards if name not in name_to_pid]
    if removed:
        lines = call("remove_planned_cards", id=args.deck,
                     printing_ids=[name_to_pid[name] for name in removed])["lines"]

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
