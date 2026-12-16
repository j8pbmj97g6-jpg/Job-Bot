"""Texts to the user via the Mac's Messages app (iMessage), number from config
notify.phone. Used for the end-of-run status and, live, for Naukri questions
the bot is waiting on."""

from __future__ import annotations

import subprocess

_SCRIPT = (
    'on run argv\n'
    '  tell application "Messages"\n'
    '    set svc to 1st account whose service type = iMessage\n'
    '    send (item 2 of argv) to participant (item 1 of argv) of svc\n'
    '  end tell\n'
    'end run'
)


def send_imessage(phone: str | None, text: str) -> bool:
    """The text goes in as an argument, never spliced into the script, so quotes
    in it are harmless. Never raises -- a failed text must not stop a run."""
    if not phone:
        return False
    try:
        r = subprocess.run(["osascript", "-e", _SCRIPT, phone, text],
                           capture_output=True, text=True, timeout=60)
    except Exception as e:
        print(f"  (couldn't send the text: {e})")
        return False
    if r.returncode != 0:
        print(f"  (couldn't send the text: {r.stderr.strip()[:120]})")
    return r.returncode == 0
