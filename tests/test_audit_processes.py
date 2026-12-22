"""Worker life cycle, process ownership, PowerShell exchange, replay script, state file and self-test clean-up."""
import os
import queue
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from jmag_bridge import config, launcher, selftest, solver_monitor, winui
from jmag_bridge.config import JmagInstall
from jmag_bridge.replay import write_replay_script
from jmag_bridge.worker_client import Worker, WorkerError

windows = pytest.mark.skipif(os.name != "nt", reason="PowerShell / Win32")


@pytest.fixture()
def install(tmp_path, monkeypatch):
    monkeypatch.setenv("JMAG_BRIDGE_HOME", str(tmp_path))
    return JmagInstall(home=tmp_path, version="test", python=Path(sys.executable))


# --------------------------------------------------------------------------- worker

def test_a_worker_that_never_says_hello_is_not_left_behind(install, monkeypatch, tmp_path):
    silent = tmp_path / "silent.py"
    silent.write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setattr("jmag_bridge.worker_client.WORKER_SCRIPT", silent)
    w = Worker(install, "silent")
    with pytest.raises(TimeoutError):
        w.start(timeout=1)
    assert not w.alive()


def test_worker_restarts_after_a_timeout(install):
    w = Worker(install, "restart")
    try:
        w.start()
        first = w.proc
        with pytest.raises(TimeoutError):
            w.call("exec_python", 0.5, code="import time\ntime.sleep(20)")
        assert first.poll() is not None and first.stdin.closed
        assert w.call("ping", 30)["ok"] and w.proc is not first
    finally:
        w.stop()


def test_reader_of_a_dead_worker_cannot_close_the_next_one(install):
    """The late end-of-pipe marker of the previous process must not land in the queue of its successor."""
    class Proc:
        def __init__(self):
            r, self.w = os.pipe()
            self.stdout = os.fdopen(r, "rb")

    w = Worker(install, "race")
    old, old_queue = Proc(), queue.Queue()
    th = threading.Thread(target=w._reader, args=(old, old_queue))
    th.start()
    w._lines = queue.Queue()        # the successor's
    os.close(old.w)
    th.join(5)
    assert w._lines.empty() and old_queue.get_nowait() is None


def test_an_abandoned_worker_does_not_start(install):
    w = Worker(install, "gone")
    w.abandon()
    with pytest.raises(WorkerError, match="shutting down"):
        w.start()


# --------------------------------------------------------------------------- processes

def test_only_modellers_without_a_living_parent_are_orphans():
    rows = [{"pid": 1, "ppid": 0, "name": "explorer.exe", "started": 5}, {"pid": 2, "ppid": 1, "name": "designer.exe", "started": 10},
            {"pid": 3, "ppid": 2, "name": "modeller.exe", "started": 20},     # in use by Designer
            {"pid": 4, "ppid": 99, "name": "modeller.exe", "started": 20},    # Designer gone
            {"pid": 5, "ppid": 1, "name": "modeller.exe", "started": 20},     # opened by hand
            {"pid": 6, "ppid": 7, "name": "modeller.exe", "started": 20},     # parent pid reused later
            {"pid": 7, "ppid": 1, "name": "notepad.exe", "started": 30}]
    assert solver_monitor._orphans(rows) == ([4, 6], [5])


@windows
def test_cleanup_leaves_a_hand_started_geometry_editor(monkeypatch):
    killed = []
    monkeypatch.setattr(solver_monitor, "_taskkill", lambda pid, *f: killed.append(pid) or True)
    monkeypatch.setattr(solver_monitor, "solver_processes", lambda *a, **k: [])
    monkeypatch.setattr(solver_monitor, "_process_rows", lambda: [
        {"pid": 1, "ppid": 0, "name": "explorer.exe", "started": 1}, {"pid": 5, "ppid": 1, "name": "modeller.exe", "started": 2},
        {"pid": 6, "ppid": 77, "name": "modeller.exe", "started": 2}])
    out = solver_monitor.cleanup_orphans()
    assert killed == [6] and out["killed_orphan_modeller_pids"] == [6] and out["kept_modeller_pids"] == [5]


@windows
def test_process_rows_are_read():
    rows = solver_monitor._process_rows()
    me = next(r for r in rows if r["pid"] == os.getpid())
    assert me["ppid"] and me["started"] and me["name"].lower().startswith("python")


def test_kill_solver_reports_only_confirmed_kills_and_refuses_a_drive_root(monkeypatch):
    monkeypatch.setattr(solver_monitor, "solver_processes", lambda folder: [{"pid": 1}, {"pid": 2}])
    monkeypatch.setattr(solver_monitor, "_taskkill", lambda pid, *f: pid == 2)
    assert solver_monitor.kill_solver("C:/w/Case1") == [2]
    with pytest.raises(ValueError):
        solver_monitor.kill_solver("C:\\")


@windows
def test_powershell_output_survives_non_ascii_paths():
    text = "D:/\u7535\u673a/\u00e9/Case1"
    codes = ",".join(str(ord(c)) for c in text)
    assert solver_monitor._powershell(f"-join [char[]]({codes})", 60).strip() == text
    assert launcher._ps(f"-join [char[]]({codes})") == text


def test_monitor_files_locked_by_the_solver_do_not_raise(tmp_path, monkeypatch):
    for n in ("jcgmntr", "Designer.log", "jmonitor"):
        (tmp_path / n).write_text("1 1 0\n")

    def locked(self, *a, **k):
        raise PermissionError("in use")
    monkeypatch.setattr(Path, "read_text", locked)
    assert solver_monitor.convergence(tmp_path) == {"available": False}
    assert solver_monitor.log_messages(tmp_path) == []
    assert solver_monitor.progress(tmp_path)["steps_done"] == 0


