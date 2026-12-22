"""Defects found in the review of PR #7, server, state file and worker ops (fake runner, no JMAG)."""
import asyncio
import os
import subprocess
import threading

import pytest

from jmag_bridge import config, server, star
from jmag_bridge.worker import ops

from test_audit_run_contract import OK_RUN, Runner, _done_job, br  # noqa: F401 - br is a fixture
from test_audit_worker_ops import COILS, Circuit, Study, make

# --------------------------------------------------------------------------- B1 second cancel


def _dialogs(monkeypatch, abort=True):
    """JMAG's two windows; returns the log of pressed buttons."""
    pressed, prompt = [], {"open": False, "abort": abort}

    def click(button, title="", wait=15, pid=None):
        if button == "Abort" and prompt["abort"]:
            prompt.update(open=True, abort=False)
        elif button.startswith("Yes") and prompt["open"] and not prompt.get("hold"):
            prompt["open"] = False
        else:
            return {"clicked": False}
        pressed.append(button)
        return {"clicked": True}
    monkeypatch.setattr(server.winui, "click", click)
    return pressed, prompt


async def _give_up(coro, after):
    t = asyncio.create_task(coro)
    await asyncio.sleep(after)
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)


@pytest.mark.parametrize("answered", [True, False])
def test_second_cancel_after_a_client_timeout_never_claims_complete_results(br, monkeypatch, answered):  # noqa: F811
    pressed, prompt = _dialogs(monkeypatch)
    prompt["hold"] = not answered               # the client left before JMAG's prompt was answered

    async def go():
        await server.jmag_run("Load", wait_seconds=0)
        await _give_up(server.jmag_cancel_run(), 0.3)
        prompt["hold"] = False
        again = asyncio.create_task(server.jmag_cancel_run())
        await asyncio.sleep(0.3)
        Runner.release.set()                    # Run returns ok with the partial results, and without a message
        return await again, await server.jmag_run_status(), await server.jmag_check("Load", "post")

    c, st, chk = asyncio.run(go())
    assert pressed == ["Abort", "Yes, and open results"]
    assert not any("complete" in s for s in c["steps"]) and "joined" in c["steps"][0]
    assert st["ok"] is False and st["cancelled"] is True and "RUN_INTERRUPTED" in chk["result"]["hint"]
    third = asyncio.run(server.jmag_cancel_run())
    assert third["ok"] is False and "partial" in third["error"]["hint"]


def test_two_cancels_at_once_are_one_stop(br, monkeypatch):  # noqa: F811
    """Seen live on 23.0: both pressed Abort and killed the solver, and Designer went down when the runner was released."""
    pressed, _ = _dialogs(monkeypatch)
    killed = []
    monkeypatch.setattr(server.solver_monitor, "solver_processes", lambda *a, **k: [] if killed else [{"pid": 7}])
    monkeypatch.setattr(server.solver_monitor, "kill_solver", lambda folder: killed.append(7) or Runner.release.set() or [7])
    real = asyncio.sleep
    monkeypatch.setattr(server.asyncio, "sleep", lambda s: real(0.01))

    async def go():
        await server.jmag_run("Load", wait_seconds=0)
        br.job["folder"] = "C:/w/Case1"
        return await asyncio.gather(server.jmag_cancel_run(), server.jmag_cancel_run(), server.jmag_cancel_run())

    a, b, c = asyncio.run(go())
    assert pressed == ["Abort", "Yes, and open results"] and killed == [7]
    assert b["steps"][1:] == c["steps"][1:] == a["steps"] and "joined" in b["steps"][0]


