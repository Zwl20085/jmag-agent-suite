"""Run / cancel contract of jmag_run, jmag_run_status, jmag_cancel_run, jmag_run_cases (fake runner, no JMAG)."""
import asyncio
import json
import threading
import time

import pytest

from jmag_bridge import launcher, server, server_support as sup

from test_server_contract import Fake

OK_RUN = {"ok": True, "result": {"has_result": True, "errors": [], "warnings": [], "calc_folder": None}}


class Bridge(Fake):
    """Fake bridge that can start runs; `fail` = ops answered with an error envelope."""

    def __init__(self):
        super().__init__()
        self.install = object()
        self.fail = {}

    def need_install(self):
        pass

    def _journal(self, *a):
        pass

    async def call(self, op, timeout=600, **a):
        await asyncio.sleep(0)          # a real worker call yields to the event loop
        if op in self.fail:
            self.calls.append((op, a))
            return {"ok": False, "error": {"message": self.fail[op]}}
        if op == "app_info":
            self.calls.append((op, a))
            return {"ok": True, "result": {"jmag_pid": 100, "project_path": "C:/w/m.jproj", "models": []}}
        if op == "calc_folder":
            return {"ok": True, "result": {"folder": None}}
        return await super().call(op, timeout, **a)


class Runner:
    """Stands in for the runner worker: run / run_cases answer `response` once `release` is set."""
    response = OK_RUN
    started: list = []
    stop_s = 0.0
    release = threading.Event()

    def __init__(self, *a):
        self.killed = threading.Event()

    def start(self):
        pass

    def call(self, op, timeout, **a):
        if op == "connect":
            return {"ok": True, "result": {}}
        Runner.started.append((op, a))
        while not Runner.release.wait(0.01):
            if self.killed.is_set():
                raise server.WorkerError("worker 'runner' closed its pipe")
        if isinstance(Runner.response, Exception):
            raise Runner.response
        return Runner.response

    def kill(self):
        self.killed.set()

    def stop(self):
        time.sleep(Runner.stop_s)


@pytest.fixture
def br(monkeypatch, tmp_path):
    fb = Bridge()
    monkeypatch.setattr(server, "B", fb)
    monkeypatch.setattr(server, "VERIFY", sup.VerifyRecord())
    monkeypatch.setattr(server, "Worker", Runner)
    monkeypatch.setattr(server.winui, "dialogs", lambda *a, **k: [])
    monkeypatch.setattr(server.winui, "click", lambda *a, **k: {"clicked": False})
    monkeypatch.setattr(server.solver_monitor, "solver_processes", lambda *a, **k: [])
    monkeypatch.setenv("JMAG_BRIDGE_HOME", str(tmp_path / "state"))
    Runner.response, Runner.started, Runner.stop_s, Runner.release = OK_RUN, [], 0.0, threading.Event()
    yield fb
    Runner.release.set()


def _done_job(**kw):
    return {"id": "r1", "study": "Load", "model": None, "started": time.time() - 5, "finished": time.time(),
            "done": True, "folder": None, "freq": None, "pid": 100, "response": OK_RUN, **kw}


# --------------------------------------------------------------------------- starting

def test_parallel_runs_start_only_one_solve(br):
    """Both calls used to pass the "already running" test while the first one awaited its pre-check."""
    async def go():
        out = await asyncio.gather(server.jmag_run("Load", wait_seconds=0), server.jmag_run("Other", wait_seconds=0))
        Runner.release.set()
        await asyncio.wait({br.job["future"]}, timeout=5)
        return out

    a, b = asyncio.run(go())
    assert [a["ok"], b["ok"]] == [True, False] and "started" in b["error"]["message"]
    assert [x[1]["study"] for x in Runner.started] == ["Load"] and br.job["study"] == "Load"
    assert server._STARTING == []


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1])
def test_bad_wait_seconds_starts_nothing(br, bad):
    for coro in (server.jmag_run("Load", wait_seconds=bad), server.jmag_run_cases("Load", wait_seconds=bad),
                 server.jmag_experiment("back_emf", "Load", {"poles": 8, "rpm": 1500, "wait_seconds": bad})):
        r = asyncio.run(coro)
        assert r["ok"] is False and "wait_seconds" in r["error"]["message"]
    assert Runner.started == [] and br.calls == []          # nothing duplicated, nothing solved


