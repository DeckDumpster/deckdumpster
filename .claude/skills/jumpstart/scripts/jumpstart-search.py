#!/usr/bin/env python3
"""Search owned cards with the site's search syntax.

Usage:
  jumpstart-search.py "<query>"
  jumpstart-search.py --syntax

Examples:
  jumpstart-search.py 't:elf c=g'
  jumpstart-search.py 'o:"create%token" mv<=3'
  jumpstart-search.py '(r:rare or r:mythic) mv<=5'

In o: and t:, % stands for any run of characters. Results are one per card,
at most 50, each shown at the lowest rarity of any printing of the card.
"""
import sys

from mtg_collector.skill_client import call, search


def count_effects(oracle_text):
    """Count distinct effect types in oracle text as a quality signal."""
    if not oracle_text:
        return 0, []
    text = oracle_text.lower()
    effects = []
    if any(k in text for k in ["draw a card", "draw cards", "draws a card"]):
        effects.append("draw")
    if any(k in text for k in ["gain", "life"]) and "life" in text:
        effects.append("lifegain")
    if any(k in text for k in ["destroy", "exile target", "deals", "damage to"]):
        effects.append("removal")
    if any(k in text for k in ["+1/+1 counter", "gets +", "get +"]):
        effects.append("pump")
    if any(k in text for k in ["create", "token"]) and "token" in text:
        effects.append("tokens")
    if any(k in text for k in ["flying", "vigilance", "lifelink", "first strike",
                                 "deathtouch", "trample", "haste", "reach",
                                 "hexproof", "indestructible", "menace"]):
        effects.append("keywords")
    if any(k in text for k in ["whenever", "when", "at the beginning"]):
        effects.append("trigger")
    if any(k in text for k in ["search your library"]):
        effects.append("tutor")
    if any(k in text for k in ["return", "from your graveyard"]) and "graveyard" in text:
        effects.append("recursion")
    return len(effects), effects


argv = sys.argv

if len(argv) < 2:
    print(__doc__)
    sys.exit(1)

if argv[1] == "--syntax":
    for term in call("query_help")["terms"]:
        print(f"  {term['canonical']:<18} {', '.join(term['aliases']):<28} {term['help']}")
    sys.exit(0)

query = argv[1]

results, seen = [], set()
for row in search(f"status:owned ({query}) order:cmc"):
    if row["oracle_id"] in seen:
        continue
    seen.add(row["oracle_id"])
    results.append(row)
    if len(results) >= 50:
        break

if not results:
    print(f"No cards found matching: {query}")
    sys.exit(0)

print(f"Found {len(results)} candidates:\n")
for card in results:
    rarity = (card.get("min_rarity") or "?")[0].upper()
    cmc = int(card.get("cmc") or 0)
    name = card.get("name", "?")
    set_code = card.get("set_code", "").upper()
    cn = card.get("collector_number", "")
    type_line = card.get("type_line") or ""
    oracle_text = card.get("oracle_text") or ""

    signals = []
    effect_count, effect_list = count_effects(oracle_text)
    if effect_count >= 2:
        signals.append(f"{effect_count} effects({','.join(effect_list)})")
    signal_str = f"  [{', '.join(signals)}]" if signals else ""

    print(f"  [{rarity}] CMC {cmc}  {name:40s} {set_code}/{cn}{signal_str}")
    print(f"      Type: {type_line}")
    if oracle_text:
        text = oracle_text.replace("\n", " | ")
        if len(text) > 120:
            text = text[:117] + "..."
        print(f"      Text: {text}")
    print()

if len(results) >= 50:
    print("--- Results capped at 50. Add filters to narrow: ---")
    example = f"jumpstart-search.py '({query}) mv<=3'"
    print(f"uv run python .claude/skills/jumpstart/scripts/{example}")
