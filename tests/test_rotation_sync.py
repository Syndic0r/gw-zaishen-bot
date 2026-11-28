"""The approved-rotation path: checks and report (rotation_sync), the owner's answer, and the bot
picking the approved file up (rotation_live). Offline: the wiki is the snapshot in
wiki_rotation.json and the memory server is a fake."""

import copy
import json
import os
from datetime import date, datetime, timedelta, timezone

import pytest

import rotation_live
import rotation_sync as rs
import zaishen

HERE = os.path.dirname(os.path.abspath(__file__))
NOW = datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc)

with open(os.path.join(HERE, "wiki_rotation.json"), encoding="utf-8") as _f:
    SNAPSHOT = json.load(_f)


@pytest.fixture(autouse=True)
def builtin_rotation():
    zaishen.apply_rotation()
    yield
    zaishen.apply_rotation()


def builtins():
    return rs.effective_rotation("/nonexistent/rotation.json")


def truncated():
    """The lists as they were before 2026-11-28: Mission and Bounty cut short."""
    cur = builtins()
    cur["mission"] = (cur["mission"][0][:60], 2)
    cur["bounty"] = (cur["bounty"][0][:50], 17)
    return cur


# ---- evaluate / report -------------------------------------------------------------------------
def test_builtins_match_the_snapshot():
    result = rs.evaluate(builtins(), SNAPSHOT)
    assert not result["needs_owner"], result["checks"]
    assert all(level == "OK" for level, _k, _t in result["checks"])


def test_truncated_lists_are_proposed_for_taking():
    result = rs.evaluate(truncated(), SNAPSHOT)
    assert result["takeable"]
    assert set(result["changes"]) == {"mission", "bounty"}
    assert result["changes"]["mission"]["names"] == list(zaishen.BUILTIN_CYCLES["mission"])
    assert result["changes"]["mission"]["anchor"] == 2
    assert rs.evaluate(truncated(), SNAPSHOT)["digest"] == result["digest"]  # stable

    title, body, options = rs.render_report(result, truncated(), NOW)
    assert "Mission, Bounty" in title and len(title) <= 200
    assert [o["key"] for o in options] == [rs.TAKE]
    assert "+ Sunjiang District" in body and "+ Verata" in body
    assert "Sat 28 Nov  Zaishen Mission: Minister Cho's Estate -> Ring of Fire" in body
    assert len(body) <= rs.MAX_BODY


def test_a_short_parse_fails_and_cannot_be_taken():
    snap = copy.deepcopy(SNAPSHOT)
    snap["cycles"]["mission"] = {
        "names": snap["cycles"]["mission"]["names"][:40],
        "dates": snap["cycles"]["mission"]["dates"][:40],
    }
    snap["cycles"]["combat"] = {"names": [], "dates": []}
    result = rs.evaluate(builtins(), snap)
    assert result["needs_owner"] and not result["takeable"]
    assert result["fail_codes"] == ["combat:empty", "mission:dates"]
    title, body, options = rs.render_report(result, builtins(), NOW)
    assert "a check failed" in title
    assert [o["key"] for o in options] == ["keep"]
    assert "40 entries parsed, 69 in use" in body
    assert "Taking is not offered" in body


def test_markup_in_a_name_fails():
    snap = copy.deepcopy(SNAPSHOT)
    snap["cycles"]["bounty"]["names"][3] = "[[Vengeful Aatxe"
    result = rs.evaluate(builtins(), snap)
    assert "bounty:names" in result["fail_codes"] and not result["takeable"]


def test_a_shrinking_list_warns():
    # the wiki's list loses its last entry, consistently with its dates: takeable, but flagged
    snap = copy.deepcopy(SNAPSHOT)
    names = snap["cycles"]["sandford"]["names"][:-1]
    anchor = 7
    dates = [[] for _ in names]
    for i in range(len(names)):
        for k in range(3):
            day = zaishen.EPOCH + timedelta(days=(i - anchor) % len(names) + k * len(names))
            dates[i].append(day.isoformat())
    snap["cycles"]["sandford"] = {"names": names, "dates": dates}
    snap["daily"] = {}  # the dated overview would (rightly) disagree with this made-up list
    result = rs.evaluate(builtins(), snap)
    assert result["changes"]["sandford"] == {"names": names, "anchor": anchor}
    assert any("SHRINKS by 1" in t for lvl, _k, t in result["checks"] if lvl == "WARN")


