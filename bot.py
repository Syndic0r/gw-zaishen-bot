#!/usr/bin/env python3
"""
Guild Wars 1 Zaishen daily-quest Discord bot - entrypoint.

Multi-tenant: serves many Discord servers at once. Each server's admin runs `/setup #channel` to
choose where the daily message goes (and an optional ping role). The bot posts the day's Guild Wars
daily activities there - the four Zaishen Challenge Quests (Mission / Bounty / Combat / Vanquish),
Wanted by the Shining Blade, the Vanguard quest, and Nicholas Sandford's collection - and keeps that
message pinned to the BOTTOM of the channel (edits it in place while it's last; deletes + reposts at
the bottom if chat pushed it up). The team quests - the four Zaishen quests plus Wanted by the
Shining Blade and the Vanguard quest - carry a toggle button each plus "All" / "Sign off all"; their
per-quest rosters are remembered per server in SQLite and shown on the message, resetting at the
16:00 UTC daily reset (when a fresh set is posted and the server's optional ping role is notified
once). Nicholas Sandford is a solo turn-in, so it's an info-only line (and shows its own 07:00 UTC
reset). A server picks which activities to show with `/config dailies` (all by default).

Admin commands accept either the Manage Server permission or a per-server bot-admin role (/adminrole).

Slash commands:
  /setup #channel [role] - (admin) choose where to post + optional daily ping role
  /disable               - (admin) pause posting in this server (keeps config + data)
  /enable                - (admin) resume posting with the saved config
  /adminrole [role]      - (Manage Server) set/clear a role allowed to use the admin commands
  /config show           - (admin) show this server's settings
  /config dailies        - (admin) choose which daily activities show here
  /daily today           - show today's dailies (ephemeral; works anywhere)
  /daily when <quest>    - the next day a given quest/target is the daily
  /daily upcoming [days] - preview the next few days
  /daily watch|unwatch|watching - opt-in DM reminders when a daily is up
  /history show [days]   - recent days' sign-ups in this server (ephemeral)
  /history clear|enable|disable - (admin) clear stored history / toggle keeping it
  /ign add|remove|favorite|unfavorite|profession|who|clear - your GW1 character names (the favorite shows on the roster)

This module wires Discord together; the pieces live in:
  config.py    - environment/config + shared constants
  zaishen.py   - the rotation domain (which quests are active)
  storage.py   - persistence (per-guild config, message, per-quest signups, IGNs)
  render.py    - the message text
  views.py     - the buttons + the paged-list helper
  commands.py  - the /ign command group
  rotation_live.py - follows the owner-approved rotation file (ROTATION_FILE)
"""

import asyncio
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands

import commands
import config
import render
import rotation_live
import storage
import zaishen
from config import NONE_MENTIONS, ping_mentions
from views import PagedList, ZaishenView

intents = (
    discord.Intents.default()
)  # needs the (non-privileged) guilds intent for join/remove events
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)
tree.add_command(
    commands.ign
)  # /ign add | remove | favorite | unfavorite | profession | who | clear

esc = discord.utils.escape_markdown
# emoji + label for EVERY activity (watches and history can reference any daily, not just the four
# team quests), keyed by activity key.
QT_EMOJI = {a.key: a.emoji for a in zaishen.ACTIVITIES}
QT_LABEL = {a.key: a.label for a in zaishen.ACTIVITIES}
_loop_started = False
# Set when the active rotation changed, so the daily loop refreshes every message right away instead
# of at its next tick.
_wake = asyncio.Event()
_rotation = rotation_live.RotationFile(config.ROTATION_FILE) if config.ROTATION_FILE else None


def _reset_epoch(day):
    """Unix timestamp of the 16:00 UTC reset that *starts* Zaishen day `day` (a date) - i.e. when
    that day's quests go live. Used for Discord <t:...> timestamps in lookups."""
    dt = datetime(day.year, day.month, day.day, zaishen.RESET_HOUR_UTC, tzinfo=timezone.utc)
    return int(dt.timestamp())


