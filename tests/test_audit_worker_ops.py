"""worker/ops.py against a fake JMAG with parts, conditions, circuit and materials: a refused or failed op leaves the
model as it was, and an op never reports ok for something JMAG did not do."""
import os

import pytest

from jmag_bridge.worker import ops


class Obj:
    """Named object with properties (SetValue / GetValue / types) like JMAG's conditions and components."""

    def __init__(self, name="", props=None, ctype="Torque"):
        self.name, self.props, self.ctype = name, dict(props or {}), ctype

    def IsValid(self):
        return True

    def GetName(self):
        return self.name

    def SetName(self, n):
        self.name = n

    def GetScriptTypeName(self):
        return self.ctype

    def GetPropertyNames(self):
        return list(self.props)

    def GetPropertyType(self, n):
        return "Double"

    def GetValue(self, n):
        return self.props[n]

    def SetValue(self, n, v):
        self.props[n] = v


class Sel:
    def __init__(self, parts=()):
        self.parts = list(parts)

    def IsValid(self):
        return True

    def Clear(self):
        self.parts = []

    def SelectPart(self, n):
        self.parts.append(n)

    def NumParts(self):
        return len(self.parts)

    def PartID(self, i):
        return self.parts[i]


class Cond(Obj):
    def __init__(self, name, ctype="Torque", props=None):
        Obj.__init__(self, name, {"TargetType": 0} if props is None else props, ctype)
        self.sel, self.subs, self.link = [], [], ""

    def ClearParts(self):
        self.sel = []

    def GetSelection(self):
        return Sel(self.sel)

    def AddSelected(self, sel):
        self.sel = self.sel + [p for p in sel.parts if p not in self.sel]

    def SetLink(self, n):
        self.link = n

    def GetLink(self):
        return self.link

    def NumSubConditions(self):
        return len(self.subs)

    def GetSubCondition(self, k):
        return self.subs[k]

    def CreateSubCondition(self, t, n):
        self.subs.append(Cond(n, t, {"Direction2D": 0}))
        return self.subs[-1]


class Part(Obj):
    def __init__(self, pid, name):
        Obj.__init__(self, name)
        self.pid = pid

    def ID(self):
        return self.pid

    def CentroidPosition(self):
        return Pt(0, 0, 0)

    PointInPart = CentroidPosition

    def Area(self):
        return 1.0


class Pt:
    def __init__(self, x, y, z):
        self.xyz = (x, y, z)

    def GetX(self):
        return self.xyz[0]

    def GetY(self):
        return self.xyz[1]

    def GetZ(self):
        return self.xyz[2]


class Model(Obj):
    def __init__(self, name="M", parts=("Core", "U+", "U-"), studies=()):
        Obj.__init__(self, name)
        self.parts = [Part(i + 1, n) for i, n in enumerate(parts)]
        self.studies = list(studies)

    def GetDimension(self):
        return 2

    def NumParts(self):
        return len(self.parts)

    def GetPartByIndex(self, i):
        return self.parts[i]

    def GetPart(self, pid):
        return next((p for p in self.parts if p.pid == pid), None)

    def NumStudies(self):
        return len(self.studies)

    def GetStudy(self, i):
        return self.studies[i]


class Circuit(Obj):
    def __init__(self, comps=()):
        Obj.__init__(self)
        self.comps = [Obj(c, {"Turn": 1.0, "Resistance": 0.0}) for c in comps]

    def NumComponents(self):
        return len(self.comps)

    def GetComponent(self, ref):
        return self.comps[ref] if isinstance(ref, int) else next((c for c in self.comps if c.name == ref), None)

    def CreateComponent(self, t, n):
        self.comps.append(Obj(n, {"Turn": 1.0, "Resistance": 0.0}, t))
        return self.comps[-1]

    def CreateInstance(self, *a):
        return Obj()

    def CreateWire(self, *a):
        return Obj()


