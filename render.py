"""Builds the daily message text: each daily activity a server shows, with a sign-up roster on the
team quests (the four Zaishen Challenge Quests plus Wanted by the Shining Blade and the Vanguard
quest). Nicholas Sandford is a solo turn-in, so it's an info-only line. Which activities appear is
per-server (see `storage.enabled_daily_keys`); all are shown by default."""

from datetime import datetime, timezone

import discord

import storage
import zaishen


def _day_start_epoch(day):
    """Unix timestamp of the 16:00 UTC reset that STARTS Zaishen day `day` (a date) - i.e. when that
    day's quests went live. Derived from `day` itself rather than `next_reset() - 86400` arithmetic, so
    the displayed date always matches the day whose quests we render."""
    dt = datetime(day.year, day.month, day.day, zaishen.RESET_HOUR_UTC, tzinfo=timezone.utc)
    return int(dt.timestamp())


def content(guild_id=None):
    """The daily message body - header + each shown activity (wiki-linked), with a roster on the team
    quests.

    With a `guild_id`, only that server's enabled activities appear, the team quests carry their
    roster, and the sign-up footer is shown (the pinned message, and `/zaishen today` in a server).
    Without one (e.g. `/zaishen today` in a DM), every activity is shown and there are no rosters."""
    now = datetime.now(timezone.utc)
    day = zaishen.zaishen_day()  # the 16:00 Zaishen day - governs the header date + next reset
    zday = day.isoformat()
    day_epoch = _day_start_epoch(day)  # 16:00 UTC reset that started today's Zaishen day
    reset_epoch = int(zaishen.next_reset().timestamp())  # the upcoming reset
    enabled = set(
        storage.enabled_daily_keys(guild_id) if guild_id is not None else zaishen.ACTIVITY_KEYS
    )
    team = set(zaishen.TEAM_KEYS)
    signs = storage.signups(guild_id, zday) if guild_id is not None else {}
    igns = storage.favorites_for({u for ups in signs.values() for u in ups})

    def who(uid):
        fav = igns.get(uid)  # (favorite character name, profession_or_None), or None -> handle only
        if not fav:
            return f"<@{uid}>"
        name, prof = fav
        # escape the user-supplied IGN so markdown in it can't distort the roster; the message is
        # sent with allowed_mentions=none, so any mention-like text in it never pings either.
        label = discord.utils.escape_markdown(name)
        if prof:
            label += f", {prof}"
        return f"<@{uid}> ({label})"

    lines = [
        "# ⚔️ Guild Wars - Daily Activities",
        f"📅 **<t:{day_epoch}:D>** · next reset <t:{reset_epoch}:R>",
        "",
    ]
    shown_team = False
    # resolve each activity in its own current period (so Sandford tracks its 07:00 flip), then keep
    # only the ones this server shows, preserving canonical display order.
    for key, emoji, label, name in zaishen.current_quests(now):
        if key not in enabled:
            continue
        line = f"{emoji} **{label}:** [{name}]({zaishen.wiki_url(name)})"
        # the header's "next reset" is the 16:00 UTC one; an activity on a different clock (Nicholas
        # Sandford at 07:00) shows its own next reset inline so the countdown isn't misleading.
        reset_hour = zaishen.RESET_HOUR[key]
        if reset_hour != zaishen.RESET_HOUR_UTC:
            own_reset = int(zaishen.next_reset(now, reset_hour).timestamp())
            line += f" · resets <t:{own_reset}:R>"
        lines.append(line)
        if guild_id is None or key not in team:
            continue  # info-only dailies (and the DM view) get no roster line
        shown_team = True
        ups = signs.get(key, [])
        if ups:
            lines.append(f"   └ up ({len(ups)}): " + ", ".join(who(u) for u in ups))
        else:
            lines.append("   └ _nobody yet_")

    if guild_id is not None and shown_team:
        lines.append("")
        lines.append("-# Tap a quest to sign up • ✅ All for everything • 🧹 to sign off all.")
    return "\n".join(lines)
