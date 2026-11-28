"""Validate the rotation against the wiki's published schedule.

test_every_wiki_date_matches checks every dated day in the wiki's current-cycle tables (one to six
years per cycle) plus the dated Daily activities table, from the snapshot in wiki_rotation.json.
Refresh that snapshot with `python tests/wiki_rotation.py`; see that script for details. The
hand-copied weeks below predate the snapshot and stay as a readable spot check."""

import importlib.util
import json
import os
from datetime import date, datetime, timezone

import zaishen

_HERE = os.path.dirname(os.path.abspath(__file__))


def _wiki_rotation():
    spec = importlib.util.spec_from_file_location(
        "wiki_rotation", os.path.join(_HERE, "wiki_rotation.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_every_wiki_date_matches():
    # Whole cycles, not a sample week: a list that stops short only shows once the rotation
    # reaches the missing entries, which a few dated days near EPOCH never do.
    wr = _wiki_rotation()
    with open(wr.FIXTURE, encoding="utf-8") as f:
        snapshot = json.load(f)
    assert set(snapshot["cycles"]) == {"mission", "bounty", "combat", "vanquish", "sandford"}
    assert len(snapshot["daily"]) >= 7
    problems = wr.mismatches(snapshot)
    assert not problems, "\n".join(problems[:20])


# Verbatim from https://wiki.guildwars.com/wiki/Zaishen_Challenge_Quests
# date -> (mission, bounty, combat, vanquish)
SCHEDULE = {
    date(2026, 6, 23): (
        "Ice Caves of Sorrow",
        "The Greater Darkness",
        "Guild Versus Guild",
        "Iron Horse Mine",
    ),
    date(2026, 6, 24): ("Raisu Palace", "TPS Regulator Golem", "Jade Quarry", "Morostav Trail"),
    date(2026, 6, 25): (
        "Gate of Desolation",
        "Plague of Destruction",
        "Alliance Battles",
        "Plains of Jarin",
    ),
    date(2026, 6, 26): ("Thirsty River", "The Darknesses", "Heroes' Ascent", "Sparkfly Swamp"),
    date(2026, 6, 27): ("Blacktide Den", "Admiral Kantoh", "Random Arena", "Kessex Peak"),
    date(2026, 6, 28): (
        "Against the Charr",
        "Borrguus Blisterbark",
        "Fort Aspenwood",
        "Mourning Veil Falls",
    ),
    date(2026, 6, 29): ("Abaddon's Mouth", "Forgewight", "Jade Quarry", "The Alkali Pan"),
    date(2026, 6, 30): ("Nundu Bay", "Baubao Wavewrath", "Random Arena", "Varajar Fells"),
}


def test_full_schedule_matches_wiki():
    for day, (mission, bounty, combat, vanquish) in SCHEDULE.items():
        assert zaishen.quest_for("mission", day) == mission, day
        assert zaishen.quest_for("bounty", day) == bounty, day
        assert zaishen.quest_for("combat", day) == combat, day
        assert zaishen.quest_for("vanquish", day) == vanquish, day


# The three non-Zaishen dailies, verbatim from https://wiki.guildwars.com/wiki/Daily_activities
# date -> (shining_blade, vanguard, sandford)
EXTRA_SCHEDULE = {
    date(2026, 7, 15): (
        "Zaln the Jaded",
        "Vanguard Annihilation: Charr",
        "Enchanted Lodestone",
    ),
    date(2026, 7, 16): (
        "Justiciar Sevaan",
        "Vanguard Bounty: Countess Nadya",
        "Grawl Necklace",
    ),
    date(2026, 7, 17): (
        "Insatiable Vakar",
        "Vanguard Rescue: Footman Tate",
        "Icy Lodestone",
    ),
    date(2026, 7, 18): (
        "Amalek the Unmerciful",
        "Vanguard Annihilation: Bandits",
        "Worn Belt",
    ),
    date(2026, 7, 19): (
        "Carnak the Hungry",
        "Vanguard Bounty: Utini Wupwup",
        "Gargoyle Skull",
    ),
    date(2026, 7, 20): (
        "Valis the Rampant",
        "Vanguard Rescue: Save the Ascalonian Noble",
        "Unnatural Seed",
    ),
}


def test_extra_dailies_match_wiki():
    for day, (shining, vanguard, sandford) in EXTRA_SCHEDULE.items():
        assert zaishen.quest_for("shining_blade", day) == shining, day
        assert zaishen.quest_for("vanguard", day) == vanguard, day
        assert zaishen.quest_for("sandford", day) == sandford, day


def test_cycle_lengths():
    assert len(zaishen.CYCLES["mission"]) == 69
    assert len(zaishen.CYCLES["bounty"]) == 66
    assert len(zaishen.CYCLES["combat"]) == 28
    assert len(zaishen.CYCLES["vanquish"]) == 136
    assert len(zaishen.CYCLES["shining_blade"]) == 21
    assert len(zaishen.CYCLES["vanguard"]) == 9
    assert len(zaishen.CYCLES["sandford"]) == 52


def test_activities_shape():
    # every activity has a cycle + an anchor; the team (sign-up) quests are the four Zaishen ones
    # plus the two other group dailies, while Nicholas Sandford stays info-only.
    for a in zaishen.ACTIVITIES:
        assert a.key in zaishen.CYCLES and a.key in zaishen.ANCHOR
    assert zaishen.TEAM_KEYS == [
        "mission",
        "bounty",
        "combat",
        "vanquish",
        "shining_blade",
        "vanguard",
    ]
    assert "sandford" not in zaishen.TEAM_KEYS
    assert [qt for qt, _e, _l in zaishen.QUEST_TYPES] == zaishen.TEAM_KEYS


def test_sandford_flips_at_0700_utc():
    # Sandford changes at 07:00 UTC, so between 07:00 and 16:00 he is a day AHEAD of the 16:00 quests.
    noon = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)
    current = {k: n for k, _e, _l, n in zaishen.current_quests(noon)}
    assert current["sandford"] == "Worn Belt"  # already 2026-07-18's item (flipped at 07:00)
    assert current["mission"] == "D'Alessio Seaboard"  # still 2026-07-17's (flips at 16:00)
    # just before 07:00 he is still on the previous day's item
    early = datetime(2026, 7, 18, 6, 59, tzinfo=timezone.utc)
    assert {k: n for k, _e, _l, n in zaishen.current_quests(early)}["sandford"] == "Icy Lodestone"


def test_day_flips_at_1600_utc():
    # 15:59 UTC still belongs to the previous calendar day; 16:00 UTC starts the new one.
    before = datetime(2026, 6, 27, 15, 59, tzinfo=timezone.utc)
    after = datetime(2026, 6, 27, 16, 0, tzinfo=timezone.utc)
    assert zaishen.zaishen_day(before) == date(2026, 6, 26)
    assert zaishen.zaishen_day(after) == date(2026, 6, 27)


def test_next_reset():
    before = datetime(2026, 6, 27, 15, 0, tzinfo=timezone.utc)
    after = datetime(2026, 6, 27, 16, 30, tzinfo=timezone.utc)
    assert zaishen.next_reset(before) == datetime(2026, 6, 27, 16, 0, tzinfo=timezone.utc)
    assert zaishen.next_reset(after) == datetime(2026, 6, 28, 16, 0, tzinfo=timezone.utc)


def test_wraparound():
    # one full mission cycle (69 days) later == same quest
    base = date(2026, 6, 23)
    from datetime import timedelta

    assert zaishen.quest_for("mission", base) == zaishen.quest_for(
        "mission", base + timedelta(days=69)
    )
    assert zaishen.quest_for("combat", base) == zaishen.quest_for(
        "combat", base + timedelta(days=28)
    )


def test_next_occurrence_today_and_future():
    from datetime import timedelta

    today = date(2026, 6, 27)  # mission = Blacktide Den (verified above)
    # the active quest's next occurrence is today itself
    assert zaishen.next_occurrence("mission", "Blacktide Den", today) == today
    # case-insensitive match
    assert zaishen.next_occurrence("mission", "blacktide den", today) == today
    # tomorrow's mission (Against the Charr) is found one day out
    assert zaishen.next_occurrence("mission", "Against the Charr", today) == today + timedelta(
        days=1
    )
    # a name not in the cycle returns None
    assert zaishen.next_occurrence("mission", "Not A Quest", today) is None
    # the returned day always reproduces the quest
    d = zaishen.next_occurrence("vanquish", "Sparkfly Swamp", today)
    assert zaishen.quest_for("vanquish", d) == "Sparkfly Swamp"


def test_types_with_quest():
    # Raisu Palace appears in BOTH the mission and vanquish cycles
    types = [qt for qt, _e, _l, _n in zaishen.types_with_quest("Raisu Palace")]
    assert types == ["mission", "vanquish"]
    # canonical capitalization is returned regardless of input case
    assert zaishen.types_with_quest("thirsty river")[0][3] == "Thirsty River"
    assert zaishen.types_with_quest("nope") == []
    # the new dailies are looked up too (so /daily when + watch cover them)
    assert zaishen.types_with_quest("Zaln the Jaded")[0][0] == "shining_blade"
    assert zaishen.types_with_quest("Enchanted Lodestone")[0][0] == "sandford"


def test_all_quest_names_unique_sorted():
    names = zaishen.all_quest_names()
    assert names == sorted(set(names), key=str.casefold)
    assert "Thirsty River" in names and "Sparkfly Swamp" in names
    # names from the new cycles are included for autocomplete
    assert "Insatiable Vakar" in names and "Worn Belt" in names
