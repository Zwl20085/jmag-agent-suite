"""Tool boundary: exceptions become envelopes, inputs are validated before JMAG is touched, checks are not vacuous."""
import asyncio
import json

import pytest

from jmag_bridge import docs_index, server, server_support as sup

from test_audit_run_contract import br  # noqa: F401  (fixture)
from test_server_contract import F_E, N


def _tools():
    return {t.name: t for t in asyncio.run(server.mcp.list_tools())}


def _env(out):
    return json.loads(out[0]) if isinstance(out, list) else out


# --------------------------------------------------------------------------- guard

def test_exceptions_become_envelopes(br, monkeypatch):
    def boom():
        raise server.WorkerError("JMAG-Designer installation not found. Set JMAG_HOME ...")

    br.need_install = boom
    for r in (asyncio.run(server.jmag_connect()), asyncio.run(server.jmag_run("Load"))):
        assert r["ok"] is False and "JMAG_HOME" in r["error"]["hint"] and "seconds" in r

    async def crash(op, timeout=600, **a):
        raise RuntimeError("kaputt")

    br.call = crash
    r = _env(asyncio.run(server.jmag_model_image()))                # an image tool keeps its list shape
    assert r["ok"] is False and r["error"]["message"] == "kaputt" and "jmag_status" in r["error"]["hint"]


def test_guarded_tool_over_the_sdk_keeps_schema_and_message(br):
    t = _tools()["jmag_run"]
    schema = getattr(t, "inputSchema", None) or getattr(t, "input_schema")
    assert {"study", "wait_seconds", "overwrite", "check_first", "force", "model"} <= set(schema["properties"])
    assert schema["required"] == ["study"]


def test_annotations():
    def hint(name, *keys):
        a = _tools()[name].annotations
        return next((getattr(a, k) for k in keys if getattr(a, k, None) is not None), None)

    ro, de = ("readOnlyHint", "read_only_hint"), ("destructiveHint", "destructive_hint")
    assert all(hint(n, *ro) is not None for n in _tools())
    for n in ("jmag_status", "jmag_run_status", "jmag_get_result", "jmag_check", "jmag_docs_search"):
        assert hint(n, *ro) is True, n
    for n in ("jmag_run", "jmag_delete_study", "jmag_quit", "jmag_exec_python", "jmag_cancel_run"):
        assert hint(n, *ro) is False and hint(n, *de) is True, n


def test_nan_never_reaches_the_client():
    assert sup.json_safe({"a": [1.0, float("nan")], "b": (float("inf"),)}) == {"a": [1.0, None], "b": [None]}
    assert "NaN" not in server.with_image({"ok": True, "result": {"v": float("nan")}})[0]


# --------------------------------------------------------------------------- inputs

@pytest.mark.parametrize("call,word", [
    (lambda: server.jmag_set_properties("S", {"ModelThickness": float("nan")}), "values.ModelThickness"),
    (lambda: server.jmag_set_properties("S", {}), "values"),
    (lambda: server.jmag_add_current("S", "C", ["a"], 10, float("inf")), "current"),
    (lambda: server.jmag_add_current("S", "C", [], 10, 1), "parts"),
    (lambda: server.jmag_add_current("S", "C", ["a"], 0, 1), "turns"),
    (lambda: server.jmag_set_material("S", [], "Copper"), "parts"),
    (lambda: server.jmag_suppress_parts([]), "parts"),
    (lambda: server.jmag_rename_parts([]), "renames"),
    (lambda: server.jmag_mesh_size("S", ["a"], 0), "size"),
    (lambda: server.jmag_set_step("S"), "nothing"),
    (lambda: server.jmag_set_step("S", steps=0, time_step=1e-3), "steps"),
    (lambda: server.jmag_set_step("S", steps=10, time_step=-1e-3), "time_step"),
    (lambda: server.jmag_get_result("S", "Torque", max_points=0), "max_points"),
    (lambda: server.jmag_get_result("S", "Torque", electrical_frequency_hz=-50), "electrical_frequency_hz"),
    (lambda: server.jmag_exec_python("  "), "code"),
    (lambda: server.jmag_exec_python("1", timeout_s=0), "timeout_s"),
    (lambda: server.jmag_experiment("back_emf", "S", {"poles": 8}, action="analyse"), "action"),
    (lambda: server.jmag_make_report("t", [], "x"), "studies"),
    (lambda: server.jmag_import_dxf("  "), "path"),
])
def test_bad_input_is_refused_before_jmag(br, call, word):
    r = asyncio.run(call())
    assert r["ok"] is False and word in r["error"]["message"] and r["error"]["hint"], r
    assert br.calls == []


