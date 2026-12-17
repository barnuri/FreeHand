"""Newer releases: a daily check in the background, one line in the terminal, and the update itself when the person
set `"auto_update": true`. Only the interactive terminal session calls this; headless runs never do."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import freehand
from freehand import __version__, cli, session
from freehand.runtime import auth

INDEX = f"https://pypi.org/pypi/{cli.DIST}/json"
DAY_S = 24 * 3600


def _version(text: Any) -> tuple[int, ...] | None:
    """A final release as numbers; None for anything else, which is then neither compared nor shown."""
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]+(\.[0-9]+)+", text):
        return None
    return tuple(int(part) for part in text.split("."))


def _state() -> dict[str, Any]:
    """What the last check and the last update left: {"checked": time, "latest": version, "tried": time}."""
    try:
        data = json.loads((auth.home() / "update.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(**changes: Any) -> None:
    with session._settings_lock():
        session._atomic_write_json(auth.home() / "update.json", {**_state(), **changes})


def _within_a_day(key: str) -> bool:
    at = _state().get(key)
    return isinstance(at, (int, float)) and 0 <= time.time() - at < DAY_S


def _command() -> list[str] | None:
    return cli.update_command(Path(sys.prefix), Path(freehand.__file__))


def mode() -> str:
    """"auto", "notify" or "off". A source checkout and the desktop app's bundle are not updated from here."""
    setting = session.load_settings().get("auto_update")
    if setting is False or os.environ.get("FREEHAND_NO_UPDATE_CHECK") or _command() is None:
        return "off"
    return "auto" if setting is True else "notify"


def newer() -> str | None:
    """The latest release the last check saw, when it is newer than this one."""
    latest = _state().get("latest")
    found, current = _version(latest), _version(__version__)
    return latest if found and current and found > current else None


def check_later() -> threading.Thread | None:
    """Ask for the latest release in the background, at most once a day. The next start shows what it finds."""
    if mode() == "off" or _within_a_day("checked"):
        return None

    def work() -> None:
        try:
            _save(checked=time.time())
            with urllib.request.urlopen(INDEX, timeout=10) as resp:
                latest = json.load(resp)["info"]["version"]
            if _version(latest):
                _save(latest=latest)
        except Exception:  # noqa: BLE001  (offline, or an index that answers something else: the next day asks again)
            pass
    thread = threading.Thread(target=work, name="freehand-update-check", daemon=True)
    thread.start()
    return thread


def notice() -> str | None:
    """The line for the start of a session."""
    latest, how = newer(), mode()
    if latest is None or how == "off":
        return None
    if how == "auto" and not _within_a_day("tried"):
        return f"Freehand {latest} is available and will be installed when this session ends"
    return f"Freehand {latest} is available: freehand update"


def install() -> str | None:
    """With auto_update on, start the update and return what to tell the person. Called once the session has ended:
    Freehand imports modules as it needs them, so replacing its files under a session would mix two versions."""
    latest, cmd = newer(), _command()
    if latest is None or cmd is None or mode() != "auto" or _within_a_day("tried"):
        return None
    log = auth.home() / "update.log"
    try:
        _save(tried=time.time())
        with open(log, "wb") as out:
            # Not in the project: `python -m pip` would import a pip.py that a repository put there.
            subprocess.Popen(cmd, cwd=auth.home(), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                             start_new_session=True)
    except OSError as exc:
        return f"Freehand {latest} was not installed ({exc}). Run: {' '.join(cmd)}"
    return f"Installing Freehand {latest} in the background for the next start · log: {log}"