class Table(Obj):
    def __init__(self, title, cols, rows):
        Obj.__init__(self, title)
        self.cols, self.rows = cols, rows

    def GetRows(self):
        return len(self.rows)

    def GetCols(self):
        return len(self.cols)

    def GetColName(self, j):
        return self.cols[j]

    def GetTimeUnit(self):
        return "s"

    def GetValueUnit(self):
        return "W"

    def GetTime(self, k):
        return 0.1 * k

    def GetStep(self, k):
        return k + 1

    def GetValue(self, k, col):
        return self.rows[k][col if isinstance(col, int) else self.cols.index(col)]


class Study(Obj):
    def __init__(self, name="S", conds=(), comps=("CoilU",), results=(), n_cases=1, tables=()):
        Obj.__init__(self, name, ctype="Transient2D")
        self.conds, self.circuit = list(conds), Circuit(comps)
        self.results, self.n_cases, self.case, self.tables = set(results), n_cases, 0, list(tables)
        self.log, self.materials = [], {}
        self.step = Obj("step", {"StepType": 1, "Step": 10, "TimeStep": 0.0, "EndPoint": 0.02, "StepDivision": 1})
        self.locked = False   # result files that JMAG cannot delete

    def GetStep(self):
        return self.step

    def GetConditionTypes(self):
        return ["Torque", "FEMCoil", "Current"]

    def NumConditions(self):
        return len(self.conds)

    def GetCondition(self, i):
        return self.conds[i]

    def DeleteCondition(self, name):
        self.conds = [c for c in self.conds if c.name != name]

    def CreateCondition(self, ctype, name):
        self.conds.append(Cond(name, ctype))
        return self.conds[-1]

    def HasCircuit(self):
        return True

    def GetCircuit(self):
        return self.circuit

    # results
    def HasResult(self):
        return self.case in self.results

    def CaseHasResult(self, c):
        return c in self.results

    def DeleteResult(self):                      # JMAG: "Deletes results of all cases."
        self.results.clear()

    def DeleteResultCurrentCase(self):
        if not self.locked:
            self.results.discard(self.case)

    def DeleteResultCase(self, c):
        if not self.locked:
            self.results.discard(c)

    def GetCurrentCase(self):
        return self.case

    def SetCurrentCase(self, c):
        self.case = c

    def GetDesignTable(self):
        return self

    def NumCases(self):
        return self.n_cases

    def IsActive(self, c):
        return True

    def SetActive(self, c, v):
        pass

    def Run(self):
        self.log.append(("Run", self.case))

    def GetReport(self):
        return self

    def NumErrorMessages(self):
        return 0

    NumWarningMessages = NumElements = NumErrorMessages

    def GetCalculationFolder(self):
        return "C:/w/Case1"

    CalculationFolder = GetCalculationFolder

    def GetResultTable(self):
        return self

    def NumTables(self):
        return len(self.tables)

    def GetData(self, i):
        return self.tables[i]

    # materials
    def SetMaterialByName(self, part, mat):
        self.materials[part] = Magnet(mat)

    def GetMaterial(self, part):
        return self.materials.get(part)


class Magnet(Obj):
    outward, pattern = True, "Parallel"

    def GetListPatterns(self):
        return ["Parallel", "Radial"]

    def SetPattern(self, p):
        self.pattern = p

    def GetPattern(self):
        return self.pattern

    def SetOrientation(self, v):
        self.outward = v

    def GetOrientation(self):
        return self.outward

    def SetDirectionXYZ(self, *v):
        self.direction = v


