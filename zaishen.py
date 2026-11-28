#!/usr/bin/env python3
"""
Guild Wars 1 daily-activity rotation - pure, dependency-free, testable.

This covers every daily on https://wiki.guildwars.com/wiki/Daily_activities: the four Zaishen
Challenge Quests (Mission / Bounty / Combat / Vanquish), Wanted by the Shining Blade, the Vanguard
quest (Lieutenant Langmar), and Nicholas Sandford's daily collection. Each rotates on a fixed cycle
and advances exactly +1 index per day. The active index is:

    index = (ANCHOR[type] + days_since_epoch) % len(CYCLE[type])

where days_since_epoch is the whole number of that activity's own daily periods since EPOCH.

Most activities change at **16:00 UTC** (fixed year-round; GW1 does not observe DST) - a "day" for
them runs from one 16:00 UTC to the next, so a timestamp before 16:00 UTC still belongs to the
*previous* calendar day's set. Nicholas Sandford is the exception: his item changes at **07:00 UTC**,
so his day boundary differs. Each activity therefore carries its own reset hour (see ACTIVITIES), and
the day it falls in is computed with that hour.

EPOCH, ANCHOR and the cycle lists come from the official Guild Wars Wiki. tests/test_zaishen.py
checks them against every dated day in the wiki's current-cycle tables and its Daily activities
table, snapshotted in tests/wiki_rotation.json; `python tests/wiki_rotation.py --check` compares
against the live wiki.

Sources: the per-activity wiki pages and their /cycles subpages.
"""

import json
from collections import namedtuple
from datetime import date, datetime, timedelta, timezone
from functools import cache
from urllib.parse import quote

RESET_HOUR_UTC = 16  # most dailies change at 16:00 UTC (fixed, no DST); Sandford is the exception

# The day beginning 2026-06-23 (at each activity's own reset hour), and the 0-based cycle index
# active on it. Sandford's anchor accounts for his 07:00 boundary (his published cycle started
# 2026-07-01, i.e. EPOCH + 8 days, at index 0 -> anchor = -8 mod 52 = 44).
EPOCH = date(2026, 6, 23)
ANCHOR = {
    "mission": 2,
    "bounty": 17,
    "combat": 12,
    "vanquish": 15,
    "shining_blade": 18,
    "vanguard": 2,
    "sandford": 44,
}

# The ten Guild Wars 1 professions - the optional class shown next to a character name on the roster.
PROFESSIONS = [
    "Warrior",
    "Ranger",
    "Monk",
    "Necromancer",
    "Mesmer",
    "Elementalist",
    "Assassin",
    "Ritualist",
    "Paragon",
    "Dervish",
]

# Every daily activity, in display order. `team` marks the ones players sign up for as a group and
# so get a roster + a button; the rest are informational lines. The Zaishen Challenge Quests plus the
# two other group activities (Wanted by the Shining Blade, the Vanguard quest) are team; Nicholas
# Sandford is a solo item turn-in, so it stays info-only. `reset_hour` is the UTC hour the activity
# flips; `short` is the (compact) button label.
Activity = namedtuple("Activity", "key emoji label reset_hour team short")
ACTIVITIES = [
    Activity("mission", "🗺️", "Zaishen Mission", 16, True, "Mission"),
    Activity("bounty", "🎯", "Zaishen Bounty", 16, True, "Bounty"),
    Activity("combat", "⚔️", "Zaishen Combat", 16, True, "Combat"),
    Activity("vanquish", "💀", "Zaishen Vanquish", 16, True, "Vanquish"),
    Activity("shining_blade", "🗡️", "Wanted by the Shining Blade", 16, True, "Shining Blade"),
    Activity("vanguard", "🛡️", "Vanguard Quest", 16, True, "Vanguard"),
    Activity("sandford", "🎁", "Nicholas Sandford", 7, False, "Sandford"),
]
ACTIVITY_KEYS = [a.key for a in ACTIVITIES]
RESET_HOUR = {a.key: a.reset_hour for a in ACTIVITIES}
TEAM_KEYS = [a.key for a in ACTIVITIES if a.team]  # the sign-up quests, in display order