# ---- keep-at-bottom loop (per guild) ---------------------------------------
async def refresh_guild(gconf):
    """Post / edit / repost ONE guild's daily message so it stays the LAST message in its channel.

    - New Zaishen day → reset shows a fresh roster and a fresh post (pinging the role once, except on
      the guild's very first post).
    - Same day, our message is already last → edit in place.
    - Same day, something pushed it up → delete it and repost at the bottom (roster is kept; it lives
      in storage, not on the message)."""
    guild_id = gconf["guild_id"]
    channel_id = gconf["channel_id"]
    ping_role_id = gconf["ping_role_id"]
    if not channel_id:
        return
    try:
        ch = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
    except discord.NotFound:
        print(f"guild {guild_id}: channel {channel_id} is gone", flush=True)
        return
    except discord.Forbidden:
        print(f"guild {guild_id}: no access to channel {channel_id}", flush=True)
        return
    except Exception as e:
        print(f"guild {guild_id}: channel error: {e!r}", flush=True)
        return

    # Snapshot + handle the daily rollover under the lock - but do NO network here, so a button click
    # (same lock) is never blocked on Discord I/O and can't hit the 3s interaction deadline. We also
    # read whether today's role ping is still owed: it is derived from a PERSISTED per-guild marker
    # (set only after a successful send), not from the transient `new_day` flag - so if the new-day
    # post fails on the rollover tick, a later tick can still post AND ping rather than silently
    # dropping the ping for the day.
    async with storage.lock:
        new_day, mid, first_ever = storage.begin_day_rollover(guild_id)
        ping_already_done = storage.ping_done_for_today(guild_id)

    content = render.content(guild_id)  # synchronous read of the latest roster
    # only render buttons for the team quests this server shows; if it hides them all, post with none.
    team_keys = [k for k in storage.enabled_daily_keys(guild_id) if k in zaishen.TEAM_KEYS]
    view = ZaishenView(team_keys) if team_keys else None

    # is our message still the last one in the channel? (network - lock NOT held)
    last = None
    try:
        async for m in ch.history(limit=1):
            last = m
    except discord.Forbidden:
        print(
            f"guild {guild_id}: missing perms (need View Channel, Send/Read History, Manage Messages)",
            flush=True,
        )
        return
    except Exception as e:
        print(f"guild {guild_id}: history error: {e!r}", flush=True)
        return

    # suppress=True / suppress_embeds=True strip the wiki-link preview embeds so the post stays compact
    try:
        # same day + our message is still last -> edit in place. On a NEW day we always delete the
        # old (yesterday's) message and post a fresh one at the bottom, so old dailies don't pile up.
        if not new_day and mid and last and last.id == mid:
            msg = await ch.fetch_message(mid)
            await msg.edit(
                content=content, view=view, suppress=True, allowed_mentions=NONE_MENTIONS
            )
        else:
            if mid:
                try:
                    await (await ch.fetch_message(mid)).delete()
                except Exception:
                    pass
            # ping the role on each Zaishen day's first successful post - never on the guild's
            # first-ever post, and at most once per day (the persisted marker, set only after the send
            # below succeeds, guarantees the once-per-day even if an earlier tick's send failed).
            do_ping = bool(ping_role_id and not first_ever and not ping_already_done)
            mentions = ping_mentions(ping_role_id) if do_ping else NONE_MENTIONS
            body = (f"<@&{ping_role_id}>\n" if do_ping else "") + content
            newmsg = await ch.send(body, view=view, allowed_mentions=mentions, suppress_embeds=True)
            async with storage.lock:
                storage.set_message_id(guild_id, newmsg.id)
                # mark the day's ping accounted for AFTER a successful send. On the first-ever post
                # there's no ping (do_ping is False) but we still mark it so we don't ping later today.
                if do_ping or first_ever:
                    storage.mark_ping_done(guild_id)
    except discord.Forbidden:
        print(f"guild {guild_id}: missing permissions to post/edit/delete", flush=True)
    except Exception as e:
        print(f"guild {guild_id}: refresh error: {e!r}", flush=True)