class App(Obj):
    def __init__(self, models=(), current=None):
        Obj.__init__(self)
        self.models, self.current = list(models), current
        self.running, self.project, self.messages, self.error, self.quit = False, "", [], False, False
        self.ignore_paths = False

    def HasRunningProcess(self):
        return self.running

    def NumModels(self):
        return len(self.models)

    def GetModel(self, ref):
        return self.models[ref] if isinstance(ref, int) else next((m for m in self.models if m.name == ref), None)

    def GetCurrentModel(self):
        return self.models[0]

    def GetCurrentStudy(self):
        return self.current

    def GetProjectPath(self):
        return self.project

    def VersionString(self, full):
        return "23.0"

    GetProjectName = GetProjectPath

    def NewProject(self, name):
        self.project = ""

    def SaveAs(self, path):
        if not self.ignore_paths:
            self.project = path.replace("\\", "/")
            open(path, "w").close()

    def Load(self, path):
        if not self.ignore_paths:
            self.project = path.replace("\\", "/")

    def Save(self):
        self.error = self.ignore_paths

    def Quit(self):
        self.quit = True

    def ClearError(self):
        self.error = False

    def ClearWarning(self):
        pass

    def HasError(self):
        return self.error

    def HasWarning(self):
        return False

    def GetAllMessages(self):
        return self.messages

    def CreatePoint(self, *xyz):
        return Pt(*xyz)

    def FunctionFactory(self):
        return self

    def Sin(self, *a):
        return a


def make(study=None, model=None, monkeypatch=None):
    s = study or Study()
    m = model or Model()
    m.studies = m.studies or [s]
    ctx = ops.Context(None)
    ctx.app = App([m], s)
    ctx._material_names = ["NdFeB", "Copper"]
    ops._APP[0] = ctx.app
    return ctx, s, m


# --------------------------------------------------------------------------- run: results of other cases

def test_run_overwrite_keeps_the_results_of_the_other_cases():
    ctx, s, _ = make(Study(results={0, 1, 2}, n_cases=3))
    s.Run = lambda: s.results.add(s.case)
    assert ops.run(ctx, "S")["has_result"]
    assert s.results == {0, 1, 2}


def test_run_refused_while_solving_deletes_nothing():
    ctx, s, _ = make(Study(results={0}))
    ctx.app.running = True
    with pytest.raises(ops.OpError, match="already running"):
        ops.run(ctx, "S")
    assert s.results == {0}


@pytest.mark.parametrize("method", ["loop", "all_cases"])
def test_run_cases_never_reports_undeletable_old_results_as_new(method):
    ctx, s, _ = make(Study(results={0, 1}, n_cases=2))
    s.locked = True
    s.RunAllCases = s.Run
    with pytest.raises(ops.OpError) as e:
        ops.run_cases(ctx, "S", method=method)
    assert s.log == []                      # nothing solved
    assert "deleted" in str(e.value.data) or "delete" in e.value.message


def test_run_cases_refuses_an_empty_list_and_solves_a_repeated_case_once():
    ctx, s, _ = make(Study(n_cases=3))
    with pytest.raises(ops.OpError, match="nothing to run"):
        ops.run_cases(ctx, "S", cases=[])
    s.Run = lambda: (s.log.append(s.case), s.results.add(s.case))
    ops.run_cases(ctx, "S", cases=[2, 0, 2])
    assert s.log == [2, 0]


def test_case_scope_refuses_when_jmag_does_not_switch():
    ctx, s, _ = make(Study(results={0, 1}, n_cases=2, tables=[Table("Torque: N.m", ["T"], [[1.0]])]))
    s.SetCurrentCase = lambda c: None
    with pytest.raises(ops.OpError, match="did not switch"):
        ops.get_result(ctx, "S", "Torque", case=1)


# --------------------------------------------------------------------------- parts sharing a name

def test_reference_to_a_shared_part_name_is_refused():
    ctx, s, m = make(model=Model(parts=("Magnet", "Magnet", "Core")))
    for ref in ("Magnet", 1, 2):
        with pytest.raises(ops.OpError, match="2 parts are named"):
            ops.add_condition(ctx, "S", "Torque", "T", parts=[ref])
    assert s.conds == []
    with pytest.raises(ops.OpError, match="2 parts are named"):   # both ids collapsed to one name: count matched
        ops.add_condition(ctx, "S", "Torque", "T", parts=[1, 2])