# The sign-up quests as (key, emoji, label) triples - kept for the signup/roster code, which only
# ever deals with the team quests. Derived from ACTIVITIES so the two never drift.
QUEST_TYPES = [(a.key, a.emoji, a.label) for a in ACTIVITIES if a.team]

# Full ordered rotation lists (verbatim from wiki.guildwars.com). Combat deliberately repeats modes
# within its 28-day cycle - store the full list; never dedupe or use list.index() to find the offset.
CYCLES = {
    "mission": [
        "Augury Rock",
        "Grand Court of Sebelkeh",
        "Ice Caves of Sorrow",
        "Raisu Palace",
        "Gate of Desolation",
        "Thirsty River",
        "Blacktide Den",
        "Against the Charr",
        "Abaddon's Mouth",
        "Nundu Bay",
        "Divinity Coast",
        "Zen Daijun",
        "Pogahn Passage",
        "Tahnnakai Temple",
        "The Great Northern Wall",
        "Dasha Vestibule",
        "The Wilds",
        "Unwaking Waters",
        "Chahbek Village",
        "Aurora Glade",
        "A Time for Heroes",
        "Consulate Docks",
        "Ring of Fire",
        "Nahpui Quarter",
        "The Dragon's Lair",
        "Dzagonur Bastion",
        "D'Alessio Seaboard",
        "Assault on the Stronghold",
        "The Eternal Grove",
        "Sanctum Cay",
        "Rilohn Refuge",
        "Warband of Brothers",
        "Borlis Pass",
        "Imperial Sanctum",
        "Moddok Crevice",
        "Nolani Academy",
        "Destruction's Depths",
        "Venta Cemetery",
        "Fort Ranik",
        "A Gate Too Far",
        "Minister Cho's Estate",
        "Thunderhead Keep",
        "Tihark Orchard",
        "Finding the Bloodstone",
        "Dunes of Despair",
        "Vizunah Square",
        "Jokanur Diggings",
        "Iron Mines of Moladune",
        "Kodonur Crossroads",
        "G.O.L.E.M.",
        "Arborstone",
        "Gates of Kryta",
        "Gate of Madness",
        "The Elusive Golemancer",
        "Riverside Province",
        "Boreas Seabed",
        "Ruins of Morah",
        "Hell's Precipice",
        "Ruins of Surmia",
        "Curse of the Nornbear",
        "Sunjiang District",
        "Elona Reach",
        "Gate of Pain",
        "Blood Washes Blood",
        "Bloodstone Fen",
        "Jennur's Horde",
        "Gyala Hatchery",
        "Abaddon's Gate",
        "The Frost Gate",
    ],
    "bounty": [
        "Droajam, Mage of the Sands",
        "Royen Beastkeeper",
        "Eldritch Ettin",
        "Vengeful Aatxe",
        "Fronis Irontoe",
        "Urgoz",
        "Fenrir",
        "Selvetarm",
        "Mohby Windbeak",
        "Charged Blackness",
        "Rotscale",
        "Zoldark the Unholy",
        "Korshek the Immolated",
        "Myish, Lady of the Lake",
        "Frostmaw the Kinslayer",
        "Kunvie Firewing",
        "Z'him Monns",
        "The Greater Darkness",
        "TPS Regulator Golem",
        "Plague of Destruction",
        "The Darknesses",
        "Admiral Kantoh",
        "Borrguus Blisterbark",
        "Forgewight",
        "Baubao Wavewrath",
        "Joffs the Mitigator",
        "Rragar Maneater",
        "Chung, the Attuned",
        "Lord Jadoth",
        "Nulfastu, Earthbound",
        "The Iron Forgeman",
        "Magmus",
        "Mobrin, Lord of the Marsh",
        "Jarimiya the Unmerciful",
        "Duncan the Black",
        "Quansong Spiritspeak",
        "The Stygian Underlords",
        "Fozzy Yeoryios",
        "The Black Beast of Arrgh",
        "Arachni",
        "The Four Horsemen",
        "Remnant of Antiquities",
        "Arbor Earthcall",
        "Prismatic Ooze",
        "Lord Khobay",
        "Jedeh the Mighty",
        "Ssuns, Blessed of Dwayna",
        "Justiciar Thommis",
        "Harn and Maxine Coldstone",
        "Pywatt the Swift",
        "Fendi Nin",
        "Mungri Magicbox",
        "Priest of Menzies",
        "Ilsundur, Lord of Fire",
        "Kepkhet Marrowfeast",
        "Commander Wahli",
        "Kanaxai",
        "Khabuus",
        "Molotov Rocktail",
        "The Stygian Lords",
        "Dragon Lich",
        "Havok Soulwail",
        "Ghial the Bone Dancer",
        "Murakai, Lady of the Night",
        "Rand Stormweaver",
        "Verata",
    ],
    "combat": [
        "Jade Quarry",
        "Codex Arena",
        "Heroes' Ascent",
        "Guild Versus Guild",
        "Alliance Battles",
        "Heroes' Ascent",
        "Guild Versus Guild",
        "Codex Arena",
        "Fort Aspenwood",
        "Jade Quarry",
        "Random Arena",
        "Codex Arena",
        "Guild Versus Guild",
        "Jade Quarry",
        "Alliance Battles",
        "Heroes' Ascent",
        "Random Arena",
        "Fort Aspenwood",
        "Jade Quarry",
        "Random Arena",
        "Fort Aspenwood",
        "Heroes' Ascent",
        "Alliance Battles",
        "Guild Versus Guild",
        "Codex Arena",
        "Random Arena",
        "Fort Aspenwood",
        "Alliance Battles",
    ],
    "vanquish": [
        "Jaya Bluffs",
        "Holdings of Chokhin",
        "Ice Cliff Chasms",
        "Griffon's Mouth",
        "Kinya Province",
        "Issnur Isles",
        "Jaga Moraine",
        "Ice Floe",
        "Maishang Hills",
        "Jahai Bluffs",
        "Riven Earth",
        "Icedome",
        "Minister Cho's Estate",
        "Mehtani Keys",
        "Sacnoth Valley",
        "Iron Horse Mine",
        "Morostav Trail",
        "Plains of Jarin",
        "Sparkfly Swamp",
        "Kessex Peak",
        "Mourning Veil Falls",
        "The Alkali Pan",
        "Varajar Fells",
        "Lornar's Pass",
        "Pongmei Valley",
        "The Floodplain of Mahnkelon",
        "Verdant Cascades",
        "Majesty's Rest",
        "Raisu Palace",
        "The Hidden City of Ahdashim",
        "Rhea's Crater",
        "Mamnoon Lagoon",
        "Shadow's Passage",
        "The Mirror of Lyss",
        "Saoshang Trail",
        "Nebo Terrace",
        "Shenzun Tunnels",
        "The Ruptured Heart",
        "Salt Flats",
        "North Kryta Province",
        "Silent Surf",
        "The Shattered Ravines",
        "Scoundrel's Rise",
        "Old Ascalon",
        "Sunjiang District",
        "The Sulfurous Wastes",
        "Magus Stones",
        "Perdition Rock",
        "Sunqua Vale",
        "Turai's Procession",
        "Norrhart Domains",
        "Pockmark Flats",
        "Tahnnakai Temple",
        "Vehjin Mines",
        "Poisoned Outcrops",
        "Prophet's Path",
        "The Eternal Grove",
        "Tasca's Demise",
        "Resplendent Makuun",
        "Reed Bog",
        "Unwaking Waters",
        "Stingray Strand",
        "Sunward Marches",
        "Regent Valley",
        "Wajjun Bazaar",
        "Yatendi Canyons",
        "Twin Serpent Lakes",
        "Sage Lands",
        "Xaquang Skyway",
        "Zehlon Reach",
        "Tangle Root",
        "Silverwood",
        "Zen Daijun",
        "The Arid Sea",
        "Nahpui Quarter",
        "Skyward Reach",
        "The Scar",
        "The Black Curtain",
        "Panjiang Peninsula",
        "Snake Dance",
        "Traveler's Vale",
        "The Breach",
        "Lahtenda Bog",
        "Spearhead Peak",
        "Mount Qinkai",
        "Marga Coast",
        "Melandru's Hope",
        "The Falls",
        "Joko's Domain",
        "Vulture Drifts",
        "Wilderness of Bahdza",
        "Talmark Wilderness",
        "Vehtendi Valley",
        "Talus Chute",
        "Mineral Springs",
        "Anvil Rock",
        "Arborstone",
        "Witman's Folly",
        "Arkjok Ward",
        "Ascalon Foothills",
        "Bahdok Caverns",
        "Cursed Lands",
        "Alcazia Tangle",
        "Archipelagos",
        "Eastern Frontier",
        "Dejarin Estate",
        "Watchtower Coast",
        "Arbor Bay",
        "Barbarous Shore",
        "Deldrimor Bowl",
        "Boreas Seabed",
        "Cliffs of Dohjok",
        "Diessa Lowlands",
        "Bukdek Byway",
        "Bjora Marches",
        "Crystal Overlook",
        "Diviner's Ascent",
        "Dalada Uplands",
        "Drazach Thicket",
        "Fahranur, the First City",
        "Dragon's Gullet",
        "Ferndale",
        "Forum Highlands",
        "Dreadnought's Drift",
        "Drakkar Lake",
        "Dry Top",
        "Tears of the Fallen",
        "Gyala Hatchery",
        "Ettin's Back",
        "Gandara, the Moon Fortress",
        "Grothmar Wardowns",
        "Flame Temple Corridor",
        "Haiju Lagoon",
        "Frozen Forest",
        "Garden of Seborhin",
        "Grenth's Footprint",
    ],
    # Wanted by the Shining Blade - the daily Krytan bounty target (21-day cycle).
    "shining_blade": [
        "Insatiable Vakar",
        "Amalek the Unmerciful",
        "Carnak the Hungry",
        "Valis the Rampant",
        "Cerris",
        "Sarnia the Red-Handed",
        "Destor the Truth Seeker",
        "Selenas the Blunt",
        "Justiciar Amilyn",
        "Maximilian the Meticulous",
        "Joh the Hostile",
        "Barthimus the Provident",
        "Calamitous",
        "Greves the Overbearing",
        "Lev the Condemned",
        "Justiciar Marron",
        "Justiciar Kasandra",
        "Vess the Disputant",
        "Justiciar Kimii",
        "Zaln the Jaded",
        "Justiciar Sevaan",
    ],
    # Vanguard quest from Lieutenant Langmar in the Eye of the North (9-day cycle). Stored as the
    # full quest names (the wiki article titles).
    "vanguard": [
        "Vanguard Annihilation: Bandits",
        "Vanguard Bounty: Utini Wupwup",
        "Vanguard Rescue: Save the Ascalonian Noble",
        "Vanguard Annihilation: Undead",
        "Vanguard Bounty: Blazefiend Griefblade",
        "Vanguard Rescue: Farmer Hamnet",
        "Vanguard Annihilation: Charr",
        "Vanguard Bounty: Countess Nadya",
        "Vanguard Rescue: Footman Tate",
    ],
    # Nicholas Sandford's daily collection item (52-day cycle). Note: this cycle flips at 07:00 UTC,
    # not 16:00 - see ACTIVITIES / RESET_HOUR. Items deliberately repeat within the cycle.
    "sandford": [
        "Grawl Necklace",
        "Baked Husk",
        "Skeletal Limb",
        "Unnatural Seed",
        "Enchanted Lodestone",
        "Skale Fin",
        "Icy Lodestone",
        "Gargoyle Skull",
        "Dull Carapace",
        "Baked Husk",
        "Red Iris Flower",
        "Spider Leg",
        "Skeletal Limb",
        "Charr Carving",
        "Enchanted Lodestone",
        "Grawl Necklace",
        "Icy Lodestone",
        "Worn Belt",
        "Gargoyle Skull",
        "Unnatural Seed",
        "Skale Fin",
        "Red Iris Flower",
        "Enchanted Lodestone",
        "Skeletal Limb",
        "Charr Carving",
        "Spider Leg",
        "Baked Husk",
        "Gargoyle Skull",
        "Unnatural Seed",
        "Icy Lodestone",
        "Grawl Necklace",
        "Enchanted Lodestone",
        "Worn Belt",
        "Dull Carapace",
        "Spider Leg",
        "Gargoyle Skull",
        "Icy Lodestone",
        "Unnatural Seed",
        "Worn Belt",
        "Grawl Necklace",
        "Baked Husk",
        "Skeletal Limb",
        "Red Iris Flower",
        "Charr Carving",
        "Skale Fin",
        "Dull Carapace",
        "Enchanted Lodestone",
        "Charr Carving",
        "Spider Leg",
        "Red Iris Flower",
        "Worn Belt",
        "Dull Carapace",
    ],
}


