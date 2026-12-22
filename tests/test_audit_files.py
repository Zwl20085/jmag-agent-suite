"""Regression tests of the 2026-12 audit: dxf_inspect, cad3d, fielddata, plotting, reporting."""
import math

import pytest

from jmag_bridge import cad3d, dxf, dxf_inspect, fielddata, health, plotting, reporting

DXF_HEAD, DXF_TAIL = "0\nSECTION\n2\nENTITIES\n", "0\nENDSEC\n0\nEOF\n"


def _areas(prims):
    regs, diag = dxf_inspect.regions(prims)
    return sorted(r["area_mm2"] for r in regs), regs, diag


# ------------------------------------------------------------------------------------------------ DXF

def test_internally_tangent_circles():
    """r = 10 and r = 5 touching at (10, 0): disc 25 pi and crescent 75 pi. Both arcs leave the node at 90 deg, so
    only their curvature orders them."""
    areas, regs, diag = _areas([("arc", (0, 0), 10.0, 0.0, 360.0, "0"), ("arc", (5, 0), 5.0, 0.0, 360.0, "0")])
    assert areas == pytest.approx([25 * math.pi, 75 * math.pi], rel=2e-4) and diag["crossings"] == []


def test_arc_leaving_a_line_tangentially():
    """Quarter circle r = 5 tangent to the base line at the origin inside a 5 x 5 square: 25 pi/4 and 25 - 25 pi/4."""
    sq = [((0, 0), (5, 0)), ((5, 0), (5, 5)), ((5, 5), (0, 5)), ((0, 5), (0, 0))]
    prims = [("line", a, b, "0") for a, b in sq] + [("arc", (0, 5), 5.0, -90.0, 0.0, "0")]
    areas, _, _ = _areas(prims)
    assert areas == pytest.approx([25 - 25 * math.pi / 4, 25 * math.pi / 4], rel=1e-3)


def test_arc_across_zero_degrees_and_mirrored_arc():
    ring = lambda a0, a1: dxf.Dxf().annular_sector(10, 20, a0, a1).to_string()  # noqa: E731
    want = math.pi * 300 * 40 / 360
    for text in (ring(340, 20), ring(-20, 20)):
        assert _areas(dxf_inspect.parse(text)[0])[0] == pytest.approx([want], rel=2e-4)


def test_crossing_edges_are_reported(tmp_path):
    d = dxf.Dxf()
    d.polyline([(0, 0), (10, 0), (10, 10), (0, 10)])
    d.polyline([(5, 5), (15, 5), (15, 15), (5, 15)])       # overlaps the first square: crossings (10, 5), (5, 10)
    r = dxf.inspect(d.save(str(tmp_path / "x.dxf")))
    assert sorted(map(tuple, r["diagnostics"]["crossings"])) == [(5.0, 10.0), (10.0, 5.0)]
    assert any("cross" in w for w in r["warnings"])


def test_paper_space_entities_are_not_geometry():
    line = "0\nLINE\n8\n0\n67\n1\n10\n0\n20\n0\n11\n9\n21\n9\n"
    prims, skipped = dxf_inspect.parse(DXF_HEAD + line + DXF_TAIL)
    assert prims == [] and skipped == {"LINE (paper space)": 1}


def test_spline_fit_polyline_ignores_its_control_frame():
    def v(x, y, flag):
        return f"0\nVERTEX\n8\n0\n10\n{x}\n20\n{y}\n70\n{flag}\n"
    text = (DXF_HEAD + "0\nPOLYLINE\n8\n0\n66\n1\n70\n5\n" + v(-50, -50, 16) + v(0, 0, 8) + v(4, 0, 8) + v(4, 3, 8)
            + v(0, 3, 8) + v(90, 90, 16) + "0\nSEQEND\n8\n0\n" + DXF_TAIL)
    assert _areas(dxf_inspect.parse(text)[0])[0] == pytest.approx([12.0])


def test_flat_bar_r_min_is_the_edge_distance_and_point_is_clear():
    """Bar magnet x in [20, 24], y in [-8, 8]: nearest point (20, 0), not the corner at hypot(20, 8) = 21.54."""
    corners = [(20, -8), (24, -8), (24, 8), (20, 8)]
    _, regs, _ = _areas([("line", a, b, "0") for a, b in zip(corners, corners[1:] + corners[:1])])
    assert regs[0]["r_min"] == pytest.approx(20.0) and regs[0]["r_max"] == pytest.approx(math.hypot(24, 8))


