"""Defects found in the review of PR #7, pure modules: DXF regions, last period, CSV, power balance, names."""
import math

import pytest

from jmag_bridge import dxf_inspect, fielddata, health, materials, plotting

PI = math.pi


# ------------------------------------------------------------------------------------------------ DXF

def _dxf_text(prims, dec):
    f = lambda v: f"{v:.{dec}f}"  # noqa: E731
    out = ["0", "SECTION", "2", "ENTITIES"]
    for p in prims:
        if p[0] == "line":
            out += ["0", "LINE", "8", "0", "10", f(p[1][0]), "20", f(p[1][1]), "11", f(p[2][0]), "21", f(p[2][1])]
        else:
            out += ["0", "ARC", "8", "0", "10", f(p[1][0]), "20", f(p[1][1]), "40", f(p[2]), "50", f(p[3]), "51", f(p[4])]
    return "\n".join(out + ["0", "ENDSEC", "0", "EOF", ""])


def _filleted_square(r, deg, side=20.0):
    """Square whose corner fillet is drawn together with the sharp corner: a wedge and the rest."""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    pt = lambda x, y: (c * x - s * y + 37.123456789, s * x + c * y + 3.987654321)  # noqa: E731
    k = [pt(0, 0), pt(side, 0), pt(side, side), pt(0, side)]
    return [("arc", pt(r, r), r, (180 + deg) % 360, (270 + deg) % 360)] + [
        ("line", a, b) for a, b in zip(k, k[1:] + k[:1])]


@pytest.mark.parametrize("dec", [5, 6])
@pytest.mark.parametrize("r", [0.5, 2.0])
def test_tangent_fillet_with_its_sharp_corner_at_any_rotation(tmp_path, dec, r):
    """Rounded coordinates turn the fillet's tangent by 1e-6 to 1e-4 rad: the wedge vanished or merged."""
    wedge, path = r * r * (1 - PI / 4), tmp_path / "f.dxf"
    for deg in range(1, 90, 4):
        path.write_text(_dxf_text(_filleted_square(r, deg), dec))
        res = dxf_inspect.inspect(str(path))
        areas = sorted(x["area_mm2"] for x in res["regions"])
        assert areas == pytest.approx([wedge, 400 - wedge], abs=0.01), (deg, areas)
        assert res["diagnostics"]["crossings"] == []


def test_touching_round_wires_do_not_cross():
    wires = [("arc", (round(20 + i + .5 * (j % 2), 6), round(j * math.sqrt(3) / 2, 6)), .5, 0., 360., "W")
             for i in range(4) for j in range(4)]
    regs, diag = dxf_inspect.regions(wires)
    assert len([r for r in regs if r["area_mm2"] == pytest.approx(PI / 4, rel=1e-3)]) == 16
    assert diag["crossings"] == []


@pytest.mark.parametrize("a,b", [
    (("arc", (20., 0.), .5, 0., 360., "W"), ("arc", (20.999, 0.), .5, 0., 360., "W")),      # 1 um deep
    (("arc", (20., 0.), 5., 0., 360., "W"), ("arc", (24.001, 0.), 1., 0., 360., "W")),      # inside, 1 um out
    (("line", (0., 0.), (40., 0.), "0"), ("arc", (20., 4.999), 5., 0., 360., "W"))])
def test_shallow_but_genuine_crossings_are_still_reported(a, b):
    assert len(dxf_inspect.regions([a, b])[1]["crossings"]) == 2


# ------------------------------------------------------------------------------------------------ last period

def _machine(period_true, n, periods=1):
    w = 2 * PI / period_true
    t = [k * period_true / n for k in range(n * periods + 1)]
    ph = dict(zip("UVW", (0, -2 * PI / 3, 2 * PI / 3)))
    cur = {c: [10 * math.cos(w * u + p) for u in t] for c, p in ph.items()}
    psi = {c: [.05 * math.sin(w * u + p) for u in t] for c, p in ph.items()}
    return t, cur, psi, [1.5 * 10 * .05 * w / (1500 * 2 * PI / 60)] * len(t)


@pytest.mark.parametrize("n", [60, 120, 180])
@pytest.mark.parametrize("true,stated", [(60 * 2.777e-4, 1 / 60), (.0075, 1 / 133.3), (.03, 1 / 33.3)])
def test_one_period_run_with_a_rounded_step_or_frequency_is_judged(n, true, stated):
    """The span is 0.03 to 0.1 % short of the stated period: that is rounding, not a missing step."""
    t, cur, psi, torque = _machine(true, n)
    h = health.harmonics(health.last_period(t, cur["U"], stated)[1])
    assert h["fundamental"] == pytest.approx(10, rel=2e-3) and h["thd_pct"] < 0.3
    pb = health.power_balance(t, cur, psi, torque, 1500, stated)
    assert pb["ok"] is True and "unverified" not in pb
    x, y = health.last_period(t[1:], cur["U"][1:], stated)      # the same without the repeated end point
    assert (x, y) == (t[1:], cur["U"][1:])


