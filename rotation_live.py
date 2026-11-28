"""Follow the owner-approved rotation file (ROTATION_FILE) while the bot runs.

rotation_sync.py writes the file on the host when the owner approves new lists from the wiki; the bot
only ever reads it. poll() is cheap (one stat) and is called every few seconds, so an approval shows
up in the posted message within seconds, without a restart. See zaishen.validate_rotation for the
format.

- File appears or changes and is valid: its cycles replace the built-in ones.
- File changes but is invalid: nothing changes, the lists in use stay, and the reason is logged.
- File disappears: back to the built-in lists.
"""

import os

import zaishen


class RotationFile:
    def __init__(self, path):
        self.path = path
        self._seen = None  # (inode, mtime_ns, size) of the version last looked at; None = no file

    def _signature(self):
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def poll(self):
        """Look at the file once. Returns (changed, message): `changed` is True when the active
        rotation changed (so the posted messages need a refresh); `message` is something worth
        logging, or None."""
        try:
            sig = self._signature()
        except OSError as e:
            return False, f"rotation file unreadable ({e!r}); keeping the lists in use"
        if sig == self._seen:
            return False, None
        self._seen = sig
        if sig is None:
            zaishen.apply_rotation()
            return True, "rotation file removed; using the built-in lists"
        try:
            override = zaishen.load_rotation_file(self.path)
        except (OSError, ValueError) as e:
            return False, f"rotation file rejected, keeping the lists in use: {e}"
        zaishen.apply_rotation(override)
        summary = ", ".join(f"{k} ({len(n)})" for k, (n, _a) in sorted(override.items()))
        return True, f"approved rotation lists active: {summary}"