async def notify_watchers():
    """Once per Zaishen day, DM each user whose watched quest (set via `/daily watch`) is today's
    daily. DMs are best-effort - a user with DMs closed is silently skipped.

    Marker ordering is a deliberate trade-off: the "already notified" marker is written BEFORE the
    send loop, under the same lock as the watcher snapshot. If the bot crashes / is restarted partway
    through the loop, the marker is already set, so we do NOT re-run the loop and re-DM the users who
    were already reached. The cost is that watchers not yet reached when a crash hits miss that day's
    DM. We prefer "occasionally miss one DM" over "spam everyone again on a crash loop" - a missed
    opt-in reminder is far less harmful than duplicate DMs. (Unlike the per-guild role PING, which is
    marked only AFTER a successful post precisely because dropping it is the worse outcome there.)"""
    today = zaishen.zaishen_day()
    today_iso = today.isoformat()
    async with storage.lock:
        if storage.get_meta("watch_notified_zday") == today_iso:
            return
        watchers = storage.watchers_for_day(today)
        storage.set_meta("watch_notified_zday", today_iso)
    if not watchers:
        return
    epoch = _reset_epoch(today)
    for uid, quests in watchers:
        try:
            user = client.get_user(uid) or await client.fetch_user(uid)
            lines = [f"👋 A quest you're watching is **today's daily** (resets <t:{epoch}:R>):"]
            for qt, name in quests:
                lines.append(
                    f"{QT_EMOJI.get(qt, '•')} **{QT_LABEL.get(qt, qt)}:** "
                    f"[{name}]({zaishen.wiki_url(name)})"
                )
            lines.append("-# From `/daily watch` - stop with `/daily unwatch`.")
            await user.send("\n".join(lines), suppress_embeds=True)
        except discord.Forbidden:
            pass  # the user doesn't accept DMs - nothing we can do
        except Exception as e:
            print(f"watch DM to {uid} failed: {e!r}", flush=True)


async def daily_loop():
    await client.wait_until_ready()
    while not client.is_closed():
        for gconf in storage.configured_guilds():
            # Bound each guild's refresh so one slow / rate-limited guild can't stall the rest of the
            # round (or wedge the loop). refresh_guild already isolates its own network so this only
            # guards against an unexpectedly slow Discord call; a timeout just skips this guild until
            # the next tick. begin_day_rollover already ran under the lock and is durable, so a
            # timed-out post simply self-heals on the next tick.
            gid = gconf["guild_id"]
            try:
                await asyncio.wait_for(refresh_guild(gconf), timeout=config.GUILD_REFRESH_TIMEOUT)
            except asyncio.TimeoutError:
                print(f"guild {gid}: refresh timed out - skipping until next tick", flush=True)
            except Exception as e:
                print(f"guild {gid}: refresh raised: {e!r}", flush=True)
        try:
            await notify_watchers()
        except Exception as e:
            print(f"notify_watchers error: {e!r}", flush=True)
        try:
            await asyncio.wait_for(_wake.wait(), timeout=max(15, config.CHECK_INTERVAL))
        except asyncio.TimeoutError:
            pass
        _wake.clear()


def _poll_rotation():
    """One look at the approved rotation file; wakes the daily loop when the lists changed."""
    changed, message = _rotation.poll()
    if message:
        print(message, flush=True)
    if changed:
        _wake.set()


async def rotation_watch():
    """Follow ROTATION_FILE: an approval on the owner's page reaches the posted messages within
    ROTATION_POLL seconds plus one refresh round."""
    while not client.is_closed():
        await asyncio.sleep(config.ROTATION_POLL)
        try:
            _poll_rotation()
        except Exception as e:
            print(f"rotation watch error: {e!r}", flush=True)


# ---- permission helpers ----------------------------------------------------
def _is_bot_admin(interaction: discord.Interaction) -> bool:
    """May this member run admin commands? True with Manage Server, or with the server's configured
    bot-admin role (set via /adminrole)."""
    if interaction.user.guild_permissions.manage_guild:
        return True
    gc = storage.get_guild_config(interaction.guild_id)
    role_id = gc["admin_role_id"] if gc else None
    return bool(role_id) and any(r.id == role_id for r in interaction.user.roles)


async def _deny_if_not_admin(interaction: discord.Interaction) -> bool:
    """Reply + return True when the member isn't a bot admin (so the caller can bail out)."""
    if _is_bot_admin(interaction):
        return False
    await interaction.response.send_message(
        "You need the **Manage Server** permission or this server's bot-admin role to do that.",
        ephemeral=True,
    )
    return True


# ---- /daily group: look up + get reminded about the dailies ---------------
daily_grp = app_commands.Group(
    name="daily", description="Guild Wars 1 daily activities - show, look up, get reminded"
)