# ---- approved rotation lists (rotation.json) -------------------------------
# The lists above are the built-in defaults. The owner can approve newer lists from the wiki (see
# rotation_sync.py); those arrive as a JSON file that replaces individual cycles at runtime:
#
#   {"version": 1, "epoch": "2026-06-23", "cycles": {"mission": {"names": [...], "anchor": 2}}}
#
# "anchor" is the 0-based index active on EPOCH, exactly like ANCHOR. Cycles the file does not name
# keep their built-in list. A file that fails validation changes nothing.
BUILTIN_CYCLES = {key: tuple(names) for key, names in CYCLES.items()}
BUILTIN_ANCHOR = dict(ANCHOR)
ROTATION_VERSION = 1
# Characters that never occur in a quest name but do in wiki markup, so a name carrying one is a
# parse that went wrong rather than a real entry.
BAD_NAME_CHARS = set("[]{}|<>=\n\r\t")
MAX_NAME_LEN = 100
MAX_CYCLE_LEN = 1000


def validate_rotation(data):
    """Check an approved-lists document and return {key: (names, anchor)}. Raises ValueError with
    the first problem found; the same check runs before the sync writes a file and when the bot
    loads one."""
    if not isinstance(data, dict) or data.get("version") != ROTATION_VERSION:
        raise ValueError(f"not a version {ROTATION_VERSION} rotation document")
    if data.get("epoch") != EPOCH.isoformat():
        raise ValueError(f"epoch must be {EPOCH.isoformat()}, got {data.get('epoch')!r}")
    cycles = data.get("cycles")
    if not isinstance(cycles, dict) or not cycles:
        raise ValueError("no cycles")
    out = {}
    for key, cyc in cycles.items():
        if key not in BUILTIN_CYCLES:
            raise ValueError(f"unknown activity {key!r}")
        names = cyc.get("names") if isinstance(cyc, dict) else None
        anchor = cyc.get("anchor") if isinstance(cyc, dict) else None
        if not isinstance(names, list) or not 1 <= len(names) <= MAX_CYCLE_LEN:
            raise ValueError(f"{key}: names must be a list of 1 to {MAX_CYCLE_LEN} entries")
        for name in names:
            if (
                not isinstance(name, str)
                or not 1 <= len(name) <= MAX_NAME_LEN
                or name != name.strip()
                or BAD_NAME_CHARS & set(name)
            ):
                raise ValueError(f"{key}: bad entry {name!r}")
        if type(anchor) is not int or not 0 <= anchor < len(names):
            raise ValueError(f"{key}: anchor must be an index into its {len(names)} names")
        out[key] = (list(names), anchor)
    return out


