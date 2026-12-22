"""Argument names, process-query failures and dialog scoping at the tool boundary."""
import asyncio
import json
import subprocess
import sys

import pytest

from jmag_bridge import server, server_support as sup, solver_monitor, winui

from test_audit_run_contract import _done_job, br  # noqa: F401  (fixture)

windows = pytest.mark.skipif(sys.platform != "win32", reason="PowerShell")


# --------------------------------------------------------------------------- unknown argument names

def _call(name, args):
    """Tool call through the SDK server (the path of a real client); the text content parsed."""
    res = asyncio.run(server.mcp.call_tool(name, args))
    content = res[0] if isinstance(res, tuple) else getattr(res, "content", res)
    return json.loads(content[0].text), res


def test_misspelt_argument_is_refused_before_anything_runs(br):
    r, _ = _call("jmag_run", {"study": "Load", "wait": 3})
    assert r["ok"] is False and r["error"]["type"] == "UnknownArgument"
    assert "'wait' (did you mean 'wait_seconds'?)" in r["error"]["message"] and "nothing was run" in r["error"]["message"]
    assert "check_first" in r["error"]["hint"] and br.calls == [] and br.job is None


def test_a_misspelt_required_argument_gets_the_suggestion_not_a_validation_dump(br):
    r, _ = _call("jmag_list_results", {"studdy": "Load"})
    assert "did you mean 'study'" in r["error"]["message"] and br.calls == []


def test_image_tools_refuse_in_their_own_shape(br):
    r, _ = _call("jmag_contour_image", {"study": "Load", "stepp": 3})
    assert r["ok"] is False and "'step'" in r["error"]["message"] and br.calls == []


def test_client_metadata_and_extras_on_zero_parameter_tools_pass(br):
    assert _call("jmag_units", {"convert": "speed", "value": 60, "from_unit": "rpm", "to_unit": "rad/s", "_meta": 1})[0]["ok"]
    assert _call("jmag_summary", {"random_string": "x"})[0]["ok"] and br.calls


def test_every_registered_tool_has_its_parameters_recorded():
    for t in asyncio.run(server.mcp.list_tools()):
        schema = getattr(t, "inputSchema", None) or getattr(t, "input_schema")
        assert set(server._TOOLS[t.name][0]) == set(schema.get("properties", {})), t.name


def test_unknown_arguments_without_a_close_name():
    msg = sup.unknown_arguments("t", ("study", "path"), {"zzz": 1, "study": "a"})["error"]
    assert "did you mean" not in msg["message"] and msg["hint"].startswith("arguments of t: study, path")
    assert sup.unknown_arguments("t", ("study",), {"study": "a"}) is None


# --------------------------------------------------------------------------- a failed process query is not "no solver"

FAILED = solver_monitor.ProcessList(error="WMI is down")


def test_failed_query_is_told_apart_from_no_solver(monkeypatch):
    monkeypatch.setattr(solver_monitor.os, "name", "nt")
    monkeypatch.setattr(solver_monitor, "_powershell", lambda s, t: "")                  # aborted half-way
    r = solver_monitor.solver_processes()
    assert r == [] and "failed" in solver_monitor.query_error(r)
    monkeypatch.setattr(solver_monitor, "_powershell", lambda s, t: solver_monitor._END + "\n")   # ran, no rows
    r = solver_monitor.solver_processes()
    assert r == [] and solver_monitor.query_error(r) is None

    def timeout(s, t):
        raise subprocess.TimeoutExpired("powershell", t)
    monkeypatch.setattr(solver_monitor, "_powershell", timeout)
    assert "timed out" in solver_monitor.query_error(solver_monitor.solver_processes())
    st = sup.solver_status(None)
    assert st["solver_processes"] == [] and "timed out" in st["solver_query_error"]


@windows
def test_a_real_query_reports_success_and_a_broken_one_does_not():
    assert solver_monitor.query_error(solver_monitor.solver_processes()) is None
    with pytest.raises(OSError):
        solver_monitor._query("Get-CimInstance No_Such_Class", 60)


