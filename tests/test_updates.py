"""The daily check for a newer release, its line in the terminal, and the update `auto_update` installs."""
from __future__ import annotations

import argparse
import errno
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import freehand
from freehand import __main__ as start
from freehand import __version__, cli, installation, session, ui, updates
from repl_driver import Driver, wait_until

NEWER = "999.0.0"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """An installation that can be updated, and a release index on disk; returns a function that publishes a release."""
    index = tmp_path / "index.json"
    monkeypatch.delenv("FREEHAND_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(updates, "INDEX", index.as_uri())
    monkeypatch.setattr(cli, "update_command", lambda prefix, package: ["uv", "tool", "upgrade", cli.DIST])
    monkeypatch.setattr(installation, "folder", lambda: tmp_path)
    monkeypatch.setattr(updates, "_become", become)

    def publish(version):
        index.write_text(json.dumps({"info": {"version": version}}), encoding="utf-8")
    publish(NEWER)
    return publish


def become(argv, env, interrupt=False, inherit=True):
    """For updates._become, which would end pytest: the same program, with the same lock, as a child."""
    process = subprocess.Popen(argv, env=env, close_fds=not inherit, stdout=subprocess.PIPE, text=True)
    os.close(int(argv[argv.index("wait") + 1]))
    first = process.stdout.readline()
    if interrupt:
        process.send_signal(signal.SIGINT)
    print(first + process.communicate(timeout=60)[0], end="")


def configure(**settings):
    session.write_settings(settings)


def check():
    thread = updates.check_later()
    if thread:
        thread.join(10)
    return thread is not None


def installer(tmp_path, monkeypatch, body):
    script = tmp_path / "installer.py"
    script.write_text(body, encoding="utf-8")
    monkeypatch.setattr(cli, "update_command", lambda prefix, package: [sys.executable, str(script)])


def test_a_newer_release_is_named_with_the_command_that_installs_it(installed):
    assert updates.notice() is None                          # nothing is known before the first check
    assert check()
    assert updates.notice() == f"Freehand {NEWER} is available: freehand update"


@pytest.mark.parametrize("version", [__version__, "0.0.1", "999.0.0rc1", "999.0\x1b[31m", "", None, 999])
def test_a_release_that_is_not_newer_or_not_a_plain_version_is_not_offered(installed, version):
    installed(version)
    check()
    assert updates.notice() is None


def test_versions_compare_as_numbers(installed, monkeypatch):
    monkeypatch.setattr(updates, "__version__", "0.1.9")
    installed("0.1.10")
    check()
    assert "0.1.10" in updates.notice()


def test_the_check_runs_once_a_day(installed, monkeypatch):
    assert check()
    assert not check()
    now = time.time()
    monkeypatch.setattr(updates.time, "time", lambda: now + updates.DAY_S + 1)
    assert check()


def test_a_failed_check_is_silent_and_waits_for_the_next_day(installed, tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "INDEX", (tmp_path / "missing.json").as_uri())
    assert check()
    assert updates.notice() is None
    assert not check()


@pytest.mark.parametrize("content", ["not json", "[]", '{"checked": "x", "tried": [], "latest": {}}'])
def test_a_damaged_state_file_counts_as_no_check(installed, isolated_home, content):
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "update.json").write_text(content, encoding="utf-8")
    assert updates.notice() is None
    assert check()
    assert updates.notice()


@pytest.mark.parametrize("how", ["setting", "variable", "checkout"])
def test_turned_off_there_is_no_check_no_line_and_no_update(installed, monkeypatch, capsys, how):
    check()
    configure(auto_update=how != "setting")
    if how == "variable":
        monkeypatch.setenv("FREEHAND_NO_UPDATE_CHECK", "1")
    if how == "checkout":
        monkeypatch.setattr(cli, "update_command", lambda prefix, package: None)
    monkeypatch.setattr(updates, "DAY_S", 0)
    assert not check()
    assert updates.notice() is None
    updates.install()
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("settings", [{}, {"auto_update": "notify"}, {"auto_update": "yes"}])
def test_only_true_installs(installed, capsys, settings):
    configure(**settings)
    check()
    assert updates.notice()
    updates.install()
    assert capsys.readouterr().out == ""


def test_auto_update_has_finished_when_the_shell_is_back(installed, isolated_home, tmp_path, monkeypatch, capsys):
    # a session started while files are being replaced could load a mixture of versions
    installer(tmp_path, monkeypatch, "import time; time.sleep(0.5); print('installed')")
    configure(auto_update=True)
    check()
    assert "when this session ends" in updates.notice()
    updates.install()
    assert (isolated_home / "update.log").read_text().strip() == "installed"
    said = capsys.readouterr().out
    assert f"Installing Freehand {NEWER}" in said and "The update finished" in said