@pytest.mark.parametrize("cases", [[], [-1], [1, 1]])
def test_run_cases_rejects_useless_case_lists(br, cases):
    r = asyncio.run(server.jmag_run_cases("Load", cases=cases))     # [] used to "finish" with ok=true
    assert r["ok"] is False and "jmag_case_table" in r["error"]["hint"] and Runner.started == []


def test_finishing_a_run_does_not_block_the_event_loop(br):
    """runner.stop() waits for the process; it ran inside the event loop and froze every other tool call."""
    Runner.stop_s = 1.5
    Runner.release.set()
    t0 = time.time()
    st = asyncio.run(server.jmag_run("Load", wait_seconds=5))
    assert st["state"] == "finished" and st["ok"] is True and time.time() - t0 < 1.2


def test_checks_made_during_the_solve_do_not_verify_the_new_results(br):
    async def go():
        await server.jmag_run("Load", wait_seconds=0)
        server.VERIFY.mark_physics("Load", None, {"check": "kvl", "passed": True})     # read mid-solve
        refused = [await server.jmag_check("Load", "post"), await server.jmag_physics_check("Load", "power_balance")]
        Runner.release.set()
        await asyncio.wait({br.job["future"]}, timeout=5)
        await asyncio.sleep(0.05)
        return refused

    for r in asyncio.run(go()):
        assert r["ok"] is False and "jmag_run_status" in r["error"]["hint"]
    assert "physics-check" in server.VERIFY.unverified("Load")


# --------------------------------------------------------------------------- finishing

@pytest.mark.parametrize("exc,hint", [(server.WorkerError("pipe closed"), "jmag_status"),
                                      (TimeoutError("no answer within 120s"), "jmag_dialogs")])
def test_runner_failure_names_the_next_action(br, exc, hint):
    Runner.response = exc
    Runner.release.set()
    st = asyncio.run(server.jmag_run("Load", wait_seconds=5))
    assert st["ok"] is False and st["state"] == "failed"
    assert st["error"]["message"] == str(exc) and hint in st["error"]["hint"]


def test_post_check_that_cannot_read_is_not_a_pass(br):
    br.fail = {"list_results": "worker failed"}
    br.job = _done_job()
    st = asyncio.run(server.jmag_run_status())
    assert st["post"]["health"]["verdict"] == "FAIL"
    assert "CHECK_NOT_RUN" in {f["code"] for f in st["post"]["health"]["findings"]}
    assert server.VERIFY.post("Load") is None and "post" not in br.job
    br.fail = {}                                            # the next poll repeats the check
    st = asyncio.run(server.jmag_run_status())
    assert st["post"]["health"]["verdict"] == "PASS" and server.VERIFY.post("Load")


def test_unreadable_table_is_reported(br):
    br.fail = {"get_result": "boom"}
    r = asyncio.run(server.jmag_check("Load", "post"))
    assert r["result"]["verdict"] == "CHECK" and "CHECK_PARTIAL" in r["result"]["hint"]


def test_check_post_without_connection_is_an_error_not_a_verdict(br):
    br.fail = {"report": "not connected to a live JMAG-Designer"}
    r = asyncio.run(server.jmag_check("Load", "post"))
    assert r["ok"] is False and "not connected" in r["error"]["message"] and "result" not in r


def test_status_reconnects_a_restarted_main_worker(br):
    """A read that timed out during the solve restarts the main worker, and jmag_connect is refused until the end."""
    br.job = _done_job()
    br.fail = {"report": "not connected to a live JMAG-Designer"}
    orig = br.call

    async def call(op, timeout=600, **a):
        if op == "connect":
            br.fail = {}
            br.calls.append((op, a))
            return {"ok": True, "result": {}}
        return await orig(op, timeout, **a)

    br.call = call
    st = asyncio.run(server.jmag_run_status())
    assert st["ok"] is True and st["post"]["health"]["verdict"] == "PASS"
    assert [a["pid"] for o, a in br.calls if o == "connect"] == [100]


def test_nan_results_give_a_verdict_instead_of_a_crash(br):
    """The worker sends NaN as the string 'nan'; statistics on it raised, so the finished run was unreadable."""
    orig = br.table
    br.table = lambda study, name: {"columns": {"Torque": [1.0] * 240 + ["nan"]}, "unit": "N*m"} \
        if name == "Torque" else orig(study, name)
    br.job = _done_job()
    st = asyncio.run(server.jmag_run_status())
    assert "NON_FINITE" in {f["code"] for f in st["post"]["health"]["findings"]}
    assert st["post"]["result_summary"]["Torque"]["Torque"] == {"n": 241, "non_finite": 1}
    r = asyncio.run(server.jmag_get_result("Load", "Torque", max_points=241))
    assert r["ok"] and r["result"]["series"]["Torque"][-1] is None and "NaN" in r["warnings"][0]
    json.dumps(r, allow_nan=False)


