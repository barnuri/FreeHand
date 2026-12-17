"""Newer releases: a daily check in the background, one line in the terminal, and the update itself when the person
set `"auto_update": true`. Only the interactive terminal session calls this; headless runs never do."""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import freehand
from freehand import __version__, cli, installation, session
from freehand.runtime import auth, pylaunch

INDEX = f"https://pypi.org/pypi/{cli.DIST}/json"
DAY_S = 24 * 3600


def _version(text: Any) -> tuple[int, ...] | None:
    """A final release as numbers; None for anything else, which is then neither compared nor shown."""
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]+(\.[0-9]+)+", text):
        return None
    return tuple(int(part) for part in text.split("."))


def _state() -> dict[str, Any]:
    """What the last check and the last updates left: {"checked": time, "latest": version, "tried <folder>": time}."""
    try:
        data = json.loads((auth.home() / "update.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(**changes: Any) -> None:
    with session._settings_lock():
        session._atomic_write_json(auth.home() / "update.json", {**_state(), **changes})


def _within_a_day(state: dict[str, Any], key: str) -> bool:
    at = state.get(key)
    return isinstance(at, (int, float)) and 0 <= time.time() - at < DAY_S


def _claim(key: str) -> bool:
    """Take today's turn at *key*. One of several sessions gets it: the lock covers the look and the write."""
    with session._settings_lock():
        state = _state()
        if _within_a_day(state, key):
            return False
        session._atomic_write_json(auth.home() / "update.json", {**state, key: time.time()})
        return True


def _tried() -> str:
    """The key of this installation's last update: several installations can share one home."""
    return f"tried {installation.folder()}"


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
    if mode() == "off" or _within_a_day(_state(), "checked"):
        return None

    def work() -> None:
        try:
            if not _claim("checked"):
                return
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
    if how == "auto" and not _within_a_day(_state(), _tried()):
        return f"Freehand {latest} is available and will be installed when this session ends"
    return f"Freehand {latest} is available: freehand update"


def install() -> None:
    """With auto_update on, update and say how it went. Called once the session has ended, and does not return when
    there is something to install: Freehand imports modules as it needs them, so replacing its files under a run, or
    under a thread the session left behind, would mix two versions. Nothing is installed while another Freehand runs
    from the same files, and one that starts meanwhile waits for the installer."""
    latest, cmd = newer(), _command()
    if latest is None or cmd is None or mode() != "auto" or _within_a_day(_state(), _tried()):
        return
    try:
        lock = installation.replace()
    except BlockingIOError:
        print(f"Freehand {latest} was not installed: another Freehand is using this installation")
        return
    except OSError as exc:
        if _claim(_tried()):
            print(f"Freehand {latest} was not installed: its folder cannot be locked ({exc}). Run: freehand update")
        return
    try:
        _install(latest, cmd, lock)
    finally:
        os.close(lock)


def _install(latest: str, cmd: list[str], lock: int) -> None:
    # `python -m pip` must not import from the working directory or PYTHONPATH.
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    if cmd[:3] == [sys.executable, "-m", "pip"]:
        cmd = pylaunch.module_command("pip", *cmd[3:])
    try:
        if not _claim(_tried()):
            return
        if not shutil.which(cmd[0]):
            raise FileNotFoundError(f"{cmd[0]} is not on PATH")
        os.set_inheritable(lock, True)
        program = Path(__file__).with_name("installer.py")
        _become([sys.executable, "-I", str(program), "wait", str(lock), str(installation.LIMIT_S), latest,
                 str(auth.home() / "update.log"), *cmd], env)
    except OSError as exc:
        print(f"Freehand {latest} was not installed ({exc}). Run: freehand update")


def _become(argv: list[str], env: dict[str, str]) -> None:
    """End this process here, all its threads included, and run *argv* in its place."""
    atexit._run_exitfuncs()                          # exec skips them, and one stops the Copilot adapter
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(argv[0], argv, env)