def test_paths_are_resolved_in_the_server(br, monkeypatch, tmp_path):
    """The worker runs in the state folder: a relative path meant another file there."""
    monkeypatch.chdir(tmp_path)
    asyncio.run(server.jmag_import_dxf("Zeichnung \u00e4 1.dxf"))
    assert br.calls[-1][1]["path"] == str(tmp_path / "Zeichnung \u00e4 1.dxf")


@pytest.mark.parametrize("call", [
    lambda p: server.jmag_contour_image("S", path=p), lambda p: server.jmag_circuit_image("S", path=p),
    lambda p: server.jmag_export_table("S", p), lambda p: server.jmag_case_report("S", p),
    lambda p: server.jmag_journal(export_script=p)])
def test_outputs_never_overwrite_another_file_type(br, tmp_path, call):
    p = tmp_path / "motor.jproj"
    p.write_text("project")
    r = _env(asyncio.run(call(str(p))))
    assert r["ok"] is False and "must end with" in r["error"]["message"] and br.calls == []
    assert p.read_text() == "project"


def test_out_path_folder_and_missing_extension(tmp_path):
    assert server.out_path("c", str(tmp_path / "new" / "a")) == str(tmp_path / "new" / "a.png")
    assert (tmp_path / "new").is_dir()
    assert server.out_path("c", str(tmp_path)).startswith(str(tmp_path / "c_"))


def test_save_as_does_not_replace_another_project(br, tmp_path):
    p = tmp_path / "other.jproj"
    p.write_text("x")
    r = asyncio.run(server.jmag_save_project(str(p)))
    assert r["ok"] is False and "overwrite=true" in r["error"]["hint"]
    assert "project_save" not in [c[0] for c in br.calls]
    asyncio.run(server.jmag_save_project(str(p), overwrite=True))
    asyncio.run(server.jmag_save_project(str(tmp_path / "new.jproj")))
    assert [c[0] for c in br.calls].count("project_save") == 2


def test_cancel_button_of_a_progress_window_is_refused(monkeypatch):
    clicks = []
    rows = [{"kind": "progress", "title": "Run Analysis"}]
    monkeypatch.setattr(server.winui, "dialogs", lambda *a, **k: rows)
    monkeypatch.setattr(server.winui, "click", lambda *a, **k: clicks.append(a) or {"clicked": True})
    r = asyncio.run(server.jmag_dialogs(click="Cancel"))
    assert r["ok"] is False and "jmag_cancel_run" in r["error"]["hint"] and clicks == []
    rows[0]["kind"] = "modal"
    assert asyncio.run(server.jmag_dialogs(click="Cancel"))["clicked"] is True


def test_screenshot_timeout_row(monkeypatch, tmp_path):
    monkeypatch.setattr(server.winui, "screenshots", lambda d: [{"error": "winshot.ps1 timed out after 60s"}])
    out = asyncio.run(server.jmag_screenshot(str(tmp_path)))
    assert len(out) == 1 and "timed out" in out[0]


# --------------------------------------------------------------------------- results

def test_series_never_exceed_max_points(br):
    r = asyncio.run(server.jmag_get_result("Load", "Torque", max_points=200))       # 241 rows: stride was 1
    assert N == 241 and r["result"]["stride"] == 2 and len(r["result"]["x"]) <= 200


def test_no_period_statistics_from_less_than_one_period(br):
    r = asyncio.run(server.jmag_get_result("Load", "Circuit Current", electrical_frequency_hz=F_E / 10))
    st = r["result"]["stats"]["CoilU"]
    assert "last_period" not in st and "less than one electrical period" in st["last_period_note"]


def test_property_mismatch_is_a_warning(br):
    async def call(op, timeout=600, **a):
        return {"ok": True, "result": {"applied": {"Step": {"set": 5, "read": 4, "mismatch": True}, "_unknown": {}}}}

    br.call = call
    r = asyncio.run(server.jmag_set_properties("S", {"Step": 5}))
    assert r["ok"] is True and "Step" in r["warnings"][0]