def test_daily_only_activity_mismatch_needs_a_code_change():
    snap = copy.deepcopy(SNAPSHOT)
    first = sorted(snap["daily"])[0]
    snap["daily"][first]["vanguard"] = "Somebody Else"
    result = rs.evaluate(builtins(), snap)
    assert result["manual"] == ["vanguard"] and not result["takeable"]
    title, _body, options = rs.render_report(result, builtins(), NOW)
    assert "needs a code change" in title and options[0]["key"] == "keep"


def test_parsers_on_small_samples():
    wikitext = (
        "intro\n{| class\n|- style\n! Quest !! Days\n|- {{#var:r0}}\n"
        "| [[Augury Rock (Zaishen quest)|Augury Rock]]\n| {{#var:25-05-03}}25-05-03 || 25-07-11\n"
        "|- {{#var:r1}}\n| [[Fenrir]]\n| 25-05-04\n|}\n"
        "{| old table\n|-\n| [[Old]]\n| 11-01-01\n|}"
    )
    assert rs.parse_cycle_table(wikitext) == [
        ("Augury Rock", ["2025-05-03", "2025-07-11"]),
        ("Fenrir", ["2025-05-04"]),
    ]
    assert rs.parse_cycle_table("no table here") == []
    page = (
        "<table><tr><th>Date</th></tr><tr><td>28 November 2026</td>"
        + "".join(f"<td><a>{c}</a></td>" for c in "ABCDEFG")
        + "</tr></table>"
    )
    assert rs.parse_daily_table(page) == {"2026-11-28": dict(zip(rs.DAILY_COLUMNS, "ABCDEFG"))}


# ---- the daily job -----------------------------------------------------------------------------
class FakeMemory:
    def __init__(self):
        self.asks = []
        self.withdrawn = []
        self.answers = {}  # ask id -> status dict to return once answered

    def ask(self, title, body, options):
        ask_id = f"ask-{len(self.asks) + 1}"
        self.asks.append({"id": ask_id, "title": title, "body": body, "options": options})
        return {"id": ask_id, "page_url": f"https://example.invalid/asks/{ask_id}"}

    def withdraw(self, ask_id):
        self.withdrawn.append(ask_id)

    def status(self, ask_id):
        return self.answers.get(ask_id, {"status": "pending"})


def make_sync(tmp_path, memory, snapshot, now=NOW):
    sync = rs.Sync(
        str(tmp_path / "state"),
        str(tmp_path / "live" / "rotation.json"),
        memory,
        fetch=lambda: snapshot,
        now=lambda: now,
        sleep=lambda s: None,
    )
    return sync


@pytest.fixture
def old_builtins(monkeypatch):
    """Pretend the package still ships the truncated lists."""
    cur = truncated()
    monkeypatch.setitem(zaishen.BUILTIN_CYCLES, "mission", tuple(cur["mission"][0]))
    monkeypatch.setitem(zaishen.BUILTIN_CYCLES, "bounty", tuple(cur["bounty"][0]))
    zaishen.apply_rotation()
    yield
    zaishen.apply_rotation()


def test_in_sync_asks_nothing(tmp_path):
    memory = FakeMemory()
    assert make_sync(tmp_path, memory, SNAPSHOT).run() == 0
    assert memory.asks == []