def test_inside_point_keeps_clear_of_a_thin_sector_edge():
    """Ring sector r 9..11, half angle a: centroid at 2/3 (11^3-9^3)/(11^2-9^2) sin(a)/a = 10.0333 sinc(a). Choose a
    so that it lies 2e-3 above the inner arc: inside, but no point to select a part with."""
    lo, hi = 0.1, 1.5
    for _ in range(80):
        a = (lo + hi) / 2
        lo, hi = (a, hi) if 602 / 60 * math.sin(a) / a > 9.002 else (lo, a)
    deg = math.degrees(lo)
    _, regs, _ = _areas(dxf_inspect.parse(dxf.Dxf().annular_sector(9, 11, -deg, deg).to_string())[0])
    assert 9.3 < math.hypot(*regs[0]["point"]) < 10.7


def test_insunits_metres_named(tmp_path):
    body = dxf.Dxf().circle((0, 0), 1).to_string()
    f = tmp_path / "m.dxf"
    f.write_text("0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n6\n0\nENDSEC\n" + body)
    assert any("says m," in w and "1000" in w for w in dxf.inspect(str(f))["warnings"])


# ------------------------------------------------------------------------------------------------ STEP

def test_step_string_escapes():
    dec = cad3d._decode_string
    assert dec("'\\X2\\5B9A5B50\\X0\\'") == "\u5b9a\u5b50"
    assert dec("'\\X2\\D83DDE00\\X0\\'") == "\U0001F600"      # surrogate pair
    assert dec("'\\X4\\0001F600\\X0\\'") == "\U0001F600"
    assert dec("'\\S\\D6'") == "\xc46"                          # 'D' + 128 = A umlaut
    assert dec("'a\\\\X\\\\b'") == "a\\X\\b"                    # doubled backslashes are literal


STEP = ("DATA;\n/* it's; a comment */\n#7=PRODUCT('{0}','{0}','',(#8));\n#6=PRODUCT_DEFINITION_FORMATION('','',#7);\n"
        "#5={1}('design','',#6,#9{2});\nENDSEC;\n")


def test_step_comments_and_documented_definitions():
    for kind, extra in (("PRODUCT_DEFINITION", ""), ("PRODUCT_DEFINITION_WITH_ASSOCIATED_DOCUMENTS", ",(#1)")):
        s = cad3d.parse_step_text(STEP.format("Core", kind, extra))
        assert [p.name for p in s.products] == ["Core"]


def test_step_raw_code_page_names(tmp_path, monkeypatch):
    monkeypatch.setattr(cad3d.locale, "getpreferredencoding", lambda *_: "gbk")
    f = tmp_path / "g.step"
    f.write_bytes(STEP.format("\u5b9a\u5b50", "PRODUCT_DEFINITION", "").encode("gbk"))
    s = cad3d.read_step_names(f)
    assert s.products[0].name == "\u5b9a\u5b50" and any("not UTF-8" in w for w in s.warnings)


# ------------------------------------------------------------------------------------------------ field data

def test_repeated_part_titles_stay_separate():
    ids, names, _ = fielddata.part_names({1: "Magnet@N40", 2: "Magnet@N40", 3: ""})
    assert ids == [1, 2, 3] and names == ["Magnet", "Magnet_2", "Air_3"]


def _square_n_equals_e():
    """4 nodes + centre = 5 nodes; 4 triangles + a detached fifth element so that N = E is reached with 8 nodes."""
    nodes = [[0, 0], [2, 0], [2, 2], [0, 2], [1, 1]]
    tris = [[0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4], [0, 1, 4]]
    return {"dimension": 2, "nodes": nodes, "elements": tris, "element_part": [0, 0, 0, 0, 0], "parts": ["P"],
            "values": {"B": [1.0, 2.0, 3.0, 4.0, 1.0]}, "quantities": {"B": {"unit": "T", "location": "element"}}}


def test_declared_location_wins_when_nodes_equal_elements():
    d = _square_n_equals_e()
    assert fielddata.element_values(d, "B").tolist() == [1.0, 2.0, 3.0, 4.0, 1.0]
    assert plotting.validate_field_data(d)["values"]["B"] == "element"


# ------------------------------------------------------------------------------------------------ plotting

def test_no_figure_is_left_open_when_a_plot_raises(tmp_path):
    plt = pytest.importorskip("matplotlib.pyplot")
    before = plt.get_fignums()
    with pytest.raises(ValueError):
        plotting.fft({"a": [1.0, 2.0]}, str(tmp_path / "x.png"))
    assert plt.get_fignums() == before