def test_rename_by_id_hits_that_part_when_names_repeat():
    ctx, _, m = make(model=Model(parts=("Magnet", "Magnet")))
    ops.rename_parts(ctx, [{"part": 2, "name": "MagnetS"}])
    assert [p.name for p in m.parts] == ["Magnet", "MagnetS"]


def test_rename_swap_and_validation_before_any_rename():
    ctx, _, m = make(model=Model(parts=("A", "B")))
    ops.rename_parts(ctx, [{"part": "A", "name": "B"}, {"part": "B", "name": "A"}])
    assert [p.name for p in m.parts] == ["B", "A"]
    with pytest.raises(ops.OpError):
        ops.rename_parts(ctx, [{"part": "A", "name": "X"}, {"part": "nope", "name": "Y"}])
    assert [p.name for p in m.parts] == ["B", "A"]


def test_a_single_part_name_is_not_split_into_letters():
    ctx, s, _ = make()
    assert ops.add_condition(ctx, "S", "Torque", "T", parts="Core")["parts"] == ["Core"]


# --------------------------------------------------------------------------- conditions: no debris

def test_unknown_property_applies_nothing():
    o = Obj("x", {"A": 1, "B": 2})
    with pytest.raises(ops.OpError, match="no property was set"):
        ops.set_props(o, {"A": 5, "Bee": 7})
    assert o.props == {"A": 1, "B": 2}
    with pytest.raises(ops.OpError, match="'unit'"):
        ops.set_props(o, {"A": {"value": 5}})


def test_failed_add_condition_leaves_no_condition_and_can_be_retried():
    ctx, s, _ = make()
    with pytest.raises(ops.OpError, match="removed"):
        ops.add_condition(ctx, "S", "Torque", "T", parts=["Core"], properties={"Targettype": 1})
    assert s.conds == []
    ops.add_condition(ctx, "S", "Torque", "T", parts=["Core"])


@pytest.mark.parametrize("kw", [{"parts": ["nope"]}, {"parts": ["Core"], "properties": {"Bad": 1}}])
def test_failed_replace_keeps_the_old_condition(kw):
    old = Cond("T")
    ctx, s, _ = make(Study(conds=[old]))
    with pytest.raises(ops.OpError):
        ops.add_condition(ctx, "S", "Torque", "T", replace=True, **kw)
    assert s.conds == [old]


@pytest.mark.parametrize("sides", [
    [], [{"parts": []}], [{"parts": ["U+"], "direction": "sideways"}],
    [{"parts": ["U+"]}, {"parts": ["nope"], "direction": "down"}],
    [{"parts": ["U+"]}, {"parts": ["U+"], "direction": "down"}],      # go and return in one part cancel
])
def test_fem_coil_with_bad_sides_changes_nothing(sides):
    old = Cond("PhaseU", "FEMCoil")
    ctx, s, _ = make(Study(conds=[old]))
    with pytest.raises(ops.OpError):
        ops.add_fem_coil(ctx, "S", "PhaseU", "CoilU", sides, turns=40, replace=True)
    assert s.conds == [old] and s.circuit.comps[0].props["Turn"] == 1.0


def test_fem_coil_name_clash_does_not_change_the_turns():
    ctx, s, _ = make(Study(conds=[Cond("PhaseU", "FEMCoil")]))
    with pytest.raises(ops.OpError, match="already exists"):
        ops.add_fem_coil(ctx, "S", "PhaseU", "CoilU", [{"parts": ["U+"]}], turns=40)
    assert s.circuit.comps[0].props["Turn"] == 1.0


