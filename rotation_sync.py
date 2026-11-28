#!/usr/bin/env python3
"""Compare the bot's rotation lists with the Guild Wars Wiki and let the owner approve changes.

Runs on the host, daily, from gw-zaishen-rotation-sync.timer (stdlib only, never inside the bot):

1. Fetch the wiki's current-cycle tables (Zaishen Mission, Bounty, Combat, Vanquish, Nicholas
   Sandford: the ordered list plus every date each entry is or was active) and the dated Daily
   activities table (all seven dailies).
2. Build candidate lists from them and run fixed checks: entries parsed at all, no wiki markup in a
   name, every wiki date fits the parsed order (a dropped or extra row breaks this), and the Daily
   activities table agrees. Wanted by the Shining Blade and the Vanguard quest have no dated full
   list on the wiki, so they are only checked against the Daily activities table.
3. Compare with the lists the bot uses right now (zaishen.py plus any approved rotation file).
4. Same: done. Different, or a check failed: create an ask on the owner's page (which pushes a
   notification) with the check results, a diff of each changed list and the next 14 days that
   would change, then wait for the answer.
5. "Take the new lists": write the changed cycles into the approved rotation file, which the bot
   follows within seconds (rotation_live.py). Reject: remember the proposal and never ask it again.
   A failed check offers no "take" at all.

Usage:
    rotation_sync.py run      the timer's job (needs CLAUDE_MEMORY_URL and CLAUDE_MEMORY_TOKEN)
    rotation_sync.py check    print the report for the live wiki, ask nothing (exit 1 if it differs)

Environment: CLAUDE_MEMORY_URL (the memory server's /mcp URL), CLAUDE_MEMORY_TOKEN,
ROTATION_STATE_DIR (default /var/lib/gw-zaishen-rotation), ROTATION_LIVE_FILE (default
<state dir>/live/rotation.json, the file the bot reads).
"""

import argparse
import difflib
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import zaishen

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
# Activities without a dated full list on the wiki: checked against Daily activities only.
DAILY_ONLY = ["shining_blade", "vanguard"]
# Column order of the Daily activities table after its Date column.
DAILY_COLUMNS = ["mission", "bounty", "combat", "vanquish", "shining_blade", "vanguard", "sandford"]
LABEL = {a.key: a.label for a in zaishen.ACTIVITIES}
PREVIEW_DAYS = 14
ASK_EXPIRES_HOURS = 72
POLL_SECONDS = 30
MAX_BODY = 19000  # the asks page takes 20000
TAKE = "take"


def log(msg):
    print(msg, flush=True)