def test_take_goes_live_and_the_bot_follows(tmp_path, old_builtins):
    memory = FakeMemory()
    memory.answers["ask-1"] = {"status": "answered", "answer": {"choice": "take"}}
    sync = make_sync(tmp_path, memory, SNAPSHOT)
    watcher = rotation_live.RotationFile(sync.live_file)
    assert watcher.poll() == (False, None)  # no file yet: built-ins
    assert zaishen.quest_for("mission", date(2026, 11, 28)) == "Minister Cho's Estate"

    assert sync.run() == 0
    assert len(memory.asks) == 1 and "take the new lists" in memory.asks[0]["title"]
    doc = json.load(open(sync.live_file))
    assert set(doc["cycles"]) == {"mission", "bounty"} and doc["ask_id"] == "ask-1"
    assert oct(os.stat(sync.live_file).st_mode & 0o777) == "0o644"

    changed, message = watcher.poll()
    assert changed and "mission (69)" in message
    assert zaishen.quest_for("mission", date(2026, 11, 28)) == "Ring of Fire"
    assert zaishen.quest_for("bounty", date(2026, 11, 28)) == "Prismatic Ooze"

    # the next day's run finds everything in sync and asks nothing more
    assert make_sync(tmp_path, memory, SNAPSHOT).run() == 0
    assert len(memory.asks) == 1
    assert sync.load_state()["pending"] is None


def test_reject_is_remembered(tmp_path, old_builtins):
    memory = FakeMemory()
    memory.answers["ask-1"] = {"status": "answered", "answer": {"choice": "reject"}}
    sync = make_sync(tmp_path, memory, SNAPSHOT)
    sync.run()
    assert not os.path.exists(sync.live_file)
    assert sync.load_state()["declined"] == [rs.evaluate(truncated(), SNAPSHOT)["digest"]]
    make_sync(tmp_path, memory, SNAPSHOT).run()
    assert len(memory.asks) == 1  # the same proposal is not asked again


def test_expired_ask_is_asked_again(tmp_path, old_builtins):
    memory = FakeMemory()
    memory.answers["ask-1"] = {"status": "expired"}
    memory.answers["ask-2"] = {"status": "expired"}
    make_sync(tmp_path, memory, SNAPSHOT).run()
    make_sync(tmp_path, memory, SNAPSHOT).run()
    assert [a["id"] for a in memory.asks] == ["ask-1", "ask-2"]


def test_take_is_refused_when_the_lists_changed_meanwhile(tmp_path, old_builtins, monkeypatch):
    memory = FakeMemory()
    sync = make_sync(tmp_path, memory, SNAPSHOT)

    def answer_after_a_deploy(ask_id):
        # a deploy ships fixed lists while the owner is still deciding
        monkeypatch.setitem(
            zaishen.BUILTIN_CYCLES, "mission", tuple(SNAPSHOT["cycles"]["mission"]["names"])
        )
        return {"status": "answered", "answer": {"choice": "take"}}

    memory.status = answer_after_a_deploy
    sync.run()
    assert not os.path.exists(sync.live_file)


def test_a_new_proposal_replaces_the_pending_one(tmp_path, old_builtins):
    memory = FakeMemory()
    sync = make_sync(tmp_path, memory, SNAPSHOT)
    state = sync.load_state()
    sync.compare(state, SNAPSHOT)  # ask-1, left pending
    snap = copy.deepcopy(SNAPSHOT)
    snap["cycles"]["combat"] = {"names": [], "dates": []}  # the wiki breaks the next day
    sync.compare(state, snap)
    assert memory.withdrawn == ["ask-1"]
    assert state["pending"]["ask_id"] == "ask-2" and not state["pending"]["takeable"]


def test_keep_on_a_failed_check_never_writes(tmp_path):
    memory = FakeMemory()
    memory.answers["ask-1"] = {"status": "answered", "answer": {"choice": "take"}}  # not offered
    snap = copy.deepcopy(SNAPSHOT)
    snap["cycles"]["combat"] = {"names": [], "dates": []}
    sync = make_sync(tmp_path, memory, snap)
    sync.run()
    assert not os.path.exists(sync.live_file)


def test_wiki_down_still_finishes_a_pending_ask(tmp_path, old_builtins):
    memory = FakeMemory()
    sync = make_sync(tmp_path, memory, SNAPSHOT)
    sync.compare(sync.load_state(), SNAPSHOT)  # ask-1 pending
    memory.answers["ask-1"] = {"status": "answered", "answer": {"choice": "take"}}

    def down():
        raise OSError("wiki down")

    sync.fetch = down
    assert sync.run() == 1  # reported as a failure (OnFailure alert)...
    assert os.path.exists(sync.live_file)  # ...but the approval still went live