def test_a_missing_step_is_still_less_than_one_period():
    t, cur, psi, torque = _machine(.02, 60)
    assert health.last_period(t[2:], cur["U"][2:], .02) == ([], [])
    assert health.power_balance(t[1:], cur, psi, torque, 1500, .02)["unverified"] is True
    short = [{c: v[1:] for c, v in d.items()} for d in (cur, psi)]
    assert health.power_balance(t[1:], *short, torque[1:], 1500, .02)["unverified"] is True


@pytest.mark.parametrize("n", [7, 12, 60, 61])
def test_uniform_whole_periods_are_returned_sample_for_sample(n):
    t, cur, _, _ = _machine(1 / 60, n, periods=2)
    assert health.last_period(t, cur["U"], 1 / 60) == (t[-n:], cur["U"][-n:])


def test_power_balance_with_current_but_no_flux_and_no_torque_is_not_judged():
    t, cur, _, _ = _machine(.02, 60)
    zero = [0.0] * len(t)
    r = health.power_balance(t, cur, {c: zero for c in cur}, zero, 1500, .02)
    assert r["ok"] is False and r["unverified"] is True and "flux linkage and torque are zero" in r["reason"]


# ------------------------------------------------------------------------------------------------ CSV

def _load(tmp_path, text):
    f = tmp_path / "a.csv"
    f.write_text(text, encoding="utf-8", newline="")
    return plotting.load_csv(str(f))


@pytest.mark.parametrize("text,x_name", [
    (",0,1\n0,1.5,2\n1,2.5,3\n", ""), ("0,10,20\n0,1.5,2\n1,2.5,3\n", "0"), ("5,10,20\n0,1.5,2\n1,2.5,3\n", "5")])
def test_csv_with_numbers_as_column_names(tmp_path, text, x_name):
    r = _load(tmp_path, text)
    assert r["x_name"] == x_name and r["x"] == [0.0, 1.0] and list(r["columns"].values()) == [[1.5, 2.5], [2.0, 3.0]]


@pytest.mark.parametrize("text", ["0,1\n1,2\n2,3\n", "2,1\n1,2\n0,3\n", "0,1\n1,2\n"])
def test_csv_data_without_a_header_does_not_lose_its_first_row(tmp_path, text):
    with pytest.raises(ValueError, match="header"):
        _load(tmp_path, text)


@pytest.mark.parametrize("sep", ["\t", ";"])
def test_csv_thousands_separator_is_not_a_decimal_comma(tmp_path, sep):
    with pytest.raises(ValueError, match="thousands"):
        _load(tmp_path, f"speed{sep}T\n500{sep}10.5\n1,500{sep}9.5\n")
    r = _load(tmp_path, f"t{sep}T\n0,5{sep}1,25\n1{sep}2,5\n")
    assert r["x"] == [0.5, 1.0] and r["columns"] == {"T": [1.25, 2.5]}


@pytest.mark.parametrize("num", ["{}", "{}.0"])
def test_csv_comma_file_padded_with_tabs(tmp_path, num):
    rows = "".join(",\t".join(num.format(v) for v in r) + "\n" for r in ((0, 1, 2), (1, 3, 4)))
    r = _load(tmp_path, "time,\tU,\tV\n" + rows)
    assert r == {"x_name": "time", "x": [0.0, 1.0], "columns": {"U": [1.0, 3.0], "V": [2.0, 4.0]}}
    r = _load(tmp_path, "Torque, Nm\tSpeed\n0,5\t1\n1,5\t2\n")    # one comma per line, but tabs inside those cells
    assert r["x"] == [0.5, 1.5] and r["columns"] == {"Speed": [1.0, 2.0]}


# ------------------------------------------------------------------------------------------------ materials, names

def test_recoil_slope_of_a_table_rounded_to_a_hundredth_tesla_is_no_warning():
    """Br 0.404 T, mu_r 1.01 tabulated to 0.01 T: slope 0.955 at H = 0. A table in kA/m or Oe still warns."""
    h = [-300e3, -200e3, -100e3, 0]
    b = [round(.404 + 1.01 * 4e-7 * PI * x, 2) for x in h]
    assert not [w for w in materials.check_magnet(bh=[[x, y] for x, y in zip(h, b)])["warnings"] if "recoil" in w]
    for scale in (1e-3, 1 / 79.577):
        w = materials.check_magnet(bh=[[x * scale, y] for x, y in zip(h, b)])["warnings"]
        assert any("recoil" in x for x in w)


@pytest.mark.parametrize("titles,want", [
    ({1: "M_3@x", 2: "M@x", 3: "M@x"}, ["M_3", "M", "M_3_3"]),
    ({1: "M@x", 2: "M@x", 3: "M_2@x"}, ["M", "M_2_2", "M_2"])])
def test_part_names_are_unique_and_a_real_name_is_kept(titles, want):
    assert fielddata.part_names(titles)[1] == want