# --------------------------------------------------------------------------- dialogs

def _dlg(pid):
    return {"pid": pid, "title": "Question", "buttons": ["No"]}


@windows
def test_click_refuses_when_two_jmag_instances_offer_the_button(monkeypatch):
    monkeypatch.setattr(winui, "dialogs", lambda *a: [_dlg(1), _dlg(2)])
    monkeypatch.setattr(winui.subprocess, "Popen", lambda *a, **k: pytest.fail("must not click"))
    r = winui.click("No")
    assert r["clicked"] is False and "2 JMAG processes" in r["reason"]


@windows
def test_click_is_bound_to_the_process_that_showed_the_dialog(monkeypatch):
    seen, state = [], [[_dlg(7)], []]
    monkeypatch.setattr(winui, "dialogs", lambda *a: state.pop(0) if state else [])
    monkeypatch.setattr(winui.time, "sleep", lambda s: None)

    class P:
        def __init__(self, cmd, **k):
            seen.append(cmd)

        def poll(self):
            return 0
    monkeypatch.setattr(winui.subprocess, "Popen", P)
    assert winui.click("No")["dialog_closed"]
    assert seen[0][seen[0].index("-OwnerPid") + 1] == "7"


@windows
def test_a_script_that_fails_is_not_no_dialogs(monkeypatch):
    monkeypatch.setattr(winui.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "blocked by policy"))
    assert "blocked by policy" in winui.dialogs()[0]["error"]


@windows
def test_invalid_title_regex_is_taken_literally():
    """`-notmatch '('` is an error in PowerShell and the title check was skipped: any dialog got the click."""
    text = (winui.PS_DIR / "dialogs.ps1").read_text()
    guard = next(x for x in text.splitlines() if x.startswith("if ($TitleFilter)"))
    ps = "$TitleFilter = 'Run (x'; " + guard + "; 'Other' -match $TitleFilter; 'Run (x' -match $TitleFilter"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60)
    assert out.stdout.split() == ["False", "True"]


@windows
@pytest.mark.parametrize("script", ["dialogs.ps1", "winshot.ps1"])
def test_ps_scripts_parse_and_emit_utf8(script):
    path = winui.PS_DIR / script
    ps = ("$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile('%s', [ref]$null, [ref]$e); $e.Count"
          % str(path).replace("'", "''"))
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "0"
    assert "OutputEncoding = New-Object System.Text.UTF8Encoding" in path.read_text()


# --------------------------------------------------------------------------- launcher, self-test

@windows
def test_launch_command_quotes_an_install_path_with_an_apostrophe():
    cmd = launcher._launch_command("C:\\O'Brien\\JMAG")
    ps = "function Invoke-CimMethod { param($ClassName, $MethodName, $Arguments) " \
         "@{ReturnValue = $Arguments.CommandLine; ProcessId = $Arguments.CurrentDirectory} }; " + cmd
    assert launcher._ps(ps) == '"C:\\O\'Brien\\JMAG\\designer.exe" --process-link --no-splash C:\\O\'Brien\\JMAG'


class _FakeWorker:
    log_path = "log"

    def __init__(self, *a):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def call(self, op, *a, **k):
        return {"ok": False, "error": {"message": "no licence"}}


@pytest.mark.parametrize("launch", ["attach_fails", "window_timeout"])
def test_selftest_does_not_leave_its_own_jmag_running(monkeypatch, tmp_path, launch):
    killed = []

    def start(install):
        if launch == "window_timeout":
            raise launcher.LaunchTimeout("no window", 4321)
        return {"pid": 4321}
    monkeypatch.setattr(selftest, "Worker", _FakeWorker)
    monkeypatch.setattr(launcher, "launch_detached", start)
    monkeypatch.setattr(selftest, "launch_detached", start, raising=False)
    monkeypatch.setattr(selftest, "kill_launched", killed.append, raising=False)
    r = selftest.run_self_test(None, work_dir=str(tmp_path))
    assert r["ok"] is False and killed == [4321]
    selftest.run_self_test(None, keep_open=True, work_dir=str(tmp_path))
    assert killed == [4321]


# --------------------------------------------------------------------------- replay, state

def test_replay_script_runs(tmp_path):
    """Executes the script: JSON's true / false / null used to end it with a NameError at the first such argument."""
    rows = [{"op": "connect", "args": {"pid": 1}, "ok": True},
            {"op": "run", "args": {"study": "S", "model": None, "overwrite": True}, "ok": True},
            {"op": "connect", "args": {"pid": 1}, "ok": True}]
    out = write_replay_script(rows, str(tmp_path / "replay.py"), None)
    text = Path(out).read_text(encoding="utf-8")
    calls = []
    exec(compile(re.sub(r"(?s)^.*?(?=\nstep\()", "", text, count=1), out, "exec"),
         {"step": lambda op, args: calls.append((op, args)), "pid": None})
    assert calls == [("connect", {"pid": None, "launch": True}), ("run", {"study": "S", "model": None, "overwrite": True})]


def test_state_file_is_replaced_atomically_and_a_foreign_one_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("JMAG_BRIDGE_HOME", str(tmp_path))
    (tmp_path / "state.json").write_text("[1]")
    assert config.load_state() == {}
    config.save_state(jmag_pid=5)
    config.save_state(other=1)
    assert config.load_state() == {"jmag_pid": 5, "other": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]
