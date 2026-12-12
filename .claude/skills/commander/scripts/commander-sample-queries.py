#!/usr/bin/env python3
"""Print sample search queries for commander-search.py, by deck building category.

Usage:
  commander-sample-queries.py --<category>
  commander-sample-queries.py --list

Categories match template roles (ramp, card-advantage, targeted-disruption,
mass-disruption, lands) and common commander sub-plan themes (sacrifice,
reanimation, tokens, counters, discard, etb, voltron, aristocrats, tribal).

Examples:
  commander-sample-queries.py --ramp
  commander-sample-queries.py --sacrifice
  commander-sample-queries.py --list
"""
import shlex
import sys

CATEGORIES = {
    # --- Template roles ---
    "ramp": {
        "description": "Mana acceleration: rocks, dorks, land tutors, rituals",
        "queries": [
            # Mana rocks + dorks (Sol Ring, signets, Llanowar Elves, Birds of Paradise)
            ("Mana rocks and dorks",
             '(t:artifact or t:creature) o:"{T}:%Add" mv<=4'),
            # Land ramp + rituals + burst mana
            ("Land ramp and rituals",
             '(o:"search your library for%land%onto the battlefield" or (o:"Add {%{%{" -t:land mv<=2)) mv<=4'),
            # Cost reducers (Urza's Incubator, Herald's Horn) — narrowed to "you cast"
            ("Cost reducers",
             'o:"you cast cost%less" mv<=4'),
            # Treasure generators + sacrifice for mana (Dockside, Smothering Tithe, Ashnod's Altar)
            ("Treasure and sacrifice-for-mana",
             '(o:"create%Treasure" or o:"Sacrifice a %:%Add") mv<=4'),
        ],
    },
    "card-advantage": {
        "description": "Draw, selection, recursion, impulse draw",
        "queries": [
            # Draw spells, enchantments, cantrips (Sign in Blood, Phyrexian Arena, Opt)
            ("Draw spells and engines",
             'o:"draw%card" (t:sorcery or t:instant or t:enchantment) mv<=4'),
            # Creatures that draw (Beast Whisperer, Toski, Midnight Reaper)
            ("Creatures that draw",
             't:creature o:"draw%card" mv<=5'),
            # Impulse draw + looting + equipment draw
            ("Impulse draw, looting, equipment draw",
             '(o:"exile%top" o:"you may play") or (o:draw o:discard mv<=3) or (t:equipment o:draw)'),
            # Surveil / scry
            ("Surveil and scry",
             'o:surveil mv<=3'),
        ],
    },
    "targeted-disruption": {
        "description": "Single-target removal, exile, bounce, counters",
        "queries": [
            # Creature removal — destroy, exile, edict (StP, Go for the Throat, Diabolic Edict)
            ("Creature removal (destroy, exile, edict)",
             '(o:"destroy target%creature" or o:"exile target%creature" or o:"sacrifices a creature") mv<=4'),
            # Flexible removal + artifact/enchantment removal (Chaos Warp, Beast Within, Naturalize)
            ("Permanent removal (any type)",
             '(o:"destroy target permanent" or o:"exile target%permanent" or o:"destroy target%artifact" or o:"destroy target%enchantment") mv<=4'),
            # Burn removal — exclude lands (Lightning Bolt)
            ("Burn (damage to target)",
             'o:"deals%damage to%target" -t:land mv<=3'),
            # Counterspells + bounce
            ("Counterspells and bounce",
             '(o:"counter target spell" or o:"return target%to%owner%hand") mv<=3'),
        ],
    },
    "mass-disruption": {
        "description": "Board wipes, mass bounce, mass exile",
        "queries": [
            # Destroy/exile all creatures + damage-based wipes (Wrath, Damnation, Blasphemous Act)
            ("Board wipes (destroy, exile, damage)",
             '(o:"destroy all creature" or o:"damage to each creature" or o:"exile all creature") mv<=9'),
            # -X/-X wipes + overload wipes (Toxic Deluge, Cyclonic Rift)
            ("Mass -X/-X and overload wipes",
             'o:"all creatures get -" or o:"each creature gets -" or (o:Overload (o:destroy or o:return))'),
            # Sacrifice-based wipes (Grave Pact, Dictate of Erebos)
            ("Opponents sacrifice when yours die",
             'o:"creature you control dies" o:"sacrifices a creature"'),
        ],
    },
    "lands": {
        "description": "Mana base: duals, utility lands, fetches",
        "queries": [
            # Dual lands + fetch lands (all nonbasic color-fixing)
            ("Duals and fetches",
             't:land ((o:"Add {" o:"or%{") or o:"Sacrifice this land%Search")'),
            # Utility lands (non-mana abilities, long oracle text to exclude simple duals)
            ("Utility lands",
             't:land mv=0 o:"{T}" -o:"as this land enters, you may pay" -o:"search your library"'),
        ],
    },

    # --- Common sub-plan themes ---
    "sacrifice": {
        "description": "Sacrifice outlets, payoffs, and fodder",
        "queries": [
            # Free sacrifice outlets (Viscera Seer, Carrion Feeder)
            ("Free sacrifice outlets",
             'o:"Sacrifice a creature:" mv<=3'),
            # Death payoffs (Blood Artist, Zulaport Cutthroat)
            ("Death triggers (when creature dies)",
             'o:"creature%dies" o:"each opponent" mv<=4'),
            # Opponents sacrifice (Grave Pact, Dictate of Erebos)
            ("Force opponents to sacrifice",
             'o:"each opponent sacrifices"'),
            # Sacrifice fodder that replaces itself
            ("Dies → create token",
             'o:"When%dies%create%token" mv<=3'),
            # Recursive creatures (Bloodghast, Reassembling Skeleton)
            ("Recursive creatures (return from graveyard)",
             't:creature o:"return%from your graveyard to the battlefield" mv<=3'),
        ],
    },
    "reanimation": {
        "description": "Return creatures from graveyard to battlefield or hand",
        "queries": [
            # Reanimate to battlefield (Animate Dead, Reanimate, Victimize)
            ("Reanimate to battlefield",
             'o:"return target creature%from%graveyard to the battlefield"'),
            # Reanimate to battlefield (put onto)
            ("Put creature from graveyard onto battlefield",
             'o:"creature card from%graveyard%onto the battlefield"'),
            # Aura-based reanimation (Animate Dead, Dance of the Dead, Necromancy)
            ("Aura reanimation (enchant creature in graveyard)",
             'o:"enchant creature card in a graveyard"'),
            # Mass reanimation (Living Death, Rise of the Dark Realms)
            ("Mass reanimation",
             'o:"return all creature%from%graveyard" or o:"each%creature card%graveyard%battlefield"'),
            # Return to hand (Disentomb, Cadaver Imp)
            ("Return creature to hand",
             'o:"return target creature card from your graveyard to your hand"'),
            # Self-recurring creatures
            ("Self-recurring creatures",
             't:creature o:"Return%from your graveyard" o:"to the battlefield"'),
            # Graveyard filling (Buried Alive, Entomb)
            ("Graveyard fillers (tutor to graveyard)",
             'o:"search your library%put%into%graveyard"'),
        ],
    },
    "tokens": {
        "description": "Token generators, doublers, and anthem effects",
        "queries": [
            # Token generators (repeatable)
            ("Repeatable token generation",
             'o:"create%token" o:"beginning of" mv<=5'),
            # Token doublers (Anointed Procession, Parallel Lives)
            ("Token doublers",
             'o:"create%twice that many" or o:"creates twice"'),
            # Mass token generation
            ("Mass token generation",
             'o:"create%token" t:sorcery mv<=5'),
            # Anthems (pump all your creatures)
            ("Anthem effects (+X/+X to all)",
             'o:"creatures you control get +"'),
            # Populate / copy tokens
            ("Copy or populate tokens",
             'o:Populate or o:"create a token that%s a copy"'),
        ],
    },
    "counters": {
        "description": "+1/+1 counters, counter synergy, proliferate",
        "queries": [
            # +1/+1 counter placement
            ("Put +1/+1 counters",
             'o:"put%+1/+1 counter" mv<=4'),
            # Enters with counters
            ("Enters with +1/+1 counters",
             'o:"enters%with%+1/+1 counter" mv<=4'),
            # Counter doubling (Doubling Season, Hardened Scales)
            ("Counter doublers / extra counters",
             'o:"additional +1/+1 counter" or o:"twice that many%counter"'),
            # Proliferate
            ("Proliferate",
             'o:proliferate'),
            # Counter payoffs (when counters are placed)
            ("Counter payoffs",
             'o:"whenever%+1/+1 counter" mv<=5'),
            # Counter manipulation (The Ozolith, moving/preserving counters)
            ("Counter manipulation (move, preserve)",
             'o:"move%counter" o:"counter%on"'),
        ],
    },
    "discard": {
        "description": "Discard enablers, madness, graveyard value",
        "queries": [
            # Discard enablers (your own hand)
            ("Discard enablers (you discard)",
             'o:"discard a card" -o:"opponent%discard" mv<=3'),
            # Madness cards (cast from discard)
            ("Madness cards",
             'o:Madness'),
            # Discard payoffs (when you discard)
            ("Discard payoffs (whenever you discard)",
             'o:"whenever you discard" or o:"whenever%player%discards"'),
            # Make opponents discard
            ("Force opponent discard",
             'o:"opponent%discard" mv<=4'),
            # Graveyard value (cards that want to be in graveyard)
            ("Cards with graveyard value (flashback, unearth, escape)",
             'o:Flashback or o:Unearth or o:Escape'),
        ],
    },
    "etb": {
        "description": "Enter-the-battlefield triggers and blink/flicker",
        "queries": [
            # ETB creatures (when enters)
            ("ETB creatures (MV 3 or less)",
             't:creature o:"When%enters" mv<=3'),
            # ETB creatures (higher CMC, bigger effects)
            ("ETB creatures (MV 4-6)",
             't:creature o:"When%enters" mv>=4 mv<=6'),
            # Blink / flicker (Conjurer's Closet, Thassa)
            ("Blink / flicker effects",
             'o:"exile%then return%to the battlefield" or o:"exile%return%under%control"'),
            # Panharmonicon effects
            ("ETB doublers",
             'o:"entering%causes a triggered ability%trigger%additional time" or o:"enter%trigger%additional"'),
        ],
    },
    "voltron": {
        "description": "Equipment, auras, and commander damage support",
        "queries": [
            # Equipment
            ("Equipment (CMC 3 or less)",
             't:equipment mv<=3'),
            # Powerful equipment
            ("Equipment (power boosting)",
             't:equipment o:"+%/+"'),
            # Auras that boost
            ("Auras (power boosting)",
             't:aura o:"+%/+" o:"Enchant creature"'),
            # Protection / evasion
            ("Evasion (unblockable, trample, flying)",
             'o:"can\'t be blocked" or (o:"Enchant creature" o:flying)'),
            # Equipment tutors
            ("Equipment/aura tutors",
             'o:"search your library for%Equipment" or o:"search your library for%Aura"'),
        ],
    },
    "tribal": {
        "description": "Tribal synergies (use with type filter)",
        "queries": [
            # Lord effects (other X get +1/+1)
            ("Lords (+1/+1 to creature type)",
             'o:"you control get +" t:creature'),
            # Tribal cost reduction
            ("Tribal cost reduction",
             'o:"cost%less to cast" t:creature'),
            # Tribal card draw
            ("Tribal card draw",
             'o:"Whenever%you control enters%draw" or o:"Whenever you cast a%spell%draw"'),
            # Changelings (all creature types)
            ("Changelings",
             'o:Changeling t:creature'),
        ],
    },
}

# --- Main ---
if len(sys.argv) < 2:
    print(__doc__)
    sys.exit(1)

arg = sys.argv[1].lstrip("-").lower()

if arg == "list":
    print("Available categories:\n")
    for name, info in CATEGORIES.items():
        print(f"  --{name:<25} {info['description']}")
    sys.exit(0)

if arg not in CATEGORIES:
    print(f"Unknown category: {arg}")
    print("Run with --list to see available categories.")
    sys.exit(1)

cat = CATEGORIES[arg]
print(f"=== {arg.replace('-', ' ').title()} ===")
print(f"{cat['description']}\n")

for label, query in cat["queries"]:
    print(f"  {label}:")
    print(f"    {shlex.quote(query)}\n")