def apply_rotation(override=None):
    """Make the built-in lists, replaced by `override` ({key: (names, anchor)}, from
    validate_rotation) where given, the active rotation. apply_rotation() restores the built-ins."""
    CYCLES.clear()
    CYCLES.update({key: list(names) for key, names in BUILTIN_CYCLES.items()})
    ANCHOR.clear()
    ANCHOR.update(BUILTIN_ANCHOR)
    for key, (names, anchor) in (override or {}).items():
        CYCLES[key] = list(names)
        ANCHOR[key] = anchor
    all_quest_names.cache_clear()


def load_rotation_file(path):
    """Read and validate an approved-lists file: {key: (names, anchor)}. Raises OSError or
    ValueError; the caller decides what a missing or broken file means."""
    with open(path, encoding="utf-8") as f:
        return validate_rotation(json.load(f))


def zaishen_day(now=None, reset_hour=RESET_HOUR_UTC):
    """Return the date() of the daily period that `now` (aware UTC datetime) falls in for an activity
    that flips at `reset_hour` UTC. We shift back `reset_hour` hours before taking the date, so a
    timestamp before the reset still belongs to the previous day. Defaults to the 16:00 boundary."""
    if now is None:
        now = datetime.now(timezone.utc)
    return (now.astimezone(timezone.utc) - timedelta(hours=reset_hour)).date()