@pytest.mark.parametrize("alive", [True, False])
def test_runner_is_kept_while_designer_still_returns_from_run(br, monkeypatch, alive):  # noqa: F811
    """Designer needs over 30 s to load the results of a stopped run; killing its runner meanwhile can crash it."""
    monkeypatch.setattr(ops, "pid_alive", lambda pid: alive)
    _dialogs(monkeypatch)
    real, polls = asyncio.sleep, []

    async def sleep(s):
        polls.append(s)
        if len(polls) == 150:                   # 75 s after the stop
            Runner.release.set()
        await real(0.05 if len(polls) >= 150 else 0)
    monkeypatch.setattr(server.asyncio, "sleep", sleep)

    async def go():
        await server.jmag_run("Load", wait_seconds=0)
        polls.clear()
        return await server.jmag_cancel_run()
    steps = asyncio.run(go())["steps"]
    assert any("released the runner" in s for s in steps) is not alive


def test_kill_attempt_counts_as_a_sent_stop(br, monkeypatch):  # noqa: F811
    """No window was ever found, the solver was terminated, the client had gone: the next cancel must know."""
    job = br.job = _done_job(done=False, folder="C:/w/Case1", solve_started=True)
    monkeypatch.setattr(server.solver_monitor, "solver_processes", lambda *a, **k: [{"pid": 7}])
    monkeypatch.setattr(server.solver_monitor, "kill_solver", lambda folder: job.update(done=True) or [7])
    real = asyncio.sleep
    monkeypatch.setattr(server.asyncio, "sleep", lambda s: real(0))
    c = asyncio.run(server.jmag_cancel_run())
    assert job["stop_sent"] is True and job["cancel_requested"] is True
    assert not any("complete" in s for s in c["steps"])


# --------------------------------------------------------------------------- B2 state.json