async def _quest_name_autocomplete(interaction: discord.Interaction, current: str):
    """Suggest any daily quest/area/target/item name (for /daily when and /daily watch)."""
    cur = current.lower()
    return [
        app_commands.Choice(name=n, value=n) for n in zaishen.all_quest_names() if cur in n.lower()
    ][:25]


async def _own_watch_autocomplete(interaction: discord.Interaction, current: str):
    """Suggest the distinct quest names the invoker is currently watching (for /daily unwatch)."""
    cur = current.lower()
    seen = []
    for _qt, name in storage.watches_for(interaction.user.id):
        if name not in seen and cur in name.lower():
            seen.append(name)
    return [app_commands.Choice(name=n, value=n) for n in seen[:25]]


@daily_grp.command(name="today", description="Show today's Guild Wars daily activities")
async def daily_today(interaction: discord.Interaction):
    await interaction.response.send_message(
        render.content(interaction.guild_id),
        ephemeral=True,
        suppress_embeds=True,
        allowed_mentions=NONE_MENTIONS,
    )


@daily_grp.command(name="when", description="When is a given daily quest or target next up?")
@app_commands.describe(quest="The quest / area / bounty target / item to look up")
@app_commands.autocomplete(quest=_quest_name_autocomplete)
async def daily_when(interaction: discord.Interaction, quest: str):
    matches = zaishen.types_with_quest(quest.strip())
    if not matches:
        await interaction.response.send_message(
            f"I don't know a daily called **{esc(quest.strip())}** - pick one from the "
            "suggestions as you type.",
            ephemeral=True,
            allowed_mentions=NONE_MENTIONS,
        )
        return
    today = zaishen.zaishen_day()
    lines = []
    for qt, emoji, label, canonical in matches:
        day = zaishen.next_occurrence(qt, canonical, today)
        link = f"[{canonical}]({zaishen.wiki_url(canonical)})"
        if day == today:
            lines.append(f"{emoji} **{label}:** {link} - it's **today**! 🎉")
        else:
            epoch = _reset_epoch(day)
            lines.append(f"{emoji} **{label}:** {link} - <t:{epoch}:D> (<t:{epoch}:R>)")
    await interaction.response.send_message(
        "\n".join(lines), ephemeral=True, suppress_embeds=True, allowed_mentions=NONE_MENTIONS
    )


@daily_grp.command(name="upcoming", description="Preview the next few days of dailies")
@app_commands.describe(days="How many days ahead to show (1-7, default 3)")
async def daily_upcoming(interaction: discord.Interaction, days: app_commands.Range[int, 1, 7] = 3):
    today = zaishen.zaishen_day()
    blocks = []
    for d in range(1, days + 1):
        day = today + timedelta(days=d)
        lines = [f"📅 **<t:{_reset_epoch(day)}:D>**"]
        for _key, emoji, label, name in zaishen.quests_on(day):
            lines.append(f"{emoji} **{label}:** [{name}]({zaishen.wiki_url(name)})")
        blocks.append("\n".join(lines))
    await interaction.response.send_message(
        "\n\n".join(blocks), ephemeral=True, suppress_embeds=True, allowed_mentions=NONE_MENTIONS
    )


@daily_grp.command(name="watch", description="DM me when a quest is the daily")
@app_commands.describe(quest="The quest/area to be reminded about (covers every cycle it's in)")
@app_commands.autocomplete(quest=_quest_name_autocomplete)
async def daily_watch(interaction: discord.Interaction, quest: str):
    matches = zaishen.types_with_quest(quest.strip())
    if not matches:
        await interaction.response.send_message(
            f"I don't know a daily called **{esc(quest.strip())}** - pick one from the "
            "suggestions as you type.",
            ephemeral=True,
            allowed_mentions=NONE_MENTIONS,
        )
        return
    canonical = matches[0][3]
    added = existed = 0
    full = False
    async with storage.lock:
        for qt, _emoji, _label, name in matches:
            res = storage.add_watch(interaction.user.id, qt, name)
            if res == "added":
                added += 1
            elif res == "exists":
                existed += 1
            elif res == "full":
                full = True
                break
    if full:
        msg = (
            f"You're watching the maximum of {storage.MAX_WATCHES} quests - "
            "remove some with `/daily unwatch` first."
        )
    elif added:
        types = ", ".join(label for _qt, _e, label, _n in matches)
        msg = (
            f"🔔 Watching **{esc(canonical)}** ({types}). I'll DM you when it's the daily.\n"
            "-# Make sure you allow DMs from server members, or I can't reach you."
        )
    else:
        msg = f"You're already watching **{esc(canonical)}**."
    await interaction.response.send_message(msg, ephemeral=True, allowed_mentions=NONE_MENTIONS)