def test_ctrl_c_returns_to_the_shell_and_leaves_the_installer_running(installed, isolated_home, tmp_path, monkeypatch,
                                                                     capsys):
    installer(tmp_path, monkeypatch, "import time; time.sleep(0.5); print('installed')")
    configure(auto_update=True)
    check()
    monkeypatch.setattr(updates, "_become", lambda argv, env: become(argv, env, interrupt=True))
    updates.install()
    assert "goes on in the background" in capsys.readouterr().out
    wait_until(lambda: "installed" in (isolated_home / "update.log").read_text(), what="the installer")


def another_freehand(folder, then):
    """A separate process that starts the way every command does, from the installation in *folder*."""
    code = (f"import pathlib, sys; from freehand import installation; "
            f"installation.folder = lambda: pathlib.Path({str(folder)!r}); installation.use(); {then}")
    return subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


def test_nothing_is_installed_while_another_freehand_runs_from_the_same_files(installed, isolated_home, tmp_path,
                                                                             monkeypatch, capsys):
    installer(tmp_path, monkeypatch, "print('installed')")
    configure(auto_update=True)
    check()
    other = another_freehand(tmp_path, "print('running', flush=True); sys.stdin.read()")
    try:
        assert other.stdout.readline().strip() == "running"
        updates.install()
        assert "another Freehand is using this installation" in capsys.readouterr().out
        assert not (isolated_home / "update.log").exists()
    finally:
        other.communicate("")
    updates.install()                                        # the day's turn was not spent on the refusal
    assert "The update finished" in capsys.readouterr().out


def test_a_freehand_started_during_an_update_waits_and_starts_over(installed, isolated_home, tmp_path, monkeypatch):
    done = tmp_path / "done"
    installer(tmp_path, monkeypatch, f"import time; time.sleep(2); open({str(done)!r}, 'w').close()")
    configure(auto_update=True)
    check()
    # the session is gone; only the installer holds the lock
    monkeypatch.setattr(updates, "_become", lambda argv, env: become(argv, env, interrupt=True))
    updates.install()
    out, err = another_freehand(tmp_path, f"print(pathlib.Path({str(done)!r}).exists())").communicate(timeout=30)
    assert out.split() == ["True"]
    assert err.count("Freehand is being updated") == 1