def test_monitor_of_the_previous_run_is_not_progress(br, tmp_path, monkeypatch):
    import os
    f = tmp_path / "jmonitor"
    f.write_text("*End_of_Step\n" * 241)
    os.utime(f, (time.time() - 3600, time.time() - 3600))
    br.job = {**_done_job(done=False, folder=str(tmp_path), total_steps=241), "started": time.time() - 3}
    st = asyncio.run(server.jmag_run_status())
    assert st["steps_done"] == 0 and "percent" not in st            # was 100 % with ETA 0
    os.utime(f)
    assert asyncio.run(server.jmag_run_status())["percent"] == 100.0


def test_ui_query_timeout_is_not_a_dialog(br, monkeypatch):
    monkeypatch.setattr(server.winui, "dialogs", lambda *a, **k: [{"error": "dialogs.ps1 timed out after 60s"}])
    monkeypatch.setattr(server.sup, "solver_status", lambda folder: {"solver_processes": [], "stalled": False})
    assert asyncio.run(server.jmag_run_status())["state"] == "none"     # was "running"
    br.job = _done_job(done=False)
    assert "dialogs" not in asyncio.run(server.jmag_run_status())


# --------------------------------------------------------------------------- cancel

def _click(monkeypatch, on_abort):
    def click(button, *a, **k):
        if button == "Abort":
            on_abort()
        return {"clicked": True}
    monkeypatch.setattr(server.winui, "click", click)


def test_cancelled_run_is_never_ok_without_a_message(br, monkeypatch):
    """JMAG keeps partial results; on a static study or a non-English GUI nothing in the report gives it away."""
    _click(monkeypatch, Runner.release.set)

    async def go():
        await server.jmag_run("Load", wait_seconds=0)
        c = await server.jmag_cancel_run()
        return c, await server.jmag_run_status(), await server.jmag_check("Load", "post")

    c, st, chk = asyncio.run(go())
    assert c["ok"] and st["ok"] is False and st["cancelled"] is True and "partial" in st["error"]["message"]
    assert chk["result"]["passed"] is False and "RUN_INTERRUPTED" in chk["result"]["hint"]


def test_run_that_ends_before_the_abort_stays_finished(br, monkeypatch):
    async def go():
        await server.jmag_run("Load", wait_seconds=0)
        Runner.release.set()                                # finishes by itself; no window to press
        return await server.jmag_cancel_run(), await server.jmag_run_status()

    c, st = asyncio.run(go())
    assert any("finished by itself" in x for x in c["steps"]) and st["ok"] is True and "cancelled" not in st


def test_released_runner_does_not_overwrite_the_cancel_answer(br, monkeypatch):
    """Killing the runner makes its future fail; that used to replace 'cancelled by user' with a pipe error."""
    real = asyncio.sleep
    monkeypatch.setattr(server.asyncio, "sleep", lambda s: real(0.001))

    async def go():
        await server.jmag_run("Load", wait_seconds=0)
        await server.jmag_cancel_run()
        await asyncio.wait({br.job["future"]}, timeout=5)
        await real(0.05)
        return await server.jmag_run_status()

    st = asyncio.run(go())
    assert st["ok"] is False and st["error"]["message"] == "cancelled by user" and "jmag_status" in st["error"]["hint"]


def test_cancel_after_a_finished_job_reaches_a_gui_solve(br, monkeypatch):
    br.job = _done_job()
    monkeypatch.setattr(server.winui, "dialogs", lambda title_filter="", pid=None: [
        {"kind": "progress", "title": "Run Analysis", "buttons": ["Abort"]}])
    monkeypatch.setattr(server.sup, "solver_status", lambda folder: {"solver_processes": [], "calc_folders": []})
    _click(monkeypatch, lambda: None)
    r = asyncio.run(server.jmag_cancel_run())
    assert r["ok"] is True and r["owned"] is False and "pressed Abort" in r["steps"]


# --------------------------------------------------------------------------- cases