@daily_grp.command(name="unwatch", description="Stop being reminded about a quest")
@app_commands.describe(quest="A quest you're currently watching")
@app_commands.autocomplete(quest=_own_watch_autocomplete)
async def daily_unwatch(interaction: discord.Interaction, quest: str):
    name = quest.strip()
    removed = 0
    async with storage.lock:
        for qt, _emoji, _label, canonical in zaishen.types_with_quest(name):
            if storage.remove_watch(interaction.user.id, qt, canonical):
                removed += 1
    await interaction.response.send_message(
        f"🔕 Stopped watching **{esc(name)}**."
        if removed
        else f"You weren't watching **{esc(name)}**.",
        ephemeral=True,
        allowed_mentions=NONE_MENTIONS,
    )


@daily_grp.command(name="watching", description="List the quests you're watching")
async def daily_watching(interaction: discord.Interaction):
    watches = storage.watches_for(interaction.user.id)
    if not watches:
        await interaction.response.send_message(
            "You're not watching any quests yet - add one with `/daily watch`.",
            ephemeral=True,
        )
        return
    lines = [
        f"{QT_EMOJI.get(qt, '•')} **{QT_LABEL.get(qt, qt)}:** {esc(name)}" for qt, name in watches
    ]
    view = PagedList(interaction.user.id, lines, title=f"You're watching ({len(watches)})")
    await interaction.response.send_message(
        view.content(), view=view, ephemeral=True, allowed_mentions=NONE_MENTIONS
    )


tree.add_command(daily_grp)


@tree.command(name="setup", description="Choose the channel for the daily Zaishen message (admin)")
@app_commands.describe(
    channel="Channel to post the daily Zaishen message in",
    ping_role="Optional role to ping once a day when the new quests are posted",
)
@app_commands.guild_only()
async def setup_cmd(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
    ping_role: discord.Role = None,
):
    if await _deny_if_not_admin(interaction):
        return
    perms = channel.permissions_for(interaction.guild.me)
    needed = [
        ("View Channel", perms.view_channel),
        ("Send Messages", perms.send_messages),
        ("Embed Links", perms.embed_links),
        ("Read Message History", perms.read_message_history),
        ("Manage Messages", perms.manage_messages),
    ]
    missing = [name for name, ok in needed if not ok]
    if missing:
        await interaction.response.send_message(
            f"I'm missing permissions in {channel.mention}: **{', '.join(missing)}**.\n"
            "Grant those (Manage Messages lets me keep the message pinned to the bottom) and run "
            "`/setup` again.",
            ephemeral=True,
        )
        return

    async with storage.lock:
        storage.set_guild_config(
            interaction.guild_id, channel.id, ping_role.id if ping_role else None
        )
    await interaction.response.send_message(
        f"✅ Set up - I'll post the daily activities in {channel.mention}"
        + (f" and ping {ping_role.mention} at each daily reset." if ping_role else ".")
        + " It'll appear in a moment.",
        ephemeral=True,
        allowed_mentions=NONE_MENTIONS,
    )
    # post right away rather than waiting for the next loop tick
    gconf = storage.get_guild_config(interaction.guild_id)
    if gconf:
        try:
            await refresh_guild(gconf)
        except Exception as e:
            print(f"setup refresh error: {e!r}", flush=True)


@tree.command(name="disable", description="Stop posting the daily Zaishen message here (admin)")
@app_commands.guild_only()
async def disable_cmd(interaction: discord.Interaction):
    if await _deny_if_not_admin(interaction):
        return
    async with storage.lock:
        gconf = storage.get_guild_config(interaction.guild_id)
        mid = storage.message_id(interaction.guild_id)
        existed = storage.disable_guild(interaction.guild_id)
    # best-effort: remove the now-orphaned message so it doesn't sit there going stale
    if existed and gconf and gconf["channel_id"] and mid:
        try:
            ch = client.get_channel(gconf["channel_id"]) or await client.fetch_channel(
                gconf["channel_id"]
            )
            await (await ch.fetch_message(mid)).delete()
        except Exception:
            pass
    await interaction.response.send_message(
        "🛑 Stopped posting here. Run `/enable` to resume (or `/setup` to change the channel)."
        if existed
        else "I wasn't set up in this server.",
        ephemeral=True,
    )