def ending_session(tmp_path, installer_body, before_the_end):
    """A process that takes its lock as every command does, runs *before_the_end*, and then ends as a session does."""
    script = tmp_path / "installer.py"
    script.write_text(installer_body, encoding="utf-8")
    code = f"""
import atexit, pathlib, subprocess, sys, threading, time
from freehand import cli, installation, updates
installation.folder = lambda: pathlib.Path({str(tmp_path)!r})
cli.update_command = lambda prefix, package: [sys.executable, {str(script)!r}]
installation.use()
{before_the_end}
updates.install()
"""
    configure(auto_update=True)
    updates._save(latest=NEWER, checked=time.time())
    env = {k: v for k, v in os.environ.items() if k != "FREEHAND_NO_UPDATE_CHECK"}
    return subprocess.Popen([sys.executable, "-c", code], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


def test_nothing_of_the_session_still_runs_while_its_files_are_replaced(isolated_home, tmp_path):
    beat, closed, seen = tmp_path / "beat", tmp_path / "closed", tmp_path / "seen"
    session_process = ending_session(tmp_path, f"""
import os, time
before = os.path.getsize({str(beat)!r})
time.sleep(0.5)
open({str(seen)!r}, "w").write(f"{{os.path.getsize({str(beat)!r}) - before}} {{os.path.exists({str(closed)!r})}}")
""", f"""
def work():
    while True:
        open({str(beat)!r}, "a").write("x")
        time.sleep(0.01)
threading.Thread(target=work, daemon=True).start()
atexit.register(lambda: open({str(closed)!r}, "w").close())
time.sleep(0.2)
print("session")
""")
    out, err = session_process.communicate(timeout=60)
    assert (session_process.returncode, err) == (0, "")
    said = out.splitlines()
    assert said[0] == "session" and "The update finished" in said[-1]
    assert seen.read_text() == "0 True"                      # no thread wrote, and what runs at exit had run


def test_a_session_keeps_updates_away_until_nothing_of_it_runs(isolated_home, tmp_path):
    # Another Freehand runs when the session ends, and is gone before the session's exit handlers are.
    probe = tmp_path / "probe"
    other = (f"import pathlib, sys; from freehand import installation; "
             f"installation.folder = lambda: pathlib.Path({str(tmp_path)!r}); installation.use(); "
             "print('running', flush=True); sys.stdin.read()")
    session_process = ending_session(tmp_path, "", f"""
other = subprocess.Popen([sys.executable, "-c", {other!r}], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
other.stdout.readline()
def closing():
    other.communicate("")
    try:
        installation.fcntl.flock(installation._open(), installation.fcntl.LOCK_EX | installation.fcntl.LOCK_NB)
        found = "an update could start"
    except BlockingIOError:
        found = "kept away"
    open({str(probe)!r}, "w").write(found)
atexit.register(closing)
""")
    out, err = session_process.communicate(timeout=60)
    assert (session_process.returncode, err) == (0, "")
    assert probe.read_text() == "kept away"


def test_installations_that_share_a_home_update_separately(installed, tmp_path, monkeypatch, capsys):
    installer(tmp_path, monkeypatch, "")
    configure(auto_update=True)
    check()
    updates.install()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(installation, "folder", lambda: other)
    assert "when this session ends" in updates.notice()
    updates.install()
    assert capsys.readouterr().out.count("The update finished") == 2


@pytest.mark.parametrize("argv", [["--version"], ["-p", "hello"], ["sessions"]])
def test_every_command_keeps_updates_away_before_it_does_anything(monkeypatch, argv):
    class Started(Exception):
        pass

    def use():
        raise Started
    monkeypatch.setattr(cli.sys, "argv", ["freehand", *argv])
    monkeypatch.setattr(installation, "use", use)
    with pytest.raises(Started):
        start.main()


@pytest.mark.parametrize("module", ["freehand", "freehand.cli"])
def test_a_freehand_started_while_its_files_are_missing_waits_for_them(tmp_path, module):
    site = tmp_path / "site-packages"
    package, source = site / "freehand", Path(freehand.__file__).parent
    package.mkdir(parents=True)
    for name in ("__init__.py", "__main__.py", "installation.py", "cli.py"):
        shutil.copy(source / name, package)
    lock = os.open(site, os.O_RDONLY)
    installation.fcntl.flock(lock, installation.fcntl.LOCK_EX)
    process = subprocess.Popen([sys.executable, "-m", module, "--version"], cwd=tmp_path, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(site)})
    try:
        assert "Freehand is being updated" in process.stderr.readline()
        shutil.copytree(source, package, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    finally:
        os.close(lock)
    out, err = process.communicate(timeout=30)
    assert (process.returncode, out.strip(), err) == (0, f"freehand {__version__}", "")


def test_an_installer_that_hangs_is_stopped_and_lets_freehand_start(installed, isolated_home, tmp_path, monkeypatch,
                                                                   capsys):
    beat = tmp_path / "beat"
    child = f"import time\nwhile True: open({str(beat)!r}, 'a').write('x'); time.sleep(0.05)"
    installer(tmp_path, monkeypatch, f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])")
    monkeypatch.setattr(installation, "LIMIT_S", 2)
    configure(auto_update=True)
    check()
    updates.install()
    assert "The update failed" in capsys.readouterr().out
    assert "Stopped" in (isolated_home / "update.log").read_text()
    out, err = another_freehand(tmp_path, "print('running')").communicate(timeout=30)
    assert (out.strip(), err) == ("running", "")
    size = beat.stat().st_size
    time.sleep(0.5)
    assert size and beat.stat().st_size == size              # what the installer started is gone too


@pytest.mark.parametrize("where", ["nowhere", "installer"])
def test_a_folder_that_cannot_be_locked_is_not_called_busy(installed, isolated_home, tmp_path, monkeypatch, capsys,
                                                           where):
    installer(tmp_path, monkeypatch, "")
    if where == "nowhere":
        monkeypatch.setattr(installation, "fcntl", None)
        reason = os.strerror(errno.ENOLCK)
    else:                                                    # a lock that fails there: its descriptor is closed
        monkeypatch.setattr(updates, "_become", lambda argv, env: become(argv, env, inherit=False))
        reason = "its folder cannot be locked"
    configure(auto_update=True)
    check()
    updates.install()
    said = capsys.readouterr().out
    assert reason in said and "freehand update" in said and "another Freehand" not in said
    assert not (isolated_home / "update.log").exists()
    updates.install()
    assert capsys.readouterr().out == ""                     # said once a day


@pytest.mark.parametrize("route", ["directory", "PYTHONPATH"])
def test_the_installer_never_imports_from_the_project(installed, isolated_home, tmp_path, monkeypatch, route):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pip.py").write_text("print('repository code ran')", encoding="utf-8")
    if route == "directory":
        monkeypatch.chdir(project)
    else:
        monkeypatch.setenv("PYTHONPATH", str(project))
    monkeypatch.setattr(cli, "update_command", lambda prefix, package: [sys.executable, "-m", "pip", "--version"])
    configure(auto_update=True)
    check()
    updates.install()
    log = (isolated_home / "update.log").read_text()
    assert log.strip() and "repository code ran" not in log