def next_reset(now=None, reset_hour=RESET_HOUR_UTC):
    """Return the aware-UTC datetime of the next `reset_hour`:00 UTC reset at or after `now`
    (default: the 16:00 reset that governs the Zaishen quests)."""
    if now is None:
        now = datetime.now(timezone.utc)
    now = now.astimezone(timezone.utc)
    today_reset = datetime(now.year, now.month, now.day, reset_hour, tzinfo=timezone.utc)
    return today_reset if now < today_reset else today_reset + timedelta(days=1)


def activity_day(key, now=None):
    """The date() of `key`'s current daily period containing `now`, using that activity's reset hour
    (16:00 for everything except Nicholas Sandford, who flips at 07:00)."""
    return zaishen_day(now, RESET_HOUR[key])


def index_for(qtype, day):
    """0-based active index for `qtype` on the day `day` (a date() in that activity's own boundary)."""
    days = (day - EPOCH).days
    return (ANCHOR[qtype] + days) % len(CYCLES[qtype])


def quest_for(qtype, day=None):
    """Active quest/target/item name for `qtype`. With no `day`, uses the activity's current period
    (its own reset hour). With a `day` (a date()), indexes that day directly."""
    if day is None:
        day = activity_day(qtype)
    return CYCLES[qtype][index_for(qtype, day)]