@pytest.mark.parametrize("answers", [[FAILED], [[{"pid": 1}], FAILED], [[{"pid": 1}]] * 21 + [FAILED]])
def test_cancel_does_not_claim_a_verified_stop_without_an_answer(br, monkeypatch, answers):
    """Query fails before the Abort, after it, or after the kill: never solver_stopped_verified=true."""
    seen = iter(answers)
    monkeypatch.setattr(server.solver_monitor, "solver_processes", lambda folder=None, **k: next(seen, FAILED))
    monkeypatch.setattr(server.solver_monitor, "kill_solver", lambda folder: [1])

    async def nosleep(s):
        return None
    monkeypatch.setattr(server.asyncio, "sleep", nosleep)
    steps = []
    assert asyncio.run(server._abort_protocol("C:/w/Case1", steps)) is False
    assert "could not be listed (WMI is down)" in steps[-1]


def test_cancel_tool_passes_the_unknown_state_on(br, monkeypatch):
    monkeypatch.setattr(server.solver_monitor, "solver_processes", lambda *a, **k: FAILED)
    br.job = _done_job(done=False, folder="C:/w/Case1", future=None)

    async def abort(steps, pid, job=None):
        br.job["done"] = True
        steps.append("pressed Abort")
    monkeypatch.setattr(server, "_press_abort", abort)
    r = asyncio.run(server.jmag_cancel_run())
    assert r["solver_stopped_verified"] is False and "not verified stopped" in r["hint"]


def test_run_status_without_a_job_says_unknown(br, monkeypatch):
    monkeypatch.setattr(server.solver_monitor, "solver_processes", lambda *a, **k: FAILED)
    st = asyncio.run(server.jmag_run_status())
    assert st["ok"] is False and st["state"] == "unknown" and "WMI is down" in st["error"]["message"]


# --------------------------------------------------------------------------- quit, dialogs

def test_quit_allows_a_long_save(monkeypatch):
    seen = {}

    async def run_op(op, timeout=600, **a):
        seen.update(op=op, timeout=timeout)
        return {"ok": False}
    monkeypatch.setattr(server, "run_op", run_op)
    asyncio.run(server.jmag_quit(save=True))
    assert seen == {"op": "quit_app", "timeout": 600}           # a save took 119.9 s against a 120 s limit


@pytest.mark.parametrize("arg, connected, want", [(None, 7, {"pid": 7}), (None, None, {}), (9, 7, {"pid": 9}), (0, 7, {})])
def test_dialogs_look_at_the_connected_instance_by_default(monkeypatch, arg, connected, want):
    seen = []
    monkeypatch.setattr(server, "_connected_pid", lambda: connected)
    monkeypatch.setattr(server.winui, "dialogs", lambda t="", **k: seen.append(k) or [])
    monkeypatch.setattr(server.winui, "click", lambda b, t="", **k: seen.append(k) or {"clicked": True})
    asyncio.run(server.jmag_dialogs(pid=arg))
    asyncio.run(server.jmag_dialogs(click="No", pid=arg))
    asyncio.run(server.jmag_dialogs(click="Cancel", pid=arg))      # looks for a progress window first
    assert seen == [want] * 4


@windows
def test_dialog_script_accepts_an_owner_pid():
    assert winui.dialogs(pid=4) == []           # not a JMAG process: no rows, and no error row


@pytest.mark.parametrize("alive", [True, False])
def test_cancel_reports_a_designer_that_died_with_the_solve(br, monkeypatch, alive):
    """Seen live on 23.0: after the client (and its runner) was killed, the stop took Designer down; the tool said ok."""
    from jmag_bridge.worker import ops
    monkeypatch.setattr(ops, "pid_alive", lambda pid: alive)
    out = asyncio.run(server._with_designer_state({"ok": True, "hint": "x"}, 58908))
    assert out["designer_alive"] is alive and ("launch_new=true" in out["hint"]) is not alive
    br.job = _done_job(done=False, folder=None, future=None)

    async def abort(steps, pid, job=None):
        br.job["done"] = True
    monkeypatch.setattr(server, "_press_abort", abort)
    assert asyncio.run(server.jmag_cancel_run())["designer_alive"] is alive


def test_progress_counts_the_last_run_of_an_appended_monitor(tmp_path):
    def run(n):
        return "".join(f"*CONTROL_DATA      2\n         {k}    {k * 1e-3:.10e}\n*End_of_Step   999999\n         1         0\n"
                       for k in range(1, n + 1))
    (tmp_path / "jmonitor").write_text(run(310) + run(12))
    assert solver_monitor.progress(tmp_path)["steps_done"] == 12
    (tmp_path / "jmonitor").write_text(run(129))
    assert solver_monitor.progress(tmp_path)["steps_done"] == 129