def test_export_names_tables_that_do_not_exist(br, tmp_path):
    r = asyncio.run(server.jmag_export_results("Load", str(tmp_path), tables=["Torqe"]))
    assert r["ok"] is False and "Torqe" in r["error"]["message"] and "jmag_list_results" in r["error"]["hint"]


def test_loss_study_abort_is_not_ok(br):
    async def call(op, timeout=600, **a):
        if op == "run":
            return {"ok": True, "result": {"has_result": True, "errors": ["The solver module jam was aborted."]}}
        return {"ok": True, "result": {}}

    br.call = call
    r = asyncio.run(server.jmag_loss_study(study="Load", name="L", parts=["a"], frequency_hz=100))
    assert r["ok"] is False and "aborted" in r["error"]["message"] and "losses" not in r["result"]


def test_report_with_no_readable_study_is_an_error(br, tmp_path):
    br.fail = {"study_facts": "study 'X' not found"}
    r = asyncio.run(server.jmag_make_report("t", ["X"], str(tmp_path / "r")))
    assert r["ok"] is False and "not found" in r["error"]["message"] and not (tmp_path / "r").exists()


# --------------------------------------------------------------------------- checks that did not check

def test_all_zero_kvl_does_not_pass(br):
    br.table = lambda study, name: {"columns": {c: [0.0] * N for c in ("C", "P")}, "unit": ""}
    r = asyncio.run(server.jmag_physics_check("Load", "kvl", coil="C", probe="P", resistance=0.1))
    assert r["ok"] is True and r["result"]["passed"] is False and r["result"]["verdict"] == "UNVERIFIED"
    assert "physics-check" in server.VERIFY.unverified("Load")       # it does not count as a check


def test_symbolic_resistance_is_missing_not_a_crash(br):
    facts = {"circuit": {"has_circuit": True, "components": [
        {"name": "C", "type": "Coil", "properties": [{"name": "Resistance", "value": "Rph"}]}]}}
    vals, used = sup.physics_defaults(facts, "kvl", None, None, None, None, None)
    assert vals["resistance"] is None and "resistance" not in used


@pytest.mark.parametrize("op,args", [("delete_study", {"study": "Load"}),
                                     ("case_table_set", {"study": "Load", "current_case": 1}),
                                     ("exec_python", {"code": "app.GetModel(0).GetStudy(0).Run()"})])
def test_operations_that_replace_results_drop_the_record(br, op, args):
    server.VERIFY.mark_post("Load", None, "PASS")
    asyncio.run(server.run_op("exec_python", 5, code="result = app.NumModels()"))
    assert server.VERIFY.post("Load")
    asyncio.run(server.run_op(op, 5, **args))
    assert server.VERIFY.post("Load") is None


# --------------------------------------------------------------------------- manual index

def test_empty_manual_index_is_not_cached(tmp_path, monkeypatch):
    monkeypatch.setenv("JMAG_BRIDGE_HOME", str(tmp_path / "state"))
    inst = type("I", (), {"home": tmp_path, "version": "23.0"})()
    d = docs_index.DocsIndex(inst)
    with pytest.raises(OSError):
        d.ensure()
    d.dir.mkdir(parents=True, exist_ok=True)
    (d.dir / "index.json").write_text("[]")                         # left by an older version / a killed build
    with pytest.raises(OSError):
        docs_index.DocsIndex(inst).ensure()
    (d.dir / "index.json").write_text(json.dumps([{"file": "a.html", "title": "t", "text": "x" * 50}]))
    assert docs_index.DocsIndex(inst).ensure()["documents"] == 1


def test_docs_page_says_when_text_is_cut(br, monkeypatch):
    br.docs = type("D", (), {"page": lambda self, page, n: "abcdefghij"[:n]})()
    r = asyncio.run(server.jmag_docs_page("p.html", max_chars=4))["result"]
    assert r["text"] == "abcd" and r["total_chars"] == 10 and r["next_offset"] == 4
    r = asyncio.run(server.jmag_docs_page("p.html", max_chars=40, offset=4))["result"]
    assert r["text"] == "efghij" and "next_offset" not in r


def test_journal_rows_are_cut_for_display(br, tmp_path):
    br.journal = tmp_path / "j.jsonl"
    br.journal.write_text(json.dumps({"session": "test", "op": "exec_python", "args": {"code": "x" * 50000}}) + "\n")
    r = asyncio.run(server.jmag_journal())
    assert len(json.dumps(r)) < 2000 and "50000 characters" in r["result"]["last"][0]["args"]["code"]
