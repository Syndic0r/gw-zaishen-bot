# GW Zaishen

A small Discord bot that posts **Guild Wars 1**'s daily activities - the four **Zaishen Challenge
Quests** (Mission · Bounty · Combat · Vanquish), **Wanted by the Shining Blade**, the **Vanguard
quest**, and **Nicholas Sandford**'s collection - and keeps the message pinned to the bottom of a
channel, with per-quest sign-up buttons on the group quests so your crew can say who's up for
today's run.

**→ [gw-zaishen-bot.duckdns.org](https://gw-zaishen-bot.duckdns.org/)** - what it does + add it to your server.

This repository holds the **bot's source code**, published so anyone can read and audit it. It's the
part of the project that runs in Discord; the website and deployment live elsewhere.

## What it does

- Covers every daily on the [wiki's Daily activities](https://wiki.guildwars.com/wiki/Daily_activities)
  page; each server chooses which to show with `/config dailies` (all by default).
- Computes them **offline** from the verified rotation cycles in [`zaishen.py`](zaishen.py) - no
  scraping, no external API. Most dailies change at **16:00 UTC** (fixed, no DST), matching the
  in-game Zaishen reset; Nicholas Sandford changes at **07:00 UTC**.
- Posts one message per server in the channel an admin picks with `/setup`, and **keeps it as the
  most recent message** (edits in place, reposts at the bottom if chat pushes it up).
- **Per-mission sign-up** on the six group quests (the four Zaishen quests plus Shining Blade and
  Vanguard) - one toggle button per quest (🗺️🎯⚔️💀🗡️🛡️), plus ✅ All and 🧹 Sign off all; each
  shows its own roster. Nicholas Sandford is a solo turn-in, so it's an info-only line.
- Remembers rosters (with timestamps) per server in SQLite; `/history` looks back over past days.
- **Lookups + reminders** - `/daily when` finds the next day a quest is the daily, `/daily
  upcoming` previews the coming days, and `/daily watch` DMs you when a daily you care about is up
  (covers all activities, not just the Zaishen quests).
- Optional self-declared GW1 character names via `/ign` (a GW1 account has several; pick a favorite,
  with an optional profession, to show next to your handle on the roster).
- No privileged intents, no message reading, no analytics - it only posts in one channel and manages
  its own message.

## Commands

| Command | Who | What |
|---|---|---|
| `/daily today` | anyone | Show today's dailies (ephemeral) |
| `/daily when <quest>` | anyone | The next day a given quest/area/target is the daily |
| `/daily upcoming [days]` | anyone | Preview the next few days (1-7, default 3) |
| `/daily watch\|unwatch\|watching` | anyone | Opt in to a DM when a daily is up |
| `/history show [days]` | anyone | Recent days' sign-ups in this server |
| `/ign add\|remove\|favorite\|unfavorite\|profession\|who\|clear` | anyone | Register your GW1 character names (optional profession); pick a favorite to show on the roster |
| `/setup #channel [role]` | admin | Choose the post channel + optional daily ping role |
| `/config show` | admin | Show this server's settings |
| `/config dailies` | admin | Choose which daily activities show in this server |
| `/enable` · `/disable` | admin | Resume / pause posting in this server |
| `/history clear\|enable\|disable` | admin | Clear stored history / toggle keeping it |
| `/adminrole [role]` | Manage Server | Let a role use the admin commands |

"admin" = **Manage Server** or the role set via `/adminrole`.

## Run it yourself

```bash
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
cp gw-zaishen-bot.conf.example my.conf      # fill in DISCORD_BOT_TOKEN
set -a && . ./my.conf && set +a
./venv/bin/python bot.py
```

Then invite the bot and run `/setup #channel` in your server. Required channel permissions: View
Channel, Send Messages, Embed Links, Read Message History, Manage Messages.

### Tests

The rotation is validated against every dated day of the [Guild Wars Wiki](https://wiki.guildwars.com/wiki/Daily_activities)
cycle tables, snapshotted in [`tests/wiki_rotation.json`](tests/wiki_rotation.json):

```bash
./venv/bin/pip install -r requirements-dev.txt
./venv/bin/python -m pytest -q
```

To compare against the live wiki, or refresh the snapshot after a rotation change:

```bash
python3 tests/wiki_rotation.py --check
python3 tests/wiki_rotation.py
```

## Modules

| File | Responsibility |
|---|---|
| [`bot.py`](bot.py) | entrypoint - Discord client, the per-server keep-at-bottom loop, the slash commands |
| [`zaishen.py`](zaishen.py) | rotation domain - which quests are active (pure, no deps) |
| [`rotation_live.py`](rotation_live.py) | follows an approved rotation file (`ROTATION_FILE`) while the bot runs |
| [`rotation_sync.py`](rotation_sync.py) | compares the lists with the wiki and lets an owner approve changes (runs outside the bot) |
| [`storage.py`](storage.py) | persistence (SQLite) - per-guild config, message, signups, history, IGNs |
| [`render.py`](render.py) | the daily message text |
| [`views.py`](views.py) | the per-mission buttons + the paged-list helper |
| [`commands.py`](commands.py) | the `/ign` command group |
| [`config.py`](config.py) | environment/config + shared constants |

## License

[MIT](LICENSE). Not affiliated with or endorsed by ArenaNet or NCSOFT. Guild Wars is a trademark of
NCSOFT Corporation; this is a fan-made tool.