def current_quests(now=None):
    """[(key, emoji, label, name), ...] for EVERY activity, each resolved in its own current period
    (so Sandford reflects the 07:00 flip even between 07:00 and 16:00 UTC). Used for the live message
    and `/daily today`; callers filter to a guild's enabled activities."""
    return [
        (a.key, a.emoji, a.label, CYCLES[a.key][index_for(a.key, activity_day(a.key, now))])
        for a in ACTIVITIES
    ]


def quests_on(day):
    """[(key, emoji, label, name), ...] for every activity on calendar date `day` (each cycle indexed
    by that date, matching the wiki's per-date daily-activities table). Used for previews + history,
    where a single date labels the row."""
    return [(a.key, a.emoji, a.label, CYCLES[a.key][index_for(a.key, day)]) for a in ACTIVITIES]


def next_occurrence(qtype, name, on_or_after=None):
    """The next Zaishen day (a date()) on or after `on_or_after` (default: today) on which `qtype`'s
    active quest is `name`. Returns None if `name` isn't in that cycle. Scans at most one full cycle,
    since the rotation advances +1 index per day and repeats with the cycle length."""
    if on_or_after is None:
        on_or_after = zaishen_day()
    cyc = CYCLES[qtype]
    nl = name.casefold()
    for offset in range(len(cyc)):
        day = on_or_after + timedelta(days=offset)
        if cyc[index_for(qtype, day)].casefold() == nl:
            return day
    return None


def types_with_quest(name):
    """The activities whose cycle contains `name` (case-insensitive). A single area can appear in
    more than one cycle - e.g. Raisu Palace is both a Mission and a Vanquish - so this returns a list
    of (key, emoji, label, canonical_name) in display order, across every daily activity."""
    nl = name.casefold()
    out = []
    for a in ACTIVITIES:
        match = next((q for q in CYCLES[a.key] if q.casefold() == nl), None)
        if match:
            out.append((a.key, a.emoji, a.label, match))
    return out


@cache
def all_quest_names():
    """Every distinct quest/area name across all four cycles, sorted (for command autocomplete).
    Memoized: it's a pure function of static data, so autocomplete need not rebuild + sort the ~370
    names on every keystroke. Callers must treat the returned list as read-only (shared instance)."""
    return sorted({q for cyc in CYCLES.values() for q in cyc}, key=str.casefold)


def wiki_url(name):
    """Build the Guild Wars Wiki article URL for a quest/area/boss name."""
    return "https://wiki.guildwars.com/wiki/" + quote(name.replace(" ", "_"))