def test_fem_coil_directions_and_rollback_when_the_direction_does_not_stick():
    ctx, s, _ = make()
    sides = [{"parts": ["U+"], "direction": "up"}, {"parts": ["U-"], "direction": "down"}]
    ops.add_fem_coil(ctx, "S", "PhaseU", "CoilU", sides, turns=40)
    assert [c.props["Direction2D"] for c in s.conds[0].subs] == [0, 1]
    assert [c.name for c in s.conds[0].subs] == ["PhaseU+1", "PhaseU-2"]

    real = Cond.SetValue
    Cond.SetValue = lambda self, n, v: None
    try:
        with pytest.raises(ops.OpError, match="current direction"):
            ops.add_fem_coil(ctx, "S", "PhaseV", "CoilU", sides)
    finally:
        Cond.SetValue = real
    assert [c.name for c in s.conds] == ["PhaseU"]


# --------------------------------------------------------------------------- materials

def test_orientation_string_inward_is_inward():
    ctx, s, _ = make()
    ops.set_material(ctx, "S", ["Core"], "NdFeB", orientation={"pattern": "Radial", "outward": "inward"})
    assert s.materials["Core"].outward is False


@pytest.mark.parametrize("o", [{"pattern": "Radial", "inward": True}, {"outward": "maybe"},
                               {"pattern": "Parallel", "direction": [0, 0, 0]}, {"direction": [1]}, "Radial"])
def test_bad_orientation_is_refused_before_the_material_is_assigned(o):
    ctx, s, _ = make()
    with pytest.raises(ops.OpError):
        ops.set_material(ctx, "S", ["Core"], "NdFeB", orientation=o)
    assert s.materials == {}


def test_set_material_resolves_all_parts_first_and_rereads_the_library():
    ctx, s, _ = make()
    with pytest.raises(ops.OpError):
        ops.set_material(ctx, "S", ["Core", "nope"], "NdFeB")
    assert s.materials == {}

    class Lib:
        def NumMaterials(self):
            return 1

        def GetMaterial(self, i):
            return Obj("Fresh")
    ctx.app.GetMaterialLibrary = Lib       # added in the GUI after the first read
    assert ops.set_material(ctx, "S", ["Core"], "Fresh")["assigned"][0]["material"] == "Fresh"


# --------------------------------------------------------------------------- circuits

COILS = [{"name": "U"}, {"name": "V"}, {"name": "W"}]


@pytest.mark.parametrize("topology,coils,source", [
    ("three_phase_current", COILS, {"type": "constant", "amplitude": 5}),    # was silently a sine
    ("three_phase_current", COILS, {"amplitude": 5}),                        # frequency: JMAG's default was used
    ("three_phase_current", COILS[:2], {"amplitude": 5, "frequency": 50}),
    ("three_phase_current", [COILS[0]] * 3, {"amplitude": 5, "frequency": 50}),
    ("current_source", [{"turns": 5}], {"amplitude": 5, "frequency": 50}),
    ("current_source", COILS[:1], {"type": "square", "amplitude": 5}),
    ("nope", COILS, {"amplitude": 5, "frequency": 50}),
])
def test_circuit_quick_validates_before_creating_components(topology, coils, source):
    ctx, s, _ = make(Study(comps=()))
    with pytest.raises(ops.OpError):
        ops.circuit_quick(ctx, "S", topology, coils, source)
    assert s.circuit.comps == []


@pytest.mark.parametrize("comps,wires", [
    ([{"type": "Coil", "name": "A", "x": 0, "y": 0}, {"type": "Coil", "name": "A", "x": 9, "y": 0}], None),
    ([{"type": "Coil", "name": "A", "x": 1.5, "y": 0}], None),
    ([{"type": "Coil", "name": "A", "x": 1}], None),
    ([{"type": "CurrentSource", "name": "A", "x": 0, "y": 0, "function": {"amplitude": 1}}], None),
    ([{"type": "Coil", "name": "A", "x": 0, "y": 0}], [[0, 0, 1.5, 0]]),
    ([{"type": "Coil", "name": "A", "x": 0, "y": 0}], [[0, 0, 1]]),
])
def test_circuit_add_validates_everything_first(comps, wires):
    ctx, s, _ = make(Study(comps=()))
    with pytest.raises(ops.OpError):
        ops.circuit_add(ctx, "S", comps, wires)
    assert s.circuit.comps == []


