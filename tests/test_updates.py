"""The daily check for a newer release, its line in the terminal, and the update `auto_update` installs."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time

import pytest

from freehand import __version__, cli, session, ui, updates
from repl_driver import Driver, wait_until

NEWER = "999.0.0"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """An installation that can be updated, and a release index on disk; returns a function that publishes a release."""
    index = tmp_path / "index.json"
    monkeypatch.delenv("FREEHAND_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(updates, "INDEX", index.as_uri())
    monkeypatch.setattr(cli, "update_command", lambda prefix, package: ["uv", "tool", "upgrade", cli.DIST])

    def publish(version):
        index.write_text(json.dumps({"info": {"version": version}}), encoding="utf-8")
    publish(NEWER)
    return publish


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

    def interrupt(process, *args, **kwargs):
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(updates.subprocess.Popen, "wait", interrupt)
        updates.install()
    assert "goes on in the background" in capsys.readouterr().out
    wait_until(lambda: "installed" in (isolated_home / "update.log").read_text(), what="the installer")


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


def test_sessions_that_end_together_install_once(installed, tmp_path, monkeypatch, together):
    ran = tmp_path / "ran"
    installer(tmp_path, monkeypatch, f"open({str(ran)!r}, 'a').write('x')")
    configure(auto_update=True)
    check()
    together(updates.install)
    assert ran.read_text() == "x"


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