@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("JMAG_BRIDGE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(config, "STATE_RETRY_S", 0.001, raising=False)
    return tmp_path / "home"


def test_state_is_saved_while_another_process_reads_it(home):
    config.save_state(a=1)
    with open(home / "state.json"):             # Windows: os.replace raises PermissionError
        config.save_state(b=2)
    assert config.load_state() == {"a": 1, "b": 2} and os.listdir(home) == ["state.json"]


def test_state_survives_a_concurrent_reader(home, monkeypatch):
    monkeypatch.setattr(config, "STATE_RETRY_S", 0.01, raising=False)
    config.save_state(keep="x")
    stop, seen = threading.Event(), []

    def read():
        while not stop.is_set():
            seen.append(config.load_state().get("keep"))
    t = threading.Thread(target=read)
    t.start()
    try:
        for i in range(100):
            config.save_state(jmag_pid=i)
    finally:
        stop.set()
        t.join()
    assert config.load_state() == {"keep": "x", "jmag_pid": 99} and os.listdir(home) == ["state.json"]
    assert set(seen) <= {"x"}


def _refuse_replace(monkeypatch, writes=True):
    def deny(*a, **k):
        raise PermissionError(13, "in use")
    monkeypatch.setattr(config.os, "replace", deny)
    if not writes:
        monkeypatch.setattr(config.Path, "write_text", deny)


def test_state_falls_back_to_a_direct_write_and_removes_the_temporary_file(home, monkeypatch):
    config.save_state(a=1)
    _refuse_replace(monkeypatch)
    config.save_state(b=2)
    assert config.load_state() == {"a": 1, "b": 2} and os.listdir(home) == ["state.json"]
    assert star._record("dismiss", "dismissed") is True


def test_connect_and_quit_succeed_when_the_state_cannot_be_written(br, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "STATE_RETRY_S", 0.001, raising=False)
    monkeypatch.setattr(server, "_is_designer", lambda *a: True)
    orig = br.call

    async def call(op, timeout=600, **a):
        if op in ("connect", "quit_app"):
            return {"ok": True, "result": {"jmag_pid": 100}}
        return await orig(op, timeout, **a)
    br.call = call
    _refuse_replace(monkeypatch, writes=False)
    r = asyncio.run(server.jmag_connect(pid=100))
    assert r["ok"] is True and r["result"]["launched"] is False and "state.json" in r["warnings"][0]
    r = asyncio.run(server.jmag_quit())
    assert r["ok"] is True and "state.json" in r["warnings"][0]
    assert star._record("dismiss", "dismissed") is False        # star_repo says so in its message


# --------------------------------------------------------------------------- B3 which results are partial

def _stopped(**kw):
    return _done_job(cancel_requested=True, solve_started=True, stop_sent=True, project_path="C:/w/m.jproj", **kw)


def _interrupted():
    r = asyncio.run(server.jmag_check("Load", "post"))
    return "RUN_INTERRUPTED" in {f["code"] for f in r["health"]["findings"]}


@pytest.fixture
def project(br, monkeypatch):  # noqa: F811
    """Bridge whose project ops answer with the path they were given."""
    orig = br.call

    async def call(op, timeout=600, **a):
        if op == "connect":
            return {"ok": True, "result": {"jmag_pid": a["pid"], "project_path": br.open_path}}
        if op in ("project_open", "project_new", "project_save"):
            if br.fail.get(op):
                return {"ok": False, "error": {"message": "no"}}
            br.open_path = a.get("path") or br.open_path
            return {"ok": True, "result": {"project_path": br.open_path}}
        if op == "delete_study":
            return {"ok": not br.fail.get(op), "result": {}}
        return await orig(op, timeout, **a)
    br.call, br.open_path, br.job = call, "C:/w/m.jproj", _stopped()
    return br


def test_a_cancel_before_the_solve_leaves_the_old_results_alone(br):  # noqa: F811
    br.job = _done_job(cancel_requested=True, response=server._CANCELLED)
    assert _interrupted() is False
    br.job = _stopped()
    assert _interrupted() is True


def test_run_marks_the_start_of_the_solve(br, monkeypatch):  # noqa: F811
    async def go():
        await server.jmag_run("Load", wait_seconds=0)
        await asyncio.sleep(0.1)
        seen = dict(br.job)
        Runner.release.set()
        return seen
    job = asyncio.run(go())
    assert job["solve_started"] is True and job["project_path"] == "C:/w/m.jproj"


def test_partial_mark_follows_the_project(project):
    asyncio.run(server.jmag_open_project("D:/other/solved.jproj"))
    assert _interrupted() is False              # another project's "Load"
    asyncio.run(server.jmag_open_project("C:/w/m.jproj"))
    assert _interrupted() is True               # back in the project with the partial results
    asyncio.run(server.jmag_save_project("C:/w/copy.jproj"))
    asyncio.run(server.jmag_open_project("C:/w/copy.jproj"))
    assert _interrupted() is True               # Save As took them along
    asyncio.run(server.jmag_new_project("C:/w/copy.jproj", overwrite=True))
    assert _interrupted() is False


def test_reconnecting_to_the_same_jmag_keeps_the_partial_mark(project):
    asyncio.run(server.run_op("connect", pid=100))
    assert _interrupted() is True
    project.open_path = ""                      # another JMAG with an unsaved project
    asyncio.run(server.run_op("connect", pid=200))
    assert _interrupted() is False


@pytest.mark.parametrize("fails", [True, False])
def test_partial_mark_goes_with_the_study_only_when_it_was_deleted(project, fails):
    project.fail = {"delete_study": fails} if fails else {}
    asyncio.run(server.run_op("delete_study", study="Other"))
    asyncio.run(server.run_op("delete_study", study="Load"))
    assert _interrupted() is fails


def test_failed_open_keeps_the_partial_mark(project):
    project.fail = {"project_open": "locked"}
    asyncio.run(server.jmag_open_project("D:/other/solved.jproj"))
    project.fail = {}
    assert _interrupted() is True


def test_a_new_solve_in_the_main_worker_replaces_the_partial_results(project):
    server._track_partial_results("run", {"study": "Load", "model": None}, OK_RUN["result"])
    assert _interrupted() is False


# --------------------------------------------------------------------------- B4 save under another spelling

def test_save_accepts_the_open_project_under_another_spelling(project, tmp_path):
    d, link = tmp_path / "A long directory name", tmp_path / "link"
    d.mkdir()
    (d / "motor.jproj").write_text("x")
    (d / "other.jproj").write_text("x")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(d)], capture_output=True, check=True)
    else:
        link.symlink_to(d)
    orig = project.call

    async def call(op, timeout=600, **a):
        if op == "app_info":
            return {"ok": True, "result": {"project_path": str(link / "motor.jproj").replace("\\", "/")}}
        return await orig(op, timeout, **a)
    project.call = call
    assert asyncio.run(server.jmag_save_project(str(d / "motor.jproj")))["ok"] is True
    r = asyncio.run(server.jmag_save_project(str(d / "other.jproj")))
    assert r["ok"] is False and "overwrite" in r["error"]["hint"]


