"""Tests for the message renderer (render.content) and the bot-admin permission check
(_is_bot_admin) - the two bits of presentation/permission logic that the storage suite doesn't cover.

render.content is checked with golden strings (the DM `guild_id=None` path and the in-server roster
path); _is_bot_admin is checked against a tiny fake interaction object so we don't need a live
Discord connection."""

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

import render
import storage
import zaishen

ZDAY = date(2026, 6, 27)  # mission = Blacktide Den (verified in test_zaishen)
# The 16:00 UTC reset that STARTS that Zaishen day, and the next reset - both pinned so the golden
# strings are deterministic regardless of the real clock.
DAY_EPOCH = int(datetime(2026, 6, 27, 16, tzinfo=timezone.utc).timestamp())
NEXT_RESET = datetime(2026, 6, 28, 16, tzinfo=timezone.utc)
HEADER = f"# ⚔️ Guild Wars - Daily Activities\n📅 **<t:{DAY_EPOCH}:D>** · next reset <t:{int(NEXT_RESET.timestamp())}:R>\n"


@pytest.fixture(autouse=True)
def _freeze(monkeypatch):
    # zaishen_day / next_reset now take a reset_hour (per-activity); the fixture pins the day + reset
    # regardless, so every activity resolves deterministically to ZDAY's set.
    monkeypatch.setattr(zaishen, "zaishen_day", lambda now=None, reset_hour=16: ZDAY)
    monkeypatch.setattr(zaishen, "next_reset", lambda now=None, reset_hour=16: NEXT_RESET)


def _fresh(tmp_path):
    storage.init(str(tmp_path / "t.db"), migrate=False)


def _quest_line(key, emoji, label, name):
    line = f"{emoji} **{label}:** [{name}]({zaishen.wiki_url(name)})"
    # activities on a non-16:00 clock (Nicholas Sandford) show their own reset inline; the fixture
    # pins next_reset to NEXT_RESET regardless of the reset hour.
    if zaishen.RESET_HOUR[key] != zaishen.RESET_HOUR_UTC:
        line += f" · resets <t:{int(NEXT_RESET.timestamp())}:R>"
    return line


# ---- render.content --------------------------------------------------------
def test_content_dm_path_no_roster(tmp_path):
    _fresh(tmp_path)
    out = render.content(None)  # DM path: no guild -> every activity, no roster lines, no footer
    expected = HEADER + "\n" + "\n".join(_quest_line(*row) for row in zaishen.quests_on(ZDAY))
    assert out == expected
    # the four team quests + the three informational dailies all appear
    assert "🗺️ **Zaishen Mission:** [Blacktide Den]" in out
    assert "🗡️ **Wanted by the Shining Blade:**" in out
    assert "🛡️ **Vanguard Quest:**" in out
    assert "🎁 **Nicholas Sandford:**" in out
    assert "nobody yet" not in out and "Tap a quest" not in out


def test_content_guild_empty_roster(tmp_path):
    _fresh(tmp_path)
    out = render.content(111)  # in-server, nobody signed up yet
    team = set(zaishen.TEAM_KEYS)
    body = []
    for key, emoji, label, name in zaishen.quests_on(ZDAY):
        body.append(_quest_line(key, emoji, label, name))
        if key in team:  # the team (sign-up) quests carry a roster; Sandford does not
            body.append("   └ _nobody yet_")
    expected = (
        HEADER
        + "\n"
        + "\n".join(body)
        + "\n\n-# Tap a quest to sign up • ✅ All for everything • 🧹 to sign off all."
    )
    assert out == expected


def test_content_team_quests_get_a_roster_sandford_does_not(tmp_path):
    _fresh(tmp_path)
    out = render.content(111)
    for label in ("Wanted by the Shining Blade", "Vanguard Quest", "Nicholas Sandford"):
        assert label in out
    # one roster placeholder per team quest (Sandford, the only info-only daily, gets none)
    assert out.count("_nobody yet_") == len(zaishen.TEAM_KEYS)
    # Sandford shows its own 07:00 reset inline (the header countdown is the 16:00 one)
    assert "🎁 **Nicholas Sandford:**" in out and "· resets <t:" in out