def test_sweep_with_failed_points(tmp_path):
    pytest.importorskip("matplotlib")
    r = plotting.sweep([0, 1, 2, 3], {"T": [math.nan, 1.0, None, 3.0]}, str(tmp_path / "s.png"))["annotations"]["T"]
    assert (r["max"], r["x_at_max"], r["min"], r["x_at_min"]) == (3.0, 3, 1.0, 1) and r["missing_points"] == 2


def test_torque_speed_generating_envelope_and_series_order(tmp_path):
    pytest.importorskip("matplotlib")
    n, tq = [0, 1000, 2000, 4000], [-10.0, -10.0, -10.0, -5.0]
    r = plotting.torque_speed(n, tq, str(tmp_path / "g.png"))["annotations"]
    assert r["max_torque_Nm"] == -10.0 and r["base_speed_rpm"] == 2000
    d = {"x": n, "series": {"power": [0.0, 1.0, 2.0, 3.0], "torque": [9.0, 8.0, 7.0, 6.0]}}
    assert plotting.plot("torque_speed", d, str(tmp_path / "p.png"))["annotations"]["max_torque_Nm"] == 9.0


def test_load_csv_european_jmag_and_broken_files(tmp_path):
    f = tmp_path / "a.csv"
    f.write_text("t;T\n0,5;1,25\n1,0;\n", encoding="utf-8")
    r = plotting.load_csv(str(f))
    assert r["x"] == [0.5, 1.0] and r["columns"]["T"][0] == 1.25 and math.isnan(r["columns"]["T"][1])
    f.write_text("Load study\nTorque: Nm <Value>\nTime s,Torque\n0,1\n0.1,2\n", encoding="utf-8")
    assert plotting.load_csv(str(f)) == {"x_name": "Time s", "x": [0.0, 0.1], "columns": {"Torque": [1.0, 2.0]}}
    f.write_bytes("t,angle [\xb0]\n0,1\n".encode("cp1252"))
    assert list(plotting.load_csv(str(f))["columns"]) == ["angle [\xb0]"]
    for text, msg in (("t,a,a\n0,1,2\n", "repeated"), ("t,a\n0,1\n1\n", "line 3"), ("t,a\n0,1\n1,x\n", "line 3"),
                      ("t,a\n0,x\n1,2\n", "line 2"), ("0,1\n1,2\n", "header")):
        f.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=msg):
            plotting.load_csv(str(f))


# ------------------------------------------------------------------------------------------------ report

def test_report_overview_shows_failed_and_unjudged_invariants(tmp_path):
    ok = health.summarize([])
    s = [{"name": "S", "health": ok, "invariants": [{"check": "kvl", "ok": False}, {"check": "energy", "ok": True}]},
         {"name": "S", "health": ok, "invariants": [{"check": "power_balance", "passed": False, "unverified": True,
                                                     "reason": "no current"}, {"check": "x"}]}]
    out = reporting.build_report(str(tmp_path), "t", s)
    md = open(out["path"], encoding="utf-8").read()
    assert "| S | PASS | 1 FAILED, 1 passed |" in md and "| S (2) | PASS | 2 NOT JUDGED |" in md
    assert "S: invariant power_balance not judged (no current)" in out["open_doubts"]
    assert not any("power_balance failed" in d for d in out["open_doubts"])


def test_report_same_study_name_keeps_both_verdicts(tmp_path):
    fail = health.summarize([{"level": "error", "code": "X", "message": "m"}])
    out = reporting.build_report(str(tmp_path), "t", [{"name": "Load", "health": fail},
                                                      {"name": "Load", "health": health.summarize([])}])
    assert out["verdicts"] == {"Load": "FAIL", "Load (2)": "PASS"}


def test_report_images_with_one_name_do_not_overwrite(tmp_path):
    paths = []
    for k in (1, 2):
        (tmp_path / f"r{k}").mkdir()
        p = tmp_path / f"r{k}" / "B.png"
        p.write_bytes(bytes([k]))
        paths.append(str(p))
    out = reporting.build_report(str(tmp_path / "rep"), "t", [{"name": "S", "images": paths}])
    assert sorted(open(p, "rb").read() for p in out["images"]) == [b"\x01", b"\x02"]
    assert len(reporting.build_report(str(tmp_path / "rep"), "t", [{"name": "S", "images": paths[:1]}])["images"]) == 1