@pytest.fixture
def together(monkeypatch):
    """Run something in several sessions at once, each slow enough between reading the state and writing it."""
    read = updates._state

    def slow():
        state = read()
        time.sleep(0.1)
        return state

    def run(action):
        monkeypatch.setattr(updates, "_state", slow)
        threads = [threading.Thread(target=action) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
    return run


def test_sessions_that_end_together_install_once(isolated_home, tmp_path):
    ran = tmp_path / "ran"
    sessions = [ending_session(tmp_path, f"open({str(ran)!r}, 'a').write('x')",
                               "print('running', flush=True); sys.stdin.read()") for _ in range(4)]
    for process in sessions:
        assert process.stdout.readline().strip() == "running"
    for process in sessions:
        process.stdin.close()
    said = []
    for process in sessions:
        said.append(process.stdout.read())
        assert (process.wait(60), process.stderr.read()) == (0, "")
    assert ran.read_text() == "x"
    assert sum("The update finished" in text for text in said) == 1


def test_sessions_that_start_together_check_once(installed, monkeypatch, together):
    asked, urlopen = [], updates.urllib.request.urlopen

    def count(*args, **kwargs):
        asked.append(args)
        return urlopen(*args, **kwargs)
    monkeypatch.setattr(updates.urllib.request, "urlopen", count)
    together(check)
    assert len(asked) == 1


def test_an_update_that_failed_is_tried_again_the_next_day(installed, tmp_path, monkeypatch, capsys):
    installer(tmp_path, monkeypatch, "raise SystemExit(1)")
    configure(auto_update=True)
    check()
    updates.install()
    assert "The update failed (exit 1)" in capsys.readouterr().out
    updates.install()
    assert capsys.readouterr().out == ""
    assert updates.notice() == f"Freehand {NEWER} is available: freehand update"
    now = time.time()
    monkeypatch.setattr(updates.time, "time", lambda: now + updates.DAY_S + 1)
    updates.install()
    assert "The update failed" in capsys.readouterr().out


def test_a_missing_installer_is_reported(installed, monkeypatch, capsys):
    monkeypatch.setattr(cli, "update_command", lambda prefix, package: ["freehand-no-such-installer"])
    configure(auto_update=True)
    check()
    updates.install()
    assert "was not installed" in capsys.readouterr().out


def test_an_update_that_cannot_start_names_a_command_to_run(installed, monkeypatch, capsys):
    def fail(argv, env):
        raise OSError(errno.ENOMEM, "Cannot allocate memory")
    monkeypatch.setattr(updates, "_become", fail)
    monkeypatch.setattr(cli, "update_command", lambda prefix, package: [sys.executable, "-m", "pip", "--version"])
    configure(auto_update=True)
    check()
    updates.install()
    assert capsys.readouterr().out == (f"Freehand {NEWER} was not installed ([Errno {errno.ENOMEM}] Cannot allocate "
                                       "memory). Run: freehand update\n")


def test_the_terminal_shows_the_line_and_checks_at_start(installed, tmp_path):
    check()
    installed("999.0.1")
    updates._save(checked=0)
    d = Driver(session.create(tmp_path, interactive=True, overrides={"auth": "none"}), tmp_path)
    try:
        wait_until(lambda: updates.newer() == "999.0.1", what="the check at start")
        assert d.out.count(f"Freehand {NEWER} is available: freehand update") == 1
    finally:
        d.quit()


def test_the_update_starts_after_the_session_has_ended(installed, tmp_path, monkeypatch):
    order = []

    class App:
        def __init__(self, *args, **kwargs):
            pass

        def run(self):
            order.append("session")
            return 0

    monkeypatch.setattr(ui, "Interactive", App)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(session, "trust", lambda cwd: True)
    monkeypatch.setattr(updates, "install", lambda: order.append("install"))
    args = argparse.Namespace(resume=None, cont=False, first=None)
    assert cli.run_interactive(tmp_path, args, {}) == 0
    assert order == ["session", "install"]


def test_a_headless_run_neither_checks_nor_updates(installed, tmp_path, monkeypatch):
    def refuse(*args):
        raise AssertionError("a headless run must leave updates alone")
    for name in ("check_later", "notice", "install"):
        monkeypatch.setattr(updates, name, refuse)
    monkeypatch.setattr(ui, "run_headless", lambda *args, **kwargs: (0, "done"))
    configure(auto_update=True)
    assert cli.run_print("hello", tmp_path, {"auth": "none"}, True) == 0
    assert not (session.settings_path().parent / "update.json").exists()
