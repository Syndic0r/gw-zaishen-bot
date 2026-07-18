"""
Discord UI: the persistent per-mission sign-up buttons on the daily message.

Rows 0-1: one toggle button per team quest a server shows - the four Zaishen quests
       (🗺️ Mission / 🎯 Bounty / ⚔️ Combat / 💀 Vanquish) on row 0, the two other group dailies
       (🗡️ Shining Blade / 🛡️ Vanguard) on row 1. Tap to sign up for that quest, tap again to sign
       off just that one. Nicholas Sandford is a solo turn-in, so it stays an info-only line (no
       button).
Row 2: ✅ All (sign up for every team quest shown) and 🧹 Sign off all (clear yourself from all).

All buttons have stable custom_ids so the view is persistent (re-attached on startup via add_view),
i.e. it keeps working across bot restarts. A per-message view only carries the buttons for the
quests that server shows; the startup add_view registers all of them so every custom_id still routes.
"""

import discord

import render
import storage
import zaishen
from config import NONE_MENTIONS

QUEST_PREFIX = "zaishen:q:"
ALL_ID = "zaishen:all"
OFFALL_ID = "zaishen:offall"


class PagedList(discord.ui.View):
    """Ephemeral Prev/Next pager over a list of pre-formatted lines; only the invoker can page it."""

    # Discord rejects any message content over 2000 characters, so paginate by BOTH a line cap and a
    # character budget (leaving room for the title/counter line the content() method prepends). This
    # keeps long lists - a busy /history, /ign who, or /zaishen watching - from ever overflowing.
    MAX_CHARS = 1800

    def __init__(self, author_id: int, lines, title="List", per: int = 15):
        super().__init__(timeout=120)
        self.author_id = author_id
        self.title = title
        self.pages = self._paginate(lines, per, self.MAX_CHARS)
        self.page = 0

    @staticmethod
    def _paginate(lines, per, max_chars):
        pages, cur, cur_len = [], [], 0
        for ln in lines:
            if (
                len(ln) > max_chars
            ):  # a single over-long line: hard-truncate so it can still be sent
                ln = ln[: max_chars - 1] + "…"
            # start a new page when this line would blow the line cap or the char budget
            if cur and (len(cur) >= per or cur_len + len(ln) + 1 > max_chars):
                pages.append(cur)
                cur, cur_len = [], 0
            cur.append(ln)
            cur_len += len(ln) + 1  # +1 for the newline that joins it
        if cur:
            pages.append(cur)
        return pages or [["(none)"]]

    def content(self):
        return f"**{self.title}** - page {self.page + 1}/{len(self.pages)}\n" + "\n".join(
            self.pages[self.page]
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This menu isn't yours.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="◀ Prev", style=discord.ButtonStyle.secondary)
    async def prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = (self.page - 1) % len(self.pages)
        await interaction.response.edit_message(
            content=self.content(), view=self, allowed_mentions=NONE_MENTIONS
        )

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary)
    async def nxt(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = (self.page + 1) % len(self.pages)
        await interaction.response.edit_message(
            content=self.content(), view=self, allowed_mentions=NONE_MENTIONS
        )


class ZaishenView(discord.ui.View):
    """Persistent (timeout=None) view backed by the per-mission roster in storage.

    `team_keys` limits which team-quest buttons are rendered (a server can hide some). None = all
    four - which is what the startup add_view registers so every custom_id keeps routing."""

    def __init__(self, team_keys=None):
        super().__init__(timeout=None)
        shown = set(team_keys) if team_keys is not None else set(zaishen.TEAM_KEYS)
        team = [a for a in zaishen.ACTIVITIES if a.team]
        # Row by position in the full team list (4 per row): Zaishen quests on row 0, the extra group
        # dailies on row 1. Using the full-list index keeps that grouping stable no matter which
        # quests a server has hidden. Discord allows up to 5 buttons per row.
        for i, a in enumerate(team):
            if a.key not in shown:
                continue
            btn = discord.ui.Button(
                emoji=a.emoji,
                label=a.short,
                style=discord.ButtonStyle.secondary,
                custom_id=f"{QUEST_PREFIX}{a.key}",
                row=i // 4,
            )
            btn.callback = self._quest_cb(a.key)
            self.add_item(btn)

        # the action buttons sit on their own row below every quest row
        action_row = (len(team) - 1) // 4 + 1
        all_btn = discord.ui.Button(
            emoji="✅",
            label="All",
            style=discord.ButtonStyle.success,
            custom_id=ALL_ID,
            row=action_row,
        )
        all_btn.callback = self._all_cb
        self.add_item(all_btn)

        off_btn = discord.ui.Button(
            emoji="🧹",
            label="Sign off all",
            style=discord.ButtonStyle.secondary,
            custom_id=OFFALL_ID,
            row=action_row,
        )
        off_btn.callback = self._offall_cb
        self.add_item(off_btn)

    async def _with_today(self, interaction: discord.Interaction, op):
        """Run a roster mutation for today's Zaishen day under the lock, then re-render. `op` is called
        as op(guild_id, zday, user_id) while the lock is held. Centralizes the shared
        lock / today / re-render dance for every button so it stays consistent."""
        async with storage.lock:
            zday = zaishen.zaishen_day().isoformat()
            storage.ensure_daily(zday)
            op(interaction.guild_id, zday, interaction.user.id)
        await self._rerender(interaction)

    # one toggle callback per quest (closure over the quest type)
    def _quest_cb(self, quest_type):
        async def cb(interaction: discord.Interaction):
            await self._with_today(
                interaction,
                lambda gid, zday, uid: storage.toggle(gid, zday, quest_type, uid),
            )

        return cb

    async def _all_cb(self, interaction: discord.Interaction):
        # "All" covers only the team quests this server actually shows.
        keys = [
            k for k in storage.enabled_daily_keys(interaction.guild_id) if k in zaishen.TEAM_KEYS
        ]
        await self._with_today(
            interaction, lambda gid, zday, uid: storage.sign_all(gid, zday, uid, keys)
        )

    async def _offall_cb(self, interaction: discord.Interaction):
        await self._with_today(interaction, storage.sign_off_all)

    async def _rerender(self, interaction: discord.Interaction):
        # NB: named `_rerender`, not `_refresh` - discord.ui.View has an internal `_refresh()` that it
        # calls during component handling; overriding that name shadowed it (caused a "coroutine never
        # awaited" warning and broke discord's own view refresh).
        # Render fresh AFTER releasing the lock (render reads state synchronously, so it reflects
        # other people's near-simultaneous clicks) and edit in place - this also acks the click.
        try:
            await interaction.response.edit_message(
                content=render.content(interaction.guild_id),
                view=self,
                suppress_embeds=True,
                allowed_mentions=NONE_MENTIONS,
            )
        except Exception as e:
            print(f"toggle edit error: {e!r}", flush=True)
            # The edit_message above already consumed interaction.response, so a second
            # response.send_message would also fail. Use the followup webhook so the user still gets
            # an ephemeral acknowledgement that their click was recorded.
            try:
                await interaction.followup.send("✅ Updated.", ephemeral=True)
            except Exception:
                pass