@pytest.mark.parametrize("rows,bad", [
    ([{"case": 0, "state": "finished"}, {"case": 1, "state": "failed", "errors": ["x"]}], [1]),
    ([{"case": 0, "state": "cancelled"}, {"case": 1, "state": "cancelled"}], [0, 1]),
    ([{"case": 0, "has_result": False}], [0])])
def test_cases_without_results_are_not_ok(br, rows, bad):
    Runner.response = {"ok": True, "result": {"cases": rows}}
    Runner.release.set()
    st = asyncio.run(server.jmag_run_cases("Load", wait_seconds=5))
    assert st["ok"] is False and st["state"] == "failed" and f"cases={bad}" in st["error"]["hint"]


# --------------------------------------------------------------------------- a main worker that is busy

def test_status_does_not_wait_behind_a_long_call(br, monkeypatch):
    """After a client-side timeout of jmag_import_cad the documented next step is jmag_status: it must answer."""
    monkeypatch.setattr(launcher, "running_instances", lambda: [])
    monkeypatch.setitem(server._INFLIGHT, "t", ("import_cad", time.time() - 400))
    br.install = type("I", (), {"as_dict": lambda self: {}})()
    br.main = type("W", (), {"alive": lambda self: True})()
    st = asyncio.run(server.jmag_status())
    assert st["ok"] and st["result"]["worker"]["busy"]["op"] == "import_cad" and br.calls == []


def test_main_worker_solve_is_visible_and_cancellable(br, monkeypatch):
    monkeypatch.setitem(server._INFLIGHT, "t", ("run", time.time() - 30))
    monkeypatch.setattr(server.sup, "solver_status", lambda folder: {"solver_processes": [], "stalled": False})
    br.job = _done_job()                                    # an older run: its result is not the current state
    st = asyncio.run(server.jmag_run_status())
    assert st["state"] == "running" and st["elapsed_s"] >= 30
    monkeypatch.setattr(server, "load_state", lambda: {"jmag_pid": 100})
    monkeypatch.setattr(server.winui, "dialogs", lambda title_filter="", pid=None: [{"kind": "progress", "title": "Run Analysis"}])
    _click(monkeypatch, lambda: None)
    r = asyncio.run(server.jmag_cancel_run())
    assert r["ok"] and br.calls == []                       # app_info would have waited behind the solve


def test_op_is_journalled_when_the_client_gave_up(monkeypatch):
    done = threading.Event()

    class W:
        def call(self, op, timeout, **a):
            done.wait(5)
            return {"ok": True, "result": {}}

    b = server.Bridge.__new__(server.Bridge)
    b.install, b.main, b.job, rows = object(), W(), None, []
    b._journal = lambda op, args, ok: rows.append((op, ok))

    async def go():
        t = asyncio.create_task(b.call("import_cad", 5))
        await asyncio.sleep(0.1)
        assert server._active_op()[0] == "import_cad"
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        assert server._active_op()[0] == "import_cad"       # still running in JMAG
        done.set()
        await asyncio.sleep(0.2)

    asyncio.run(go())
    assert rows == [("import_cad", True)] and server._active_op() is None


# --------------------------------------------------------------------------- connect

def test_connect_during_a_run_launches_nothing(br, monkeypatch):
    launched = []
    monkeypatch.setattr(launcher, "launch_detached", lambda install: launched.append(1) or {"pid": 5})
    br.job = _done_job(done=False)
    r = asyncio.run(server.jmag_connect(launch_new=True))
    assert r["ok"] is False and launched == [] and "jmag_run_status" in r["error"]["hint"]


@pytest.mark.skipif(server.os.name != "nt", reason="designer.exe pids")
def test_reused_pid_is_not_taken_for_jmag(br, monkeypatch):
    """After a reboot the remembered pid can belong to any program."""
    monkeypatch.setattr(launcher, "running_instances", lambda: [{"pid": 77, "title": "JMAG", "started": "x"}])
    monkeypatch.setattr(server, "load_state", lambda: {"jmag_pid": server.os.getpid()})
    r = asyncio.run(server.jmag_connect())
    assert r["ok"] is False and r["running_instances"][0]["pid"] == 77
    r = asyncio.run(server.jmag_connect(pid=server.os.getpid()))
    assert r["ok"] is False and "designer.exe" in r["error"]["message"]
    assert not [c for c in br.calls if c[0] == "connect"]