# --------------------------------------------------------------------------- B5 worker: what a refusal leaves

class LateCircuit(Study):
    """Study without a circuit until one is created; circuit components can be deleted."""
    has = False

    def HasCircuit(self):
        return self.has

    def CreateCircuit(self):
        self.has, self.circuit = True, DelCircuit(())
        return self.circuit

    def DeleteCircuit(self):
        self.has = False


class DelCircuit(Circuit):
    def DeleteComponent(self, n):
        self.comps = [c for c in self.comps if c.name != n]


def test_refused_circuit_quick_leaves_no_circuit():
    s = LateCircuit()
    ctx, _, _ = make(s)
    with pytest.raises(ops.OpError):
        ops.circuit_quick(ctx, "S", "three_phase_current", COILS, {"type": "pwm"})
    assert s.HasCircuit() is False


def _pair(prop):
    return [{"type": "Ground", "x": 9, "y": 0}, {"type": "Coil", "name": "A", "x": 0, "y": 0},
            {"type": "Coil", "name": "B", "x": 0, "y": 4, "properties": {prop: 5}}]


@pytest.mark.parametrize("had", [True, False])
def test_refused_circuit_add_can_be_corrected_and_sent_again(had):
    s = LateCircuit()
    if had:
        s.has, s.circuit = True, DelCircuit(("Old",))
    ctx, _, _ = make(s)
    with pytest.raises(ops.OpError, match="no property was set.*were removed"):
        ops.circuit_add(ctx, "S", _pair("Turns"))
    assert s.HasCircuit() is had and (not had or [c.name for c in s.circuit.comps] == ["Old"])
    out = ops.circuit_add(ctx, "S", _pair("Turn"))
    assert [a["name"] for a in out["added"]] == ["Ground", "A", "B"]        # in the order of the request


def test_circuit_add_names_what_jmag_did_not_remove():
    ctx, s, _ = make(Study(comps=()))           # this fake circuit has no DeleteComponent
    with pytest.raises(ops.OpError, match=r"\['A', 'B'\].*still in the circuit.*kind='component'"):
        ops.circuit_add(ctx, "S", _pair("Turns")[1:])


def test_refused_material_property_says_that_the_material_is_assigned(monkeypatch):
    ctx, s, _ = make()

    def refuse(*a, **k):
        raise ops.OpError("unknown property name(s): Bee (no property was set)")
    monkeypatch.setattr(ops, "set_props", refuse)
    with pytest.raises(ops.OpError, match="no property was set.*already assigned to Core"):
        ops.set_material(ctx, "S", ["Core"], "NdFeB", properties={"Bee": 1})
    assert "Core" in s.materials


# --------------------------------------------------------------------------- B6 case report

def test_case_report_is_html_in_the_tool_and_in_the_op(br, tmp_path):  # noqa: F811
    """Designer's manual: "A case report or a parametric report is displayed in HTML format"; no CSV writer exists."""
    ctx, s, _ = make()
    written = []
    s.WriteCaseReport = lambda p: written.append(p) or bool(open(p, "w").close() or True)
    with pytest.raises(ops.OpError, match=".html"):
        ops.write_case_report(ctx, "S", str(tmp_path / "r.csv"))
    assert written == [] and asyncio.run(server.jmag_case_report("S", str(tmp_path / "r.csv")))["ok"] is False
    assert ops.write_case_report(ctx, "S", str(tmp_path / "r.htm"))["exists"] is True
    assert "HTML" in ops.write_case_report.__doc__ and "CSV by extension" not in ops.write_case_report.__doc__