# --------------------------------------------------------------------------- steps

def test_set_step_keeps_the_step_type_when_only_steps_change():
    ctx, s, _ = make()
    ops.set_step(ctx, "S", steps=61)
    assert s.step.props["StepType"] == 1 and s.step.props["Step"] == 61
    ops.set_step(ctx, "S", steps=61, time_step=1e-4)
    assert s.step.props["StepType"] == 0
    with pytest.raises(ops.OpError, match="end_time"):
        ops.set_step(ctx, "S", steps=5, time_step=1e-4, end_time=0.02)
    with pytest.raises(ops.OpError, match=">= 1"):
        ops.set_step(ctx, "S", steps=0, time_step=1e-4)


# --------------------------------------------------------------------------- result tables and files

def test_columns_sharing_a_name_are_all_returned():
    ctx, _, _ = make(Study(results={0}, tables=[Table("Loss: W", ["Magnet", "Magnet", "Core"], [[1.0, 2.0, 3.0]])]))
    cols = ops.get_result(ctx, "S", "Loss")["columns"]
    assert cols == {"Magnet": [1.0], "Magnet (2)": [2.0], "Core": [3.0]}
    assert ops.get_result(ctx, "S", "Loss", columns=["Magnet (2)"])["columns"] == {"Magnet (2)": [2.0]}


def test_export_results_keeps_every_table_and_refuses_unknown_names(tmp_path):
    ctx, _, _ = make(Study(results={0}, tables=[Table("Loss: W", ["a"], [[1.0]]), Table("Loss: J", ["a"], [[2.0]])]))
    out = ops.export_results(ctx, "S", str(tmp_path))
    paths = [w["path"] for w in out["written"]]
    assert len(set(paths)) == 2 and all(os.path.isfile(p) for p in paths)
    with pytest.raises(ops.OpError, match="not found"):
        ops.export_results(ctx, "S", str(tmp_path), tables=["Torqe"])


def test_an_old_image_does_not_pass_for_a_new_one(tmp_path):
    ctx, s, _ = make()
    png = tmp_path / "c.png"
    png.write_bytes(b"old")
    s.circuit.ExportImageWithSize = lambda *a: None        # JMAG fails to write
    with pytest.raises(ops.OpError, match="not written"):
        ops.circuit_image(ctx, "S", str(png))


def test_model_image_reports_a_missing_file(tmp_path):
    ctx, _, _ = make()

    class View:
        def __getattr__(self, n):
            return lambda *a: None
    ctx.app.View = View
    ctx.app.ExportImageWithSize = lambda *a: None
    with pytest.raises(ops.OpError, match="not written"):
        ops.model_image(ctx, str(tmp_path / "m.png"))


def test_case_report_of_an_earlier_call_does_not_count(tmp_path):
    ctx, s, _ = make()
    rep = tmp_path / "r.html"
    rep.write_text("old")
    s.WriteCaseReport = lambda p: False
    with pytest.raises(ops.OpError, match="no report"):
        ops.write_case_report(ctx, "S", str(rep))


# --------------------------------------------------------------------------- project and lookup

def test_project_ops_fail_when_jmag_stays_on_the_old_project(tmp_path):
    ctx, _, _ = make()
    p = tmp_path / "a.jproj"
    ops.project_new(ctx, str(p))
    assert ops._same_path(ctx.app.project, str(p))
    ctx.app.ignore_paths = True                 # JMAG logs nothing and does nothing
    other = tmp_path / "b.jproj"
    other.write_text("x")
    with pytest.raises(ops.OpError, match="did not open"):
        ops.project_open(ctx, str(other))
    with pytest.raises(ops.OpError, match="did not write"):
        ops.project_new(ctx, str(other), overwrite=True)
    with pytest.raises(ops.OpError, match="did not save"):
        ops.project_save(ctx, str(other))


