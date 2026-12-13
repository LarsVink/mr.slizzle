"""Quick replies: the answers someone can tap instead of type.

The coach ends a message with a line like "[[REPLIES: Done | Not yet | Later]]" when its question has
an easy answer. The line is cut off here, so nobody sees it; the app shows the options as buttons.
"""

from __future__ import annotations

import re

MAX_REPLIES = 3  # Android shows at most three on a notification
MAX_LENGTH = 24

_MARK = re.compile(r"\s*\[\[\s*REPLIES\s*:(.*?)\]\]", re.IGNORECASE | re.DOTALL)
_BROKEN = re.compile(r"\s*\[\[\s*REPLIES\b[^\n]*\Z", re.IGNORECASE)  # a last line that was never closed

# Buttons on a notification must be known to the phone beforehand, also when the app is closed. So only
# these sets, word for word, get buttons there. The prompt lists them, and mobile/src/notifications.ts
# has the same ones (a test compares all three).
NOTIFICATION_SETS: dict[str, tuple[str, ...]] = {
    "nudge": ("Done", "Not yet", "Later"),
    "start": ("On it", "Later", "Not today"),
    "partly": ("Done", "Partly", "Not done"),
    "yesno": ("Yes", "No"),
    "yeslater": ("Yes", "Not now"),
    "mood": ("Good", "So-so", "Rough"),
    "holding": ("Still going", "It slipped"),
}


def split(text: str) -> tuple[str, list[str]]:
    """(the message without the line, the options)"""
    options: list[str] = []
    for found in _MARK.findall(text):
        for option in found.split("|"):
            option = " ".join(option.split())
            if option and len(option) <= MAX_LENGTH and option.lower() not in [o.lower() for o in options]:
                options.append(option)
    clean = _BROKEN.sub("", _MARK.sub("", text)).strip()
    # One button is not a choice, and cutting a longer list could remove the honest "no".
    return clean, options if 2 <= len(options) <= MAX_REPLIES else []


def join(text: str, options: list[str] | None) -> str:
    """The message as the coach wrote it, for its own history."""
    return f"{text}\n[[REPLIES: {' | '.join(options)}]]" if options else text


def category(options: list[str] | None) -> str | None:
    """The notification button set with exactly these options."""
    wanted = [o.lower() for o in options or []]
    return next((name for name, words in NOTIFICATION_SETS.items() if [w.lower() for w in words] == wanted), None)