@tree.command(name="enable", description="Resume posting the daily Zaishen message here (admin)")
@app_commands.guild_only()
async def enable_cmd(interaction: discord.Interaction):
    if await _deny_if_not_admin(interaction):
        return
    async with storage.lock:
        status = storage.enable_guild(interaction.guild_id)
        gconf = storage.get_guild_config(interaction.guild_id)
    if status == "absent":
        await interaction.response.send_message(
            "This server isn't set up yet - run `/setup #channel` first.", ephemeral=True
        )
        return
    if status == "already":
        await interaction.response.send_message(
            "I'm already posting here. Use `/disable` to stop.", ephemeral=True
        )
        return
    await interaction.response.send_message(
        "▶️ Resumed - the daily Zaishen message will reappear in a moment.",
        ephemeral=True,
        allowed_mentions=NONE_MENTIONS,
    )
    try:
        await refresh_guild(gconf)
    except Exception as e:
        print(f"enable refresh error: {e!r}", flush=True)


@tree.command(
    name="adminrole", description="Set a role allowed to manage me (besides Manage Server)"
)
@app_commands.describe(role="Role that may run my admin commands - leave empty to clear it")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def adminrole_cmd(interaction: discord.Interaction, role: discord.Role = None):
    # only true server admins (Manage Server) decide who else gets admin. default_permissions is just
    # a UI hint a server owner can override, so re-check server-side (and NOT via the bot-admin role -
    # a bot-admin must not be able to promote others).
    if not interaction.user.guild_permissions.manage_guild:
        await interaction.response.send_message(
            "Only members with **Manage Server** can change the bot-admin role.", ephemeral=True
        )
        return
    async with storage.lock:
        storage.set_admin_role(interaction.guild_id, role.id if role else None)
    await interaction.response.send_message(
        f"✅ Members with {role.mention} can now use my admin commands (Manage Server still works)."
        if role
        else "✅ Cleared the bot-admin role - only Manage Server grants admin now.",
        ephemeral=True,
        allowed_mentions=NONE_MENTIONS,
    )


# ---- /history group --------------------------------------------------------
# Subcommand groups can't set per-subcommand default permissions, so the group is visible to all and
# the mutating subcommands gate themselves (Manage Server or the bot-admin role) at runtime.
history = app_commands.Group(
    name="history", description="Past Zaishen sign-ups in this server", guild_only=True
)


@history.command(name="show", description="Show recent days' Zaishen sign-ups in this server")
@app_commands.describe(days="How many recent days with sign-ups to show (1-30, default 7)")
async def history_show(interaction: discord.Interaction, days: app_commands.Range[int, 1, 30] = 7):
    hist = storage.signup_history(interaction.guild_id, days)
    if not hist:
        await interaction.response.send_message(
            "No sign-ups recorded in this server yet.", ephemeral=True
        )
        return
    igns = storage.favorites_for(
        {u for _z, quests in hist for _qt, _name, ups in quests for u in ups}
    )

    def who(uid):
        name = igns.get(uid)
        return f"<@{uid}> ({esc(name)})" if name else f"<@{uid}>"

    lines = []
    for zday, quests in hist:
        lines.append(f"📅 **{zday}**")
        for qt, name, ups in quests:
            lines.append(f"{QT_EMOJI.get(qt, '•')} {esc(name)} - " + ", ".join(who(u) for u in ups))
    view = PagedList(
        interaction.user.id, lines, title=f"Zaishen sign-up history ({len(hist)} day(s))", per=16
    )
    await interaction.response.send_message(
        view.content(), view=view, ephemeral=True, allowed_mentions=NONE_MENTIONS
    )


@history.command(name="clear", description="Delete stored past sign-ups in this server (admin)")
async def history_clear(interaction: discord.Interaction):
    if await _deny_if_not_admin(interaction):
        return
    async with storage.lock:
        n = storage.clear_history(interaction.guild_id)
    await interaction.response.send_message(
        f"🗑️ Cleared sign-up history ({n} past day(s)). Today's roster is untouched."
        if n
        else "No past sign-up history to clear.",
        ephemeral=True,
    )


