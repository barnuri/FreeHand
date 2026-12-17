"""Runs an automatic update. A session that has ended turns its own process into this program (updates.install), so no
thread of it can go on using files that are being replaced. Run by path, and standard library only, for the same reason.

    installer.py wait LOCK LIMIT LATEST TRIED LOG COMMAND...   in the terminal: start the update, say how it went
    installer.py guard LIMIT COMMAND...                        in the background: run COMMAND, at most LIMIT seconds
"""
from __future__ import annotations

import fcntl
import os
import signal
import subprocess
import sys
from pathlib import Path


def wait(lock: str, limit: str, latest: str, tried: str, log: str, *command: str) -> None:
    try:
        # Given up first: some systems keep a share that cannot be made exclusive, and two sessions that end together
        # would then refuse each other.
        fcntl.flock(int(lock), fcntl.LOCK_UN)
        fcntl.flock(int(lock), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:                          # not a try: the next session to end can install it
        print(f"Freehand {latest} was not installed: another Freehand is using this installation")
        return
    except OSError as exc:
        Path(tried).touch()
        print(f"Freehand {latest} was not installed: its folder cannot be locked ({exc}). Run: freehand update")
        return
    try:
        import time

        try:
            tried_today = 0 <= time.time() - Path(tried).stat().st_mtime < 24 * 3600
        except OSError:
            tried_today = False
        if tried_today:
            return
        Path(tried).touch()
        with open(log, "wb") as out:                 # its own session: the installer does not get the Ctrl-C
            guard = subprocess.Popen([sys.executable, "-I", __file__, "guard", limit, *command],
                                     cwd=os.path.dirname(log), stdin=subprocess.DEVNULL, stdout=out,
                                     stderr=subprocess.STDOUT, start_new_session=True, pass_fds=(int(lock),))
    except OSError as exc:
        print(f"Freehand {latest} was not installed ({exc}). Run: freehand update")
        return
    try:
        print(f"Installing Freehand {latest} · Ctrl-C stops waiting for it", flush=True)
        code = guard.wait()
    except KeyboardInterrupt:
        print(f"The update goes on in the background · log: {log}")
        return
    print("The update finished" if code == 0 else f"The update failed (exit {code})", f"· log: {log}")


def guard(limit: str, *command: str) -> None:
    """Holds the lock for the installer, also once the terminal is gone. One that hangs, on a download or a Git clone
    for instance, is killed with everything it started, so that Freehand can start again."""
    try:
        sys.exit(subprocess.call(command, timeout=int(limit)))
    except subprocess.TimeoutExpired:
        print("Stopped: not finished after", limit, "seconds", flush=True)
        os.killpg(0, signal.SIGKILL)


if __name__ == "__main__":
    try:
        {"wait": wait, "guard": guard}[sys.argv[1]](*sys.argv[2:])
    except KeyboardInterrupt:                        # before the installer had started
        sys.exit(130)