def test_quit_with_save_never_discards_unsaved_work():
    ctx, _, _ = make()
    app = ctx.app
    with pytest.raises(ops.OpError, match="never been saved"):
        ops.quit_app(ctx, save=True)
    app.project, app.ignore_paths = "C:/w/a.jproj", True   # Save fails
    with pytest.raises(ops.OpError, match="saving failed"):
        ops.quit_app(ctx, save=True)
    assert not app.quit
    ops.quit_app(ctx, save=False)
    assert app.quit


def test_study_lookup_never_leaves_the_requested_model():
    a, b = Study("A"), Study("B")
    ma, mb = Model("MA", studies=[a]), Model("MB", studies=[b])
    ctx = ops.Context(None)
    ctx.app = App([ma, mb], a)
    assert ctx.study(None, "MB") is b           # was: the current study, of model MA
    assert ctx.study(None, "MA") is a and ctx.study(None) is a
    with pytest.raises(ops.OpError, match="ambiguous"):
        ctx.study(0)
    assert ctx.study(0, "MB") is b


# --------------------------------------------------------------------------- dispatch

@pytest.fixture()
def boom():
    def register(fn):
        ops.OPS["_audit"] = fn
    yield register
    ops.OPS.pop("_audit", None)


@pytest.mark.parametrize("fail", [lambda: range(None), lambda: ops.need(None, "current study"), lambda: 1])
def test_a_crash_during_an_op_is_reported_as_a_crash(boom, monkeypatch, fail):
    # A dead Designer answers None: TypeError ("bad arguments"), "not found" or even ok=true before
    ctx, _, _ = make()
    ctx.pid = 4242
    alive = [True]
    monkeypatch.setattr(ops, "pid_alive", lambda pid: alive[0])

    def op(c):
        alive[0] = False
        return fail()
    boom(op)
    r = ctx.dispatch("_audit", {})
    assert r["ok"] is False and r["error"]["type"] == "JmagCrashed" and ctx.app is None


def test_type_error_inside_an_op_carries_its_trace(boom):
    ctx, _, _ = make()
    boom(lambda c: int(None))
    r = ctx.dispatch("_audit", {})
    assert r["error"]["type"] == "BadArguments" and "Traceback" in r["error"]["trace"]
    assert "trace" not in ctx.dispatch("_audit", {"x": 1})["error"]
    boom(lambda c: {}["parts"])
    assert "lacks the key 'parts'" in ctx.dispatch("_audit", {})["error"]["hint"]


def test_jmag_error_quotes_the_error_not_the_last_line(boom):
    ctx, _, _ = make()

    def op(c):
        c.app.messages = ["Error: no such part", "Saved."]
        c.app.error = True
    boom(op)
    assert "no such part" in ctx.dispatch("_audit", {})["error"]["message"]


def test_unreadable_message_log_is_visible(boom):
    ctx, _, _ = make()

    def op(c):
        c.app.GetAllMessages = lambda: 1 / 0
    boom(op)
    assert "could not be read" in ctx.dispatch("_audit", {})["jmag"]["messages"][0]


def test_exec_python_keeps_output_on_failure_and_survives_sys_exit():
    ctx = ops.Context(None)
    r = ctx.dispatch("exec_python", {"code": "print('got here')\n1/0"})
    assert r["error"]["type"] == "ZeroDivisionError" and "got here" in r["error"]["data"]["stdout"]
    r = ctx.dispatch("exec_python", {"code": "print('a')\nraise TypeError('x')"})
    assert r["error"]["data"]["stdout"] == "a\n"
    assert ctx.dispatch("exec_python", {"code": "result = 3\nimport sys\nsys.exit()"})["result"]["result"] == 3
    r = ctx.dispatch("exec_python", {"code": "print('b')\nimport sys\nsys.exit('no licence')"})
    assert r["ok"] is False and "no licence" in r["error"]["message"] and "b" in r["error"]["data"]["stdout"]