@history.command(name="enable", description="Keep past days' sign-ups for /history show (admin)")
async def history_enable(interaction: discord.Interaction):
    if await _deny_if_not_admin(interaction):
        return
    async with storage.lock:
        status = storage.set_history_retention(interaction.guild_id, True)
    await interaction.response.send_message(
        {
            "absent": "Set up the bot first with `/setup #channel`.",
            "already": "History is already being kept.",
            "changed": "✅ I'll keep past days' sign-ups - view them with `/history show`.",
        }[status],
        ephemeral=True,
    )


@history.command(name="disable", description="Stop keeping past sign-ups; purge them daily (admin)")
async def history_disable(interaction: discord.Interaction):
    if await _deny_if_not_admin(interaction):
        return
    async with storage.lock:
        status = storage.set_history_retention(interaction.guild_id, False)
    await interaction.response.send_message(
        {
            "absent": "Set up the bot first with `/setup #channel`.",
            "already": "History is already off.",
            "changed": "✅ I'll stop keeping history - past days are purged at each daily reset. "
            "Use `/history clear` to remove what's already stored.",
        }[status],
        ephemeral=True,
    )


tree.add_command(history)


# ---- /config group ---------------------------------------------------------
config_grp = app_commands.Group(
    name="config", description="This server's GW Zaishen settings", guild_only=True
)


@config_grp.command(name="show", description="Show this server's bot configuration (admin)")
async def config_show(interaction: discord.Interaction):
    if await _deny_if_not_admin(interaction):
        return
    gc = storage.get_guild_config(interaction.guild_id)
    if not gc or gc["channel_id"] is None:
        await interaction.response.send_message(
            "This server isn't set up yet - run `/setup #channel` first.", ephemeral=True
        )
        return
    ping = f"<@&{gc['ping_role_id']}>" if gc["ping_role_id"] else "_none_"
    admin = f"<@&{gc['admin_role_id']}>" if gc["admin_role_id"] else "_Manage Server only_"
    shown = storage.enabled_daily_keys(interaction.guild_id)
    if len(shown) == len(zaishen.ACTIVITY_KEYS):
        dailies = "all"
    else:
        dailies = ", ".join(a.label for a in zaishen.ACTIVITIES if a.key in set(shown))
    lines = [
        "**This server's GW Zaishen settings**",
        f"• Channel: <#{gc['channel_id']}>",
        f"• Daily ping role: {ping}",
        f"• Bot-admin role: {admin}",
        f"• Status: {'✅ posting' if gc['enabled'] else '⏸️ paused (use `/enable`)'}",
        f"• Sign-up history: {'kept' if gc['keep_history'] else 'not kept (purged each reset)'}",
        f"• Dailies shown: {dailies} (change with `/config dailies`)",
    ]
    await interaction.response.send_message(
        "\n".join(lines), ephemeral=True, allowed_mentions=NONE_MENTIONS
    )