# ---- wiki --------------------------------------------------------------------------------------
def _api(page, prop):
    query = urllib.parse.urlencode(
        {"action": "parse", "page": page, "prop": prop, "format": "json", "formatversion": 2}
    )
    req = urllib.request.Request(f"{API}?{query}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)["parse"][prop]


def parse_cycle_table(wikitext):
    """[(name, [iso dates]), ...] from the FIRST table on a /cycles page (the current cycle)."""
    start = wikitext.find("{|")
    if start < 0:
        return []
    end = wikitext.find("|}", start)
    table = wikitext[start : end if end >= 0 else len(wikitext)]
    rows = []
    for row in re.split(r"\n\|-[^\n]*\n", table)[1:]:
        link = re.search(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", row)
        if not link:
            continue
        name = (link.group(2) or link.group(1)).strip()
        cells = row.split("\n", 1)[1] if "\n" in row else ""
        dates = set()
        for y, m, d in re.findall(r"(?<![\d-])(\d\d)-(\d\d)-(\d\d)(?![\d-])", cells):
            try:
                dates.add(date(2000 + int(y), int(m), int(d)).isoformat())
            except ValueError:
                continue
        rows.append((name, sorted(dates)))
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
            day = datetime.strptime(cells[0], "%d %B %Y").date()
        except ValueError:
            continue
        out[day.isoformat()] = dict(zip(DAILY_COLUMNS, cells[1:]))
    return out


def fetch_snapshot():
    """The wiki's rotation data: {"cycles": {key: {"names", "dates"}}, "daily": {iso: {key: name}}}.
    Parsing never raises on odd content; the checks in evaluate() judge what came out."""
    cycles = {}
    for key, page in CYCLE_PAGES.items():
        rows = parse_cycle_table(_api(page, "wikitext"))
        cycles[key] = {"names": [n for n, _ in rows], "dates": [d for _, d in rows]}
        time.sleep(1)  # be polite to the wiki
    return {"cycles": cycles, "daily": parse_daily_table(_api("Daily activities", "text"))}


def same_name(key, ours, wiki):
    """The Daily activities table abbreviates some names: Vanguard quests drop their
    "Vanguard Rescue: Save the" style prefix and Sandford's items are plural."""
    ours, wiki = ours.casefold(), wiki.casefold()
    if key == "vanguard":
        return ours.endswith(wiki)
    if key == "sandford":
        return wiki in (ours, ours + "s")
    return ours == wiki


# ---- rotation math on plain lists --------------------------------------------------------------
def quest(names, anchor, day):
    return names[(anchor + (day - zaishen.EPOCH).days) % len(names)]


def effective_rotation(live_file):
    """{key: (names, anchor)} exactly as the bot runs it: built-ins plus a valid approved file."""
    override = None
    try:
        override = zaishen.load_rotation_file(live_file)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        log(f"approved rotation file {live_file} is unusable ({e}); the bot uses the built-ins")
    out = {
        key: (list(names), zaishen.BUILTIN_ANCHOR[key])
        for key, names in zaishen.BUILTIN_CYCLES.items()
    }
    out.update({key: (list(n), a) for key, (n, a) in (override or {}).items()})
    return out


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[
        :16
    ]


def derive_anchor(names, dates):
    """The anchor the wiki's dates imply for `names`, and the dates that disagree with it.
    Returns (anchor or None, number of dates, [(iso, row name), ...] that do not fit)."""
    n = len(names)
    votes = Counter()
    total = 0
    for i, row_dates in enumerate(dates):
        for iso in row_dates:
            votes[(i - (date.fromisoformat(iso) - zaishen.EPOCH).days) % n] += 1
            total += 1
    if not n or not total:
        return None, total, []
    anchor = votes.most_common(1)[0][0]
    bad = [
        (iso, names[i])
        for i, row_dates in enumerate(dates)
        for iso in row_dates
        if (anchor + (date.fromisoformat(iso) - zaishen.EPOCH).days) % n != i
    ]
    return anchor, total, bad


def _bad_name(name):
    return (
        not name
        or len(name) > zaishen.MAX_NAME_LEN
        or name != name.strip()
        or bool(zaishen.BAD_NAME_CHARS & set(name))
    )


# ---- evaluation and report ---------------------------------------------------------------------
def evaluate(current, snapshot):
    """Compare the wiki snapshot with `current` ({key: (names, anchor)}).

    Returns a dict: "checks" [(level, key, text)], "changes" {key: {"names", "anchor"}} (the
    cycles a "take" would replace), "fail_codes" (stable ids of failed checks), "manual" (keys
    that differ but cannot be taken from the wiki), "needs_owner", "digest"."""
    checks, changes, fail_codes, manual = [], {}, [], []
    daily = snapshot.get("daily") or {}
    if not daily:
        checks.append(("FAIL", None, "Daily activities: no dated rows parsed"))
        fail_codes.append("daily:empty")
    for key in [a.key for a in zaishen.ACTIVITIES]:
        label = LABEL[key]
        cur_names, cur_anchor = current[key]
        if key in DAILY_ONLY:
            rows = [(iso, r[key]) for iso, r in sorted(daily.items()) if key in r]
            wrong = [
                (iso, quest(cur_names, cur_anchor, date.fromisoformat(iso)), w)
                for iso, w in rows
                if not same_name(key, quest(cur_names, cur_anchor, date.fromisoformat(iso)), w)
            ]
            if wrong:
                iso, ours, w = wrong[0]
                checks.append(
                    (
                        "MANUAL",
                        key,
                        f"{label}: differs from Daily activities on {len(wrong)} of {len(rows)} "
                        f"days (first {iso}: bot {ours!r}, wiki {w!r}). The wiki has no dated full "
                        "list for it, so this needs a code change.",
                    )
                )
                manual.append(key)
            elif rows:
                checks.append(
                    ("OK", key, f"{label}: matches Daily activities on all {len(rows)} days")
                )
            continue

        cyc = (snapshot.get("cycles") or {}).get(key) or {"names": [], "dates": []}
        names, dates = list(cyc["names"]), list(cyc["dates"])
        anchor, n_dates, bad_dates = derive_anchor(names, dates)
        fails, warns = [], []
        if not names:
            fails.append(("empty", "no entries parsed - the wiki page layout probably changed"))
        bad_names = [n for n in names if _bad_name(n)]
        if bad_names:
            fails.append(
                ("names", f"{len(bad_names)} entries look like markup, e.g. {bad_names[0]!r}")
            )
        if names and not n_dates:
            fails.append(("nodates", "no dates parsed"))
        if bad_dates:
            iso, nm = bad_dates[0]
            fails.append(
                (
                    "dates",
                    f"{len(bad_dates)} of {n_dates} wiki dates do not fit the parsed order (first: "
                    f"{nm} on {iso}) - rows were dropped, duplicated or misread",
                )
            )
        if anchor is not None and not fails:
            rows = [(iso, r[key]) for iso, r in sorted(daily.items()) if key in r]
            wrong = [
                (iso, w)
                for iso, w in rows
                if not same_name(key, quest(names, anchor, date.fromisoformat(iso)), w)
            ]
            if wrong:
                fails.append(
                    (
                        "daily",
                        f"the parsed list disagrees with Daily activities on {len(wrong)} of "
                        f"{len(rows)} days (first {wrong[0][0]}: wiki {wrong[0][1]!r})",
                    )
                )
        undated = sum(1 for d in dates if not d)
        if undated and names:
            warns.append(f"{undated} entries have no dates on the wiki")
        differs = not fails and (names != cur_names or anchor != cur_anchor)
        if differs:
            delta = len(names) - len(cur_names)
            if delta < 0:
                warns.append(f"list SHRINKS by {-delta} entries ({len(cur_names)} -> {len(names)})")
            elif delta and delta > 0.2 * len(cur_names):
                warns.append(f"list grows by more than 20% ({len(cur_names)} -> {len(names)})")
            removed = sorted(set(cur_names) - set(names))
            if removed:
                warns.append(f"{len(removed)} entries in use disappear, e.g. {removed[0]!r}")
        if fails:
            counts = f"{len(names)} entries parsed, {len(cur_names)} in use"
            for code, text in fails:
                checks.append(("FAIL", key, f"{label}: {counts} - {text}"))
                fail_codes.append(f"{key}:{code}")
        else:
            change = (
                f"{len(cur_names)} -> {len(names)} entries"
                if len(names) != len(cur_names)
                else f"{len(names)} entries"
            )
            state = "CHANGED" if differs else "same as in use"
            level = "WARN" if warns else "OK"
            checks.append(
                (level, key, f"{label}: {change}, all {n_dates} wiki dates fit ({state})")
            )
            for w in warns:
                checks.append(("WARN", key, f"{label}: {w}"))
        if differs:
            changes[key] = {"names": names, "anchor": anchor}
    needs_owner = bool(changes or fail_codes or manual)
    return {
        "checks": checks,
        "changes": changes,
        "fail_codes": sorted(fail_codes),
        "manual": sorted(manual),
        "needs_owner": needs_owner,
        "digest": digest(
            {"changes": changes, "fails": sorted(fail_codes), "manual": sorted(manual)}
        ),
        "takeable": bool(changes) and not fail_codes,
    }


def _list_diff(old, new):
    """Unified diff of two name lists, hunk headers as 1-based positions."""
    out = []
    for line in difflib.unified_diff(old, new, lineterm="", n=2):
        if line.startswith(("---", "+++")):
            continue
        m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
        if m:
            a, b = int(m.group(1)), int(m.group(2) or 1)
            c, d = int(m.group(3)), int(m.group(4) or 1)
            out.append(f"  @@ in use #{a}-{a + max(b, 1) - 1}, new #{c}-{c + max(d, 1) - 1}")
        else:
            out.append(f"  {line[0]} {line[1:]}" if line[:1] in "+-" else f"    {line[1:]}")
    return out


def render_report(result, current, now):
    """(title, body, options) for the ask. Deterministic for the same inputs."""
    involved = set(result["changes"]) | set(result["manual"])
    involved |= {c.split(":")[0] for c in result["fail_codes"]}
    named = (
        ", ".join(a.short for a in zaishen.ACTIVITIES if a.key in involved) or "Daily activities"
    )
    if result["takeable"]:
        title = f"GW Zaishen: wiki rotation changed ({named}) - take the new lists?"
        options = [
            {
                "label": "Take the new lists",
                "key": TAKE,
                "hint": "The bot switches within a minute; nothing is deployed",
            }
        ]
    else:
        why = "a check failed" if result["fail_codes"] else "needs a code change"
        title = f"GW Zaishen: wiki rotation differs ({named}) - {why}"
        options = [{"label": "Noted, keep the current lists", "key": "keep"}]

    lines = [
        "The Guild Wars Wiki has different rotation data than the bot uses. Nothing changes",
        "until you answer.",
        f"Wiki read {now:%Y-%m-%d %H:%M} UTC; compared with the lists the bot runs now.",
        "",
        "CHECKS",
    ]
    lines += [f"  {level:<6} {text}" for level, _k, text in result["checks"]]
    if result["fail_codes"]:
        lines += [
            "",
            "Taking is not offered: a failed check means the parsed lists are incomplete or",
            "wrong, and going live with them would post wrong quests.",
        ]
    for key, cand in result["changes"].items():
        cur_names, cur_anchor = current[key]
        lines += [
            "",
            f"{LABEL[key].upper()}: {len(cur_names)} -> {len(cand['names'])} entries, "
            f"position on {zaishen.EPOCH.isoformat()}: {cur_anchor} -> {cand['anchor']}",
        ]
        diff = _list_diff(cur_names, cand["names"])
        lines += diff if diff else ["  (same entries, only the position in the cycle moves)"]
    if result["changes"]:
        lines += ["", f"NEXT {PREVIEW_DAYS} DAYS IF TAKEN (only days that change)"]
        rows = []
        for i in range(PREVIEW_DAYS):
            for key, cand in result["changes"].items():
                day = zaishen.activity_day(key, now) + timedelta(days=i)
                old = quest(*current[key], day)
                new = quest(cand["names"], cand["anchor"], day)
                if old != new:
                    rows.append(f"  {day:%a %d %b}  {LABEL[key]}: {old} -> {new}")
        lines += rows or ["  (none: the change is further out)"]
    lines += [""]
    if result["takeable"]:
        lines.append("Take the new lists: they go live in the bot within a minute.")
    lines.append(
        "Reject or keep: the bot stays as it is, and this exact proposal is not asked again."
    )
    body = "\n".join(lines)
    if len(body) > MAX_BODY:
        body = (
            body[: MAX_BODY - 120]
            + "\n\n(cut: the full candidate is in the sync's state directory)"
        )
    return title, body, options


# ---- memory server (asks) ----------------------------------------------------------------------
class MemoryServer:
    """The two things the sync needs from claude-memory: the ask tools (over MCP's streamable HTTP)
    and the ask status endpoint scripts/ask-wait uses."""

    def __init__(self, url, token, timeout=30):
        url = url.rstrip("/")
        self.mcp_url = url if url.endswith("/mcp") else url + "/mcp"
        self.base = self.mcp_url[: -len("/mcp")]
        self.token = token
        self.timeout = timeout

    def _request(self, url, payload=None, session=None, method=None):
        headers = {"Authorization": f"Bearer {self.token}"}
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            headers["Accept"] = "application/json, text/event-stream"
            data = json.dumps(payload).encode()
        if session:
            headers["Mcp-Session-Id"] = session
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return (
                resp.headers.get("Mcp-Session-Id"),
                resp.headers.get("Content-Type", ""),
                resp.read().decode(),
            )

    @staticmethod
    def _messages(ctype, raw):
        if "text/event-stream" in ctype:
            return [
                json.loads(line[5:])
                for line in raw.splitlines()
                if line.startswith("data:") and line[5:].strip()
            ]
        if not raw.strip():
            return []
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else [parsed]

    def _rpc(self, msg_id, method, params, session=None):
        sid, ctype, raw = self._request(
            self.mcp_url,
            {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params},
            session,
        )
        for msg in self._messages(ctype, raw):
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error'].get('message', msg['error'])}")
                return sid, msg.get("result") or {}
        raise RuntimeError(f"{method}: no reply")

    def call_tool(self, name, arguments):
        sid, _ = self._rpc(
            1,
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "gw-zaishen-rotation-sync", "version": "1"},
            },
        )
        try:
            self._request(
                self.mcp_url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, sid
            )
            _, result = self._rpc(2, "tools/call", {"name": name, "arguments": arguments}, sid)
        finally:
            if sid:
                try:
                    self._request(self.mcp_url, session=sid, method="DELETE")
                except (urllib.error.URLError, OSError):
                    pass
        text = "".join(
            c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"
        )
        if result.get("isError"):
            raise RuntimeError(f"{name}: {text}")
        try:
            return json.loads(text)
        except ValueError:
            return result.get("structuredContent") or {"text": text}

    def ask(self, title, body, options):
        return self.call_tool(
            "ask_owner",
            {
                "title": title,
                "body": body,
                "options": options,
                "allow_text": False,
                "session_hint": "gw-zaishen rotation sync (daily timer on the server)",
                "expires_hours": ASK_EXPIRES_HOURS,
            },
        )

    def withdraw(self, ask_id):
        return self.call_tool("ask_withdraw", {"ask_id": ask_id})

    def status(self, ask_id):
        """The ask's state, or None when the server does not know it (deleted, wrong token)."""
        try:
            _, _, raw = self._request(f"{self.base}/api/asks/{urllib.parse.quote(ask_id)}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        return json.loads(raw)


# ---- state and files ---------------------------------------------------------------------------
def _write_atomic(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())
    os.replace(tmp, path)
    dirfd = os.open(os.path.dirname(path), os.O_RDONLY)
    try:
        os.fsync(dirfd)
    finally:
        os.close(dirfd)


class Sync:
    """One run of the daily job. Collaborators are injected so the tests can drive it offline."""

    def __init__(
        self, state_dir, live_file, memory, fetch=fetch_snapshot, now=None, sleep=time.sleep
    ):
        self.state_dir = state_dir
        self.live_file = live_file
        self.memory = memory
        self.fetch = fetch
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.sleep = sleep
        self.state_file = os.path.join(state_dir, "state.json")

    def load_state(self):
        try:
            with open(self.state_file, encoding="utf-8") as f:
                state = json.load(f)
        except FileNotFoundError:
            state = {}
        state.setdefault("pending", None)
        state.setdefault("declined", [])
        return state

    def save_state(self, state):
        _write_atomic(self.state_file, json.dumps(state, indent=1, sort_keys=True) + "\n", 0o600)

    def candidate_path(self, dg):
        return os.path.join(self.state_dir, "candidates", f"{dg}.json")

    def current_digest(self):
        return digest({k: [n, a] for k, (n, a) in effective_rotation(self.live_file).items()})

    def run(self):
        """Returns the exit code: 0, or 1 when the wiki could not be read."""
        state = self.load_state()
        fetch_failed = False
        for attempt in range(3):
            try:
                snapshot = self.fetch()
                break
            except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
                log(f"wiki fetch failed (attempt {attempt + 1}/3): {e!r}")
                if attempt < 2:
                    self.sleep(60)
        else:
            snapshot, fetch_failed = None, True
        if snapshot is not None:
            self.compare(state, snapshot)
        if state["pending"]:
            self.wait_for_answer(state)
        return 1 if fetch_failed else 0

    def compare(self, state, snapshot):
        now = self.now()
        current = effective_rotation(self.live_file)
        result = evaluate(current, snapshot)
        pending = state["pending"]
        if not result["needs_owner"]:
            log("rotation lists match the wiki")
            if pending:
                self._withdraw(pending, "the lists match the wiki again")
                state["pending"] = None
            self.save_state(state)
            return
        dg = result["digest"]
        if dg in state["declined"]:
            log(f"the wiki still differs, but proposal {dg} was declined before; not asking again")
            if pending and pending["digest"] != dg:
                self._withdraw(pending, "superseded by an already declined proposal")
                state["pending"] = None
            self.save_state(state)
            return
        if pending and pending["digest"] == dg:
            log(f"proposal {dg} already waits for an answer (ask {pending['ask_id']})")
            return
        if pending:
            self._withdraw(pending, "the wiki changed again; a new proposal replaces it")
            state["pending"] = None
        title, body, options = render_report(result, current, now)
        _write_atomic(
            self.candidate_path(dg),
            json.dumps({"digest": dg, "changes": result["changes"], "report": body}, indent=1)
            + "\n",
            0o600,
        )
        ask = self.memory.ask(title, body, options)
        state["pending"] = {
            "ask_id": ask["id"],
            "digest": dg,
            "base": self.current_digest(),
            "takeable": result["takeable"],
            "asked_at": now.isoformat(timespec="seconds"),
        }
        self.save_state(state)
        log(f"asked the owner about proposal {dg}: {ask.get('page_url', ask['id'])}")

    def _withdraw(self, pending, why):
        try:
            self.memory.withdraw(pending["ask_id"])
            log(f"withdrew ask {pending['ask_id']}: {why}")
        except Exception as e:  # an ask that is already closed or expired is fine
            log(f"could not withdraw ask {pending['ask_id']} ({e!r}); continuing")

    def wait_for_answer(self, state):
        pending = state["pending"]
        deadline = datetime.fromisoformat(pending["asked_at"]) + timedelta(
            hours=ASK_EXPIRES_HOURS + 1
        )
        while True:
            try:
                ask = self.memory.status(pending["ask_id"])
            except (urllib.error.URLError, OSError, ValueError) as e:
                log(f"ask status unavailable ({e!r}); retrying")
                ask = {"status": "pending"}
            if ask is None:
                log(f"ask {pending['ask_id']} is unknown to the server; dropping it")
                break
            if ask.get("status") != "pending":
                self.handle_answer(state, ask)
                break
            if self.now() > deadline:
                log(f"ask {pending['ask_id']} outlived its expiry; dropping it")
                break
            self.sleep(POLL_SECONDS)
        state["pending"] = None
        self.save_state(state)

    def handle_answer(self, state, ask):
        pending = state["pending"]
        status = ask.get("status")
        choice = (ask.get("answer") or {}).get("choice")
        if status == "answered" and choice == TAKE and pending.get("takeable"):
            self.take(pending)
        elif status == "answered":
            state["declined"] = (state["declined"] + [pending["digest"]])[-50:]
            log(f"owner declined proposal {pending['digest']} ({choice}); the lists stay")
        else:
            log(
                f"ask {pending['ask_id']} ended as {status}; asking again on the next run if needed"
            )

    def take(self, pending):
        if self.current_digest() != pending["base"]:
            log(
                "the lists in use changed since the ask (a deploy or another approval); not "
                "applying, the next run compares again"
            )
            return
        with open(self.candidate_path(pending["digest"]), encoding="utf-8") as f:
            changes = json.load(f)["changes"]
        cycles = {}
        try:
            existing = zaishen.load_rotation_file(self.live_file)
            cycles = {k: {"names": n, "anchor": a} for k, (n, a) in existing.items()}
        except FileNotFoundError:
            pass
        cycles.update(changes)
        doc = {
            "version": zaishen.ROTATION_VERSION,
            "epoch": zaishen.EPOCH.isoformat(),
            "approved_at": self.now().isoformat(timespec="seconds"),
            "ask_id": pending["ask_id"],
            "proposal": pending["digest"],
            "cycles": cycles,
        }
        zaishen.validate_rotation(doc)  # the same check the bot runs before using it
        _write_atomic(self.live_file, json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        log(
            f"owner took proposal {pending['digest']}: {', '.join(sorted(changes))} now live in "
            f"{self.live_file}"
        )


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=["run", "check"])
    args = ap.parse_args(argv)
    state_dir = os.environ.get("ROTATION_STATE_DIR", "/var/lib/gw-zaishen-rotation")
    live_file = os.environ.get("ROTATION_LIVE_FILE") or os.path.join(
        state_dir, "live", "rotation.json"
    )
    if args.command == "check":
        now = datetime.now(timezone.utc)
        current = effective_rotation(live_file)
        result = evaluate(current, fetch_snapshot())
        if not result["needs_owner"]:
            print("rotation lists match the wiki")
            return 0
        title, body, _ = render_report(result, current, now)
        print(title + "\n\n" + body)
        return 1
    url, token = os.environ.get("CLAUDE_MEMORY_URL", ""), os.environ.get("CLAUDE_MEMORY_TOKEN", "")
    if not url or not token:
        print("CLAUDE_MEMORY_URL and CLAUDE_MEMORY_TOKEN must be set", file=sys.stderr)
        return 2
    return Sync(state_dir, live_file, MemoryServer(url, token)).run()


if __name__ == "__main__":
    sys.exit(main())
