#!/usr/bin/env python3
"""Search owned cards for a commander deck with the site's search syntax.

Usage:
  commander-search.py <deck_id> "<query>"
  commander-search.py --syntax

Examples:
  commander-search.py 62 'o:"destroy target" mv<=3'
  commander-search.py 62 't:creature o:enters mv<=3'
  commander-search.py 62 'lightning'
  commander-search.py 62 'o:"draw%card" mv<=4'
  commander-search.py --syntax

In o: and t:, % stands for any run of characters.

Cards the deck holds (by card) are left out. Only cards within the commander's
color identity are shown, one printing per card (basics exempt), at most 50.
EDHREC inclusion rate is shown when data exists for this commander.
"""
import sys

from mtg_collector.services.deck_builder import DeckBuilderService, RoleClassifier
from mtg_collector.skill_client import call, call_each, search

argv = sys.argv

if len(argv) < 2:
    print(__doc__)
    sys.exit(1)

if argv[1] == "--syntax":
    for term in call("query_help")["terms"]:
        print(f"  {term['canonical']:<18} {', '.join(term['aliases']):<28} {term['help']}")
    sys.exit(0)

if len(argv) < 3:
    print("Usage: commander-search.py <deck_id> \"<query>\"")
    sys.exit(1)

deck_id = int(argv[1])
query = argv[2]

context = call("get_commander_deck", id=deck_id)
narrowed = f"status:owned ({query}) order:cmc"
# A colourless commander takes only colourless cards, which "id<=c" does not say.
colors = "".join(context["color_identity"]).lower()
narrowed += f" id<={colors}" if colors else " id=c"

held = set(context["held_oracle_ids"])
results, seen = [], set()
for row in search(narrowed):
    basic = row["name"] in DeckBuilderService.BASIC_LAND_NAMES
    if not basic and (row["oracle_id"] in held or row["oracle_id"] in seen):
        continue
    seen.add(row["oracle_id"])
    results.append(row)
    if len(results) >= 50:
        break

if not results:
    print(f"No cards found matching: {query}")
    sys.exit(0)

classifier = RoleClassifier()
details = call_each("get_card", [{"printing_id": row["printing_id"]} for row in results])

print(f"Found {len(results)} candidates:\n")
for card, detail in zip(results, details, strict=True):
    copies = [c for c in detail["copies"]
              if c["status"] == "owned" and c["finish"] == card["finish"]]
    # A free copy first: a placed one cannot be added.
    copy = min(copies, key=lambda c: (
        any(c[k] is not None for k in ("deck_id", "binder_id", "box_id", "cube_id")), c["copy_id"]))
    rarity = (card.get("rarity") or "?")[0].upper()
    cmc = int(card.get("cmc") or 0)
    roles_str = ", ".join(classifier.classify(card))
    edhrec = context["edhrec"].get(card["oracle_id"])
    edhrec_str = ""
    if edhrec and edhrec.get("inclusion_rate"):
        edhrec_str = f" [EDHREC {edhrec['inclusion_rate']:.0%}]"

    # Special treatment indicators
    treatments = []
    frame_effects = card.get("frame_effects") or ""
    if "extendedart" in frame_effects:
        treatments.append("Extended Art")
    if "showcase" in frame_effects:
        treatments.append("Showcase")
    border = card.get("border_color") or ""
    if border == "borderless":
        treatments.append("Borderless")
    if card.get("full_art"):
        treatments.append("Full Art")
    treat_str = f" [{', '.join(treatments)}]" if treatments else ""

    print(f"  [{rarity}] {card['name']} (CMC {cmc}) — {card.get('set_code', '').upper()}/{card.get('collector_number', '')}")
    print(f"      Type: {card.get('type_line', '?')}")
    print(f"      Role hints: {roles_str}{edhrec_str}{treat_str}")
    print(f"      collection_id: {copy['copy_id']}")
    oracle = card.get("oracle_text") or ""
    if oracle:
        print(f"      Text: {oracle}")
    print()