class DailyPickerView(discord.ui.View):
    """Ephemeral admin picker for which daily activities this server shows. A single multi-select
    lists every activity, pre-checked to the current choice; only the invoker can use it. Saving
    stores the choice and reposts the daily message so it updates right away."""

    def __init__(self, author_id: int, guild_id: int, enabled_keys):
        super().__init__(timeout=180)
        self.author_id = author_id
        self.guild_id = guild_id
        on = set(enabled_keys)
        options = [
            discord.SelectOption(label=a.label, value=a.key, emoji=a.emoji, default=a.key in on)
            for a in zaishen.ACTIVITIES
        ]
        self.select = discord.ui.Select(
            placeholder="Pick the dailies to show here",
            min_values=1,  # at least one - an empty daily message would be pointless
            max_values=len(options),
            options=options,
        )
        self.select.callback = self._on_select
        self.add_item(self.select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This menu isn't yours.", ephemeral=True)
            return False
        return True

    async def _on_select(self, interaction: discord.Interaction):
        chosen = set(self.select.values)
        async with storage.lock:
            storage.set_dailies(self.guild_id, chosen)
            gconf = storage.get_guild_config(self.guild_id)
        shown = [a.label for a in zaishen.ACTIVITIES if a.key in chosen]
        all_on = len(chosen) == len(zaishen.ACTIVITY_KEYS)
        self.select.disabled = True
        await interaction.response.edit_message(
            content=(
                "✅ Now showing **all dailies**."
                if all_on
                else "✅ Now showing: " + ", ".join(shown) + "."
            )
            + "\n-# The daily message updates in a moment.",
            view=self,
        )
        # repost right away rather than waiting for the next loop tick
        if gconf and gconf["enabled"] and gconf["channel_id"]:
            try:
                await refresh_guild(gconf)
            except Exception as e:
                print(f"config dailies refresh error: {e!r}", flush=True)


@config_grp.command(name="dailies", description="Choose which daily activities show here (admin)")
async def config_dailies(interaction: discord.Interaction):
    if await _deny_if_not_admin(interaction):
        return
    enabled = storage.enabled_daily_keys(interaction.guild_id)
    view = DailyPickerView(interaction.user.id, interaction.guild_id, enabled)
    await interaction.response.send_message(
        "**Which dailies should show in this server?**\n"
        "All are shown by default. Deselect any you want to hide - the team quests (the four Zaishen "
        "quests plus Shining Blade and Vanguard) keep their sign-up buttons; Nicholas Sandford is an "
        "info-only line.",
        view=view,
        ephemeral=True,
    )


tree.add_command(config_grp)


# ---- guild lifecycle -------------------------------------------------------
@client.event
async def on_guild_join(guild: discord.Guild):
    """Greet a new server and point an admin at /setup. Best-effort - picks the system channel, else
    the first channel the bot can talk in."""
    target = guild.system_channel
    if not (target and target.permissions_for(guild.me).send_messages):
        target = next(
            (c for c in guild.text_channels if c.permissions_for(guild.me).send_messages), None
        )
    if target:
        try:
            await target.send(
                "👋 Thanks for adding **GW Zaishen**!\n"
                "An admin: run `/setup #channel` to choose where I post the daily activities "
                "(optionally with a role to ping at each reset). Anyone can use `/daily today`, "
                "`/daily when`, and `/daily watch` for DM reminders.",
                allowed_mentions=NONE_MENTIONS,
            )
        except Exception:
            pass


@client.event
async def on_guild_remove(guild: discord.Guild):
    """Removed from a server → purge that server's data (config, pinned message, sign-ups)."""
    async with storage.lock:
        storage.delete_guild(guild.id)
    print(f"left guild {guild.id}; purged its data", flush=True)


@client.event
async def on_ready():
    global _loop_started
    storage.init()
    client.add_view(ZaishenView())  # re-attach persistent buttons after a restart

    # Sync commands GLOBALLY only (works in every server; ~1h to propagate). This already covers
    # every guild, including the home guild. We must NOT also copy the commands into a specific guild
    # (the old `copy_global_to` + guild sync) - that registers a SECOND, guild-scoped copy, so Discord
    # shows every command TWICE in that guild. If a home guild is configured, clear any such leftover
    # guild-scoped copies so only the (authoritative) global set remains.
    try:
        synced = await tree.sync()
        print(f"Synced {len(synced)} GLOBAL command(s) (may take ~1h to appear)", flush=True)
        if config.GUILD_ID:
            guild = discord.Object(id=int(config.GUILD_ID))
            tree.clear_commands(guild=guild)
            cleared = await tree.sync(guild=guild)
            print(
                f"Cleared guild-scoped command copies in guild {config.GUILD_ID} "
                f"(now {len(cleared)} guild commands; global set is authoritative)",
                flush=True,
            )
    except Exception as e:
        print(f"COMMAND SYNC ERROR: {e!r}", flush=True)

    if not _loop_started:
        _loop_started = True
        if _rotation:
            _poll_rotation()  # load approved lists before the first post
            client.loop.create_task(rotation_watch())
        client.loop.create_task(daily_loop())
        print(
            f"Daily loop started (every {max(15, config.CHECK_INTERVAL)}s across configured servers)",
            flush=True,
        )

    print(f"Logged in as {client.user}", flush=True)


if __name__ == "__main__":
    if not config.TOKEN:
        raise SystemExit("DISCORD_BOT_TOKEN is not set (see gw-zaishen-bot.conf.example).")
    client.run(config.TOKEN)
