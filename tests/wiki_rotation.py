#!/usr/bin/env python3
"""Snapshot the Guild Wars Wiki's rotation tables into tests/wiki_rotation.json, or check for drift.

The rotation is computed offline in zaishen.py, so the only way it can go wrong is wrong cycle data.
This script pulls the wiki's own record of the rotation, so the tests can check the bot against
every dated day the wiki lists, not a hand-copied week:

- the current-cycle table of each /cycles subpage (Zaishen Mission, Bounty, Combat, Vanquish and
  Nicholas Sandford): the full ordered list plus every date each entry is or was active, which
  spans one to six years per cycle;
- the dated Daily activities table (all seven dailies, about ten days around the fetch date), which
  is the only dated source for Wanted by the Shining Blade and the Vanguard quest.

Usage (stdlib only, run from bot/):

    python tests/wiki_rotation.py           # refresh tests/wiki_rotation.json from the wiki
    python tests/wiki_rotation.py --check   # exit 1 if the live wiki disagrees with zaishen.py

--check is the drift alarm: run it when the posted quests look wrong, or on a schedule.
"""

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "wiki_rotation.json")
API = "https://wiki.guildwars.com/api.php"
# The wiki refuses requests without a browser-like User-Agent.
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0"

CYCLE_PAGES = {
    "mission": "Zaishen Mission/cycles",
    "bounty": "Zaishen Bounty/cycles",
    "combat": "Zaishen Combat/cycles",
    "vanquish": "Zaishen Vanquish/cycles",
    "sandford": "Nicholas Sandford/cycles",
}
# Column order of the Daily activities table after its Date column.
DAILY_COLUMNS = [
    "mission",
    "bounty",
    "combat",
    "vanquish",
    "shining_blade",
    "vanguard",
    "sandford",
]


def _api(page, prop):
    query = urllib.parse.urlencode(
        {"action": "parse", "page": page, "prop": prop, "format": "json", "formatversion": 2}
    )
    req = urllib.request.Request(f"{API}?{query}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)["parse"][prop]


def parse_cycle_table(wikitext):
    """[(name, [iso dates]), ...] from the FIRST table on a /cycles page (the current cycle)."""
    start = wikitext.index("{|")
    table = wikitext[start : wikitext.index("|}", start)]
    rows = []
    for row in re.split(r"\n\|-[^\n]*\n", table)[1:]:
        link = re.search(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", row)
        if not link:
            continue
        name = (link.group(2) or link.group(1)).strip()
        cells = row.split("\n", 1)[1] if "\n" in row else ""
        dates = sorted(
            {
                date(2000 + int(y), int(m), int(d)).isoformat()
                for y, m, d in re.findall(r"(?<![\d-])(\d\d)-(\d\d)-(\d\d)(?![\d-])", cells)
            }
        )
        rows.append((name, dates))
    return rows


def parse_daily_table(page_html):
    """{iso date: {key: name}} from the Daily activities table."""
    out = {}
    for row in re.findall(r"<tr.*?</tr>", page_html, re.S):
        cells = [
            html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
            for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        ]
        if len(cells) != 1 + len(DAILY_COLUMNS):
            continue
        try:
            day = time.strptime(cells[0], "%d %B %Y")
        except ValueError:
            continue
        iso = date(day.tm_year, day.tm_mon, day.tm_mday).isoformat()
        out[iso] = dict(zip(DAILY_COLUMNS, cells[1:]))
    return out


def fetch():
    cycles = {}
    for key, page in CYCLE_PAGES.items():
        rows = parse_cycle_table(_api(page, "wikitext"))
        cycles[key] = {"names": [n for n, _ in rows], "dates": [d for _, d in rows]}
        time.sleep(1)  # be polite to the wiki
    daily = parse_daily_table(_api("Daily activities", "text"))
    if not daily:
        raise SystemExit("Daily activities: no dated rows found - did the page layout change?")
    return {"cycles": cycles, "daily": daily}


def dump(snapshot):
    """JSON with one line per cycle entry and per dated day, so a refresh diffs readably."""
    line = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731
    out = ['{"cycles": {']
    keys = list(snapshot["cycles"])
    for i, key in enumerate(keys):
        cyc = snapshot["cycles"][key]
        out.append(f' {line(key)}: {{"names": {line(cyc["names"])}, "dates": [')
        out.append(",\n".join(f"  {line(d)}" for d in cyc["dates"]))
        out.append(" ]}" + ("," if i < len(keys) - 1 else ""))
    out.append('}, "daily": {')
    out.append(",\n".join(f" {line(d)}: {line(r)}" for d, r in sorted(snapshot["daily"].items())))
    out.append("}}")
    return "\n".join(out) + "\n"


def same_name(key, bot_name, wiki_name):
    """The Daily activities table abbreviates some names: Vanguard quests drop their
    "Vanguard Annihilation: " style prefix and Sandford's items are plural."""
    if key == "vanguard":  # "Vanguard Rescue: Save the Ascalonian Noble" -> "Ascalonian Noble"
        return bot_name.casefold().endswith(wiki_name.casefold())
    if key == "sandford":
        return wiki_name.casefold() in (bot_name.casefold(), bot_name.casefold() + "s")
    return bot_name.casefold() == wiki_name.casefold()


def mismatches(snapshot):
    """Every way zaishen.py disagrees with `snapshot`, as readable lines (empty = in sync)."""
    sys.path.insert(0, os.path.dirname(HERE))
    import zaishen

    problems = []
    for key, cyc in snapshot["cycles"].items():
        if zaishen.CYCLES[key] != cyc["names"]:
            problems.append(
                f"{key}: cycle list differs from the wiki "
                f"(bot {len(zaishen.CYCLES[key])} entries, wiki {len(cyc['names'])})"
            )
        for name, dates in zip(cyc["names"], cyc["dates"]):
            for iso in dates:
                got = zaishen.quest_for(key, date.fromisoformat(iso))
                if got != name:
                    problems.append(f"{key} {iso}: bot {got!r}, wiki {name!r}")
    for iso, row in snapshot["daily"].items():
        for key, wiki_name in row.items():
            got = zaishen.quest_for(key, date.fromisoformat(iso))
            if not same_name(key, got, wiki_name):
                problems.append(f"{key} {iso}: bot {got!r}, wiki {wiki_name!r} (Daily activities)")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="compare the live wiki to zaishen.py")
    args = ap.parse_args()
    snapshot = fetch()
    if args.check:
        problems = mismatches(snapshot)
        for p in problems[:50]:
            print(p)
        if problems:
            print(f"DRIFT: {len(problems)} mismatch(es) between zaishen.py and the wiki")
            return 1
        print("in sync with the wiki")
        return 0
    with open(FIXTURE, "w", encoding="utf-8") as f:
        f.write(dump(snapshot))
    print(f"wrote {FIXTURE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