def test_content_respects_per_guild_visibility(tmp_path):
    _fresh(tmp_path)
    storage.set_dailies(111, ["mission", "sandford"])  # hide everything else
    out = render.content(111)
    assert "🗺️ **Zaishen Mission:**" in out
    assert "🎁 **Nicholas Sandford:**" in out
    assert "Zaishen Bounty" not in out and "Vanguard" not in out and "Shining Blade" not in out
    # mission is a team quest so a roster shows; sandford is info-only so it doesn't
    assert out.count("_nobody yet_") == 1


def test_content_guild_with_signups_and_favorite(tmp_path):
    _fresh(tmp_path)
    storage.toggle(111, ZDAY.isoformat(), "mission", 7)  # plain handle
    storage.toggle(111, ZDAY.isoformat(), "mission", 8)  # has a favorite IGN + profession
    storage.add_ign(8, "Dervish McStab", "Dervish")
    storage.set_favorite(8, "Dervish McStab")
    out = render.content(111)
    # roster line shows the two users in sign-up order; the one with a favorite shows name+profession
    assert "🗺️ **Zaishen Mission:** [Blacktide Den]" in out
    assert "   └ up (2): <@7>, <@8> (Dervish McStab, Dervish)" in out


def test_content_escapes_markdown_in_ign(tmp_path):
    _fresh(tmp_path)
    storage.toggle(111, ZDAY.isoformat(), "combat", 9)
    storage.add_ign(9, "Bold*Name")  # markdown-y IGN must be escaped so it can't distort the roster
    storage.set_favorite(9, "Bold*Name")
    out = render.content(111)
    assert "<@9> (Bold\\*Name)" in out  # the asterisk is backslash-escaped


# ---- _is_bot_admin ---------------------------------------------------------
def _interaction(*, manage_guild, guild_id=111, role_ids=()):
    """A tiny stand-in for discord.Interaction with just the attributes _is_bot_admin reads."""
    roles = [SimpleNamespace(id=r) for r in role_ids]
    user = SimpleNamespace(
        guild_permissions=SimpleNamespace(manage_guild=manage_guild), roles=roles
    )
    return SimpleNamespace(user=user, guild_id=guild_id)


def test_is_bot_admin_manage_guild(tmp_path):
    _fresh(tmp_path)
    import bot

    assert bot._is_bot_admin(_interaction(manage_guild=True)) is True


def test_is_bot_admin_via_configured_role(tmp_path):
    _fresh(tmp_path)
    import bot

    storage.set_admin_role(111, 4242)
    # has the configured admin role -> allowed even without Manage Server
    assert bot._is_bot_admin(_interaction(manage_guild=False, role_ids=(4242,))) is True
    # a different role -> denied
    assert bot._is_bot_admin(_interaction(manage_guild=False, role_ids=(99,))) is False


def test_is_bot_admin_no_role_no_perm(tmp_path):
    _fresh(tmp_path)
    import bot

    # no admin role configured and no Manage Server -> denied
    assert bot._is_bot_admin(_interaction(manage_guild=False, role_ids=())) is False


# ---- PagedList never overflows Discord's 2000-char message limit -----------
def test_pagedlist_pages_stay_under_2000_chars():
    from views import PagedList

    # a long list (e.g. a busy /history) whose lines would blow past 2000 chars if not split
    lines = [f"Line {i}: " + ("x" * 120) for i in range(200)]
    view = PagedList(1, lines, title="Big list")
    for i in range(len(view.pages)):
        view.page = i
        assert len(view.content()) <= 2000  # what actually gets sent
    # nothing was dropped: every original line lives on some page
    flat = [ln for page in view.pages for ln in page]
    assert flat == lines


def test_pagedlist_hard_truncates_a_single_giant_line():
    from views import PagedList

    view = PagedList(1, ["y" * 5000], title="Huge")
    assert len(view.content()) <= 2000
