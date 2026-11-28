#!/usr/bin/env python3
"""Snapshot the Guild Wars Wiki's rotation tables into tests/wiki_rotation.json, or check for drift.

The snapshot holds the wiki's own record of the rotation, so the tests check the bot against every
dated day the wiki lists, not a hand-copied week: the current-cycle table of each /cycles subpage
(Zaishen Mission, Bounty, Combat, Vanquish and Nicholas Sandford, one to six years per cycle) and
the dated Daily activities table (all seven dailies). Fetching and parsing live in rotation_sync.py,
which the daily sync on the server uses too.

Usage (stdlib only, run from bot/):

    python tests/wiki_rotation.py           # refresh tests/wiki_rotation.json from the wiki
    python tests/wiki_rotation.py --check   # exit 1 if the live wiki disagrees with zaishen.py
"""

import argparse
import json
import os
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "wiki_rotation.json")
sys.path.insert(0, os.path.dirname(HERE))

import rotation_sync  # noqa: E402
import zaishen  # noqa: E402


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


def mismatches(snapshot):
    """Every way the built-in lists in zaishen.py disagree with `snapshot`, one line each (empty =
    in sync). Deliberately independent of rotation_sync.evaluate: it goes through
    zaishen.quest_for, the function the bot posts with."""
    problems = []
    for key, cyc in snapshot["cycles"].items():
        if list(zaishen.BUILTIN_CYCLES[key]) != cyc["names"]:
            problems.append(
                f"{key}: cycle list differs from the wiki "
                f"(bot {len(zaishen.BUILTIN_CYCLES[key])} entries, wiki {len(cyc['names'])})"
            )
        for name, dates in zip(cyc["names"], cyc["dates"]):
            for iso in dates:
                got = zaishen.quest_for(key, date.fromisoformat(iso))
                if got != name:
                    problems.append(f"{key} {iso}: bot {got!r}, wiki {name!r}")
    for iso, row in snapshot["daily"].items():
        for key, wiki_name in row.items():
            got = zaishen.quest_for(key, date.fromisoformat(iso))
            if not rotation_sync.same_name(key, got, wiki_name):
                problems.append(f"{key} {iso}: bot {got!r}, wiki {wiki_name!r} (Daily activities)")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="compare the live wiki to zaishen.py")
    args = ap.parse_args()
    snapshot = rotation_sync.fetch_snapshot()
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
