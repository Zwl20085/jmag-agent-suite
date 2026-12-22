"""Regression tests of the 2026-12 numerics audit: health, estimate, winding, units, experiments, materials, compare.
Reference values are derived in the comments."""
import asyncio
import math

import pytest

from jmag_bridge import compare, estimate, experiments as ex, health, materials, units, winding

SH = (0.0, -2 * math.pi / 3, 2 * math.pi / 3)


def _machine(n_per, n, psi_m, i_d, i_q, ld, lq, rpm=1500.0, p=2, f_scale=1.0):
    """dq machine: psi_d = psi_m + Ld id, psi_q = Lq iq, T = 3/2 p (psi_d iq - psi_q id); d axis at omega t."""
    fe = rpm / 60 * p
    dt = f_scale / (fe * n_per)
    t = [k * dt for k in range(n)]
    w = 2 * math.pi * fe
    pd, pq = psi_m + ld * i_d, lq * i_q
    park = lambda d, q, a: d * math.cos(a) - q * math.sin(a)  # noqa: E731
    cur = {c: [park(i_d, i_q, w * x + s) for x in t] for c, s in zip("UVW", SH)}
    psi = {c: [park(pd, pq, w * x + s) for x in t] for c, s in zip("UVW", SH)}
    return t, cur, psi, [1.5 * p * (pd * i_q - pq * i_d)] * n, rpm, 1 / fe


# ------------------------------------------------------------------------------------------------ health

def test_power_balance_field_weakening_point_passes():
    """Lossless machine, so the balance is exact. Q = 3/2 w (psi_d id + psi_q iq). A backward rule i[k] dpsi[k] adds
    w dt / 2 * Q = 5.2 % of Q at 60 steps. Here psi_d = 0.06 - 0.002*20 = 0.02, psi_q = 0.002*5 = 0.01 and
    Q / P = (psi_d id + psi_q iq) / (psi_d iq - psi_q id) = (-0.4 + 0.05) / (0.1 + 0.2) = -1.17 -> 6 % error, above
    the 5 % limit."""
    t, cur, psi, tq, rpm, T = _machine(60, 121, 0.06, -20.0, 5.0, 2e-3, 2e-3)
    r = health.power_balance(t, cur, psi, tq, rpm, T)
    assert r["ok"] and r["rel_diff"] < 0.003, r          # left: sin(w dt)/(w dt) = 0.9982


def test_power_balance_still_fails_on_wrong_torque():
    t, cur, psi, tq, rpm, T = _machine(60, 121, 0.06, 0.0, 10.0, 2e-3, 2e-3)
    assert health.power_balance(t, cur, psi, tq, rpm, T)["ok"]
    r = health.power_balance(t, cur, psi, [0.9 * x for x in tq], rpm, T)
    assert r["ok"] is False and "unverified" not in r


def test_power_balance_period_not_a_whole_number_of_steps():
    t, cur, psi, tq, rpm, T = _machine(60, 140, 0.06, -20.0, 10.0, 2e-3, 2e-3, f_scale=1.0087)
    r = health.power_balance(t, cur, psi, tq, rpm, T)
    assert r["ok"] and r["rel_diff"] < 0.003


@pytest.mark.parametrize("case", ["short", "no_current", "no_coil", "d_axis", "rows"])
def test_power_balance_that_cannot_be_judged_says_so(case):
    n = 40 if case == "short" else 121
    iq = 0.0 if case in ("no_current", "d_axis") else 10.0
    t, cur, psi, tq, rpm, T = _machine(60, n, 0.06, 10.0 if case == "d_axis" else 0.0, iq, 2e-3, 2e-3)
    if case == "no_current":
        tq = [1e-3] * n                                   # cogging noise: rel_diff would read 100 %
    if case == "no_coil":
        cur, psi = {}, {}
    if case == "rows":
        tq = tq[:-1]
    r = health.power_balance(t, cur, psi, tq, rpm, T)
    assert r["ok"] is False and r["unverified"] is True and r["reason"]


def test_kvl_nan_never_passes():
    t = [0.0, 1.0, 2.0, 3.0]
    assert health.kvl_residual(t, [1.0] * 4, [1.0, 1.0, math.nan, 1.0], [0.0] * 4, 1.0)["ok"] is False


def test_energy_identity_of_an_unexcited_model_is_not_a_pass():
    r = health.inductance_consistency([0.0, 0.0], [0.0, 0.0], 0.0)
    assert r["ok"] is False and r["unverified"] is True


def test_nyquist_amplitude_not_doubled():
    y = [1.0 + 0.5 * (-1) ** k for k in range(8)]         # order N/2 = 4 has amplitude 0.5
    assert health.harmonics(y)["amplitudes"][4] == pytest.approx(0.5)


def test_last_period_with_retimed_steps_has_no_false_thd():
    """59.5 steps per period: a window of 60 samples leaks a pure sine into the harmonics."""
    f, dt = 50.0, 1 / (50.0 * 59.5)
    t = [k * dt for k in range(140)]
    y = [math.sin(2 * math.pi * f * x) for x in t]
    x1, y1 = health.last_period(t, y, 1 / f)
    assert x1[-1] - x1[0] + (x1[1] - x1[0]) == pytest.approx(1 / f)
    h = health.harmonics(y1)
    assert h["fundamental"] == pytest.approx(1.0, abs=1e-4) and h["thd_pct"] < 0.01
    assert health.periodicity(t, y, 1 / f)["steady"]
    emf = ex.back_emf_metrics(t, {"U": y}, f)["phases"]["U"]
    assert emf["thd_pct"] < 0.1                             # was ~4 %: E_k = k w psi_k amplifies the leakage


def test_last_period_with_coarse_start_steps():
    """Step control with a coarse start: x[1] - x[0] is not the step of the last period."""
    f = 50.0
    t = [0.0, 0.01, 0.02] + [0.02 + k * 0.02 / 60 for k in range(1, 121)]
    y = [math.sin(2 * math.pi * f * x) for x in t]
    _, y1 = health.last_period(t, y, 1 / f)
    assert len(y1) == 60 and health.harmonics(y1)["fundamental"] == pytest.approx(1.0, abs=1e-9)


def test_less_than_one_period_gives_no_period_value():
    t = [k * 1e-3 for k in range(15)]                       # 14 ms of a 20 ms period
    y = [math.sin(100 * math.pi * x) for x in t]
    assert health.last_period(t, y, 0.02) == ([], [])
    assert "error" in ex.load_point_metrics(t, y, 50.0)
    assert "0.7" in ex.back_emf_metrics(t, {"U": y}, 50.0)["error"]
    assert "error" in ex.cogging_metrics([x for x in t], y, 60.0, 30.0)     # 30 deg at 360 deg/s = 83 ms
    one = [math.sin(2 * math.pi * k / 20) for k in range(20)]               # one period without its end point is whole
    assert health.last_period([k * 1e-3 for k in range(20)], one, 0.02)[1] == one


def test_one_exact_period_is_not_short_span():
    """rpm 7000, 8 poles, 60 steps: dt (n-1) f comes out one ulp below 1 for some combinations."""
    bad = 0
    for rpm in range(100, 9000, 100):
        fe = rpm / 60 * 4
        dt = 1 / (fe * 60)
        f = {"type": "Transient2D", "step": {"StepType": 0, "Step": 61, "TimeStep": dt}}
        bad += any(x["code"] == "SHORT_SPAN" for x in health.preflight(f, fe))
        f = {"type": "Transient2D", "step": {"StepType": 0, "Step": 41, "TimeStep": 1 / (fe * 20)}}
        bad += any(x["code"] == "COARSE_TIME_STEP" for x in health.preflight(f, fe))
    assert bad == 0


def test_derived_frequency_names_a_disagreeing_source():
    """4-pole induction motor at 1440 rpm on 50 Hz: rotor speed frequency 48 Hz, stator quantities 50 Hz."""
    f = {"conditions": [{"type": "RotationMotion", "properties": [{"name": "AngularVelocity", "value": 1440}]}],
         "equations": {"poles": 4}, "circuit": {"has_circuit": True, "components": [
             {"name": "S", "type": "3PhaseVoltageSource", "properties": [{"name": "Frequency", "value": 50.0}]}]}}
    d = health.derive_electrical_frequency(f)
    assert d["hz"] == pytest.approx(48.0) and "50 Hz" in d["source"] and "induction" in d["source"]


def test_steady_state_not_checked_is_visible():
    t = [k * 0.02 / 60 for k in range(61)]
    tb = {"Torque: Nm": {"x_name": "time", "x": t, "columns": {"T": [1 + 0.1 * math.sin(6 * k) for k in range(61)]}}}
    codes = {x["code"]: x["level"] for x in health.postflight({"has_result": True}, None, tb, 50.0)}
    assert codes["STEADY_NOT_CHECKED"] == "info" and "NOT_STEADY" not in codes


# ------------------------------------------------------------------------------------------------ estimate, winding, units

def test_estimate_rejects_fractional_counts_and_rounds_steps_once():
    with pytest.raises(ValueError, match="whole number"):
        estimate.run("tooth_yoke_flux_density", {"Bg": 0.9, "bore_mm": 60, "slots": 12.7, "poles": 4,
                                                  "tooth_width_mm": 8, "yoke_height_mm": 6})
    d = estimate.run("step_plan", {"rpm": 3000, "poles": 4, "steps_per_period": 60, "periods": 1.1})["details"]
    assert d["total_steps"] == 67                          # 60 * 1.1 = 66.00000000000001 -> 66 steps + the start


@pytest.mark.parametrize("slots,poles", [(12, 8), (9, 6), (6, 4), (24, 16)])
def test_half_slot_per_pole_machines_get_tooth_coils(slots, poles):
    """q = 1/2: slots / poles = 1.5. Pitch 1 and 2 both give kw1 = sin(60 deg) = 0.866; the tooth coil is pitch 1."""
    p = winding.plan(slots, poles)
    assert p["coil_pitch"] == 1 and p["winding_type"].startswith("concentrated")
    assert p["kw1"] == pytest.approx(math.sqrt(3) / 2, abs=1e-5)


def _kw_closed_form(q_num, m, alpha_belt, y_over_tau):
    """kd1 for an integral-slot winding q slots per belt, kp1 = sin(y/tau * 90 deg)."""
    g = math.pi / m / q_num
    return math.sin(q_num * g / 2) / (q_num * math.sin(g / 2)) * math.sin(y_over_tau * math.pi / 2)


@pytest.mark.parametrize("slots,poles,m,y", [(36, 4, 3, 7), (48, 8, 3, 5), (72, 6, 3, 10), (40, 4, 5, 8), (54, 6, 3, 9)])
def test_kw1_matches_closed_form(slots, poles, m, y):
    q = slots // (m * poles)
    want = _kw_closed_form(q, m, None, y * poles / slots)
    assert winding.plan(slots, poles, m, 2, y)["kw1"] == pytest.approx(want, abs=1e-5)


def test_single_layer_tooth_coils_have_pitch_one():
    """12s/10p single layer: some '-' sides lie in slot a-1; that is a pitch of 1, not 11."""
    p = winding.plan(12, 10, layers=1)
    assert {c["pitch"] for c in p["coil_list"]} == {1} and p["warnings"] == []
    assert any("pitch" in w for w in winding.plan(12, 4, layers=1, coil_pitch=2)["warnings"])   # layout has pitch 3


def test_sector_note_does_not_ask_for_double_scaling():
    note = winding.symmetry(12, 10)["note"]
    assert "FullModelConversion" in note and "scale torque/flux results by" not in note


def test_awg_rounding_direction_and_negative_poles():
    exact = units.convert(1.0, "mm2", "AWG")                # 1 mm2 lies between AWG 17 (1.04) and AWG 18 (0.82)
    assert units.awg_to_mm2(math.floor(exact["value"])) >= 1.0 > units.awg_to_mm2(math.ceil(exact["value"]))
    assert "round down" in exact["formula"]
    with pytest.raises(ValueError, match="poles"):
        units.convert(1000, "rpm", "Hz", poles=-4)


# ------------------------------------------------------------------------------------------------ experiments

def test_cogging_with_mean_torque_is_flagged():
    n, dt = 90, 30 / 360 / 90
    t = [k * dt for k in range(n + 1)]
    pure = [0.2 * math.sin(2 * math.pi * k / n) for k in range(n + 1)]
    assert "warning" not in ex.cogging_metrics(t, pure, 60.0, 30.0)
    assert "not pure cogging" in ex.cogging_metrics(t, [v + 0.1 for v in pure], 60.0, 30.0)["warning"]


def _analyze(tables, kind="load_point"):
    async def call(op, timeout, **a):
        if op == "list_results":
            return {"ok": True, "result": {"tables": [{"name": n, "title": n} for n in tables]}}
        return {"ok": True, "result": tables[a["table"]]}
    return asyncio.run(ex.analyze(call, kind, "S", {"poles": 4, "rpm": 1500}))


def test_analyze_names_the_check_it_could_not_run():
    t = [k / 3000 for k in range(121)]
    out = _analyze({"Torque": {"x": t, "columns": {"Rotor": [1.0] * 121}}})
    assert "power_balance" not in out and "power balance" in out["checks_missing"][0]
    assert out["torque_column"] == "Rotor"
    psi = {"x": t, "columns": {"CoilU": [math.cos(2 * math.pi * 50 * x) for x in t]}}
    assert "omega psi" in _analyze({"Coil Flux-Linkage": psi}, "back_emf")["checks_missing"][0]


def _static_machine(theta, psi_m, ld, lq, drop=()):
    cur = {c: 0.0 for c in "UVW"}

    async def call(op, timeout, **a):
        if op == "list_conditions":
            return {"ok": True, "result": {"conditions": [{"name": c, "type": "Current"} for c in "UVW"]}}
        if op == "set_properties":
            cur[a["target"]["name"]] = a["values"]["Current"]
        if op == "get_result":
            d, q = ex.park([cur[c] for c in "UVW"], theta)
            psi = ex.dq_to_abc(psi_m + ld * d, lq * q, theta)
            return {"ok": True, "result": {"columns": {c: [v] for c, v in zip("UVW", psi) if c not in drop}}}
        return {"ok": True, "result": {}}
    return call


def _ldlq(call, phases, theta=40.0):
    return asyncio.run(ex.run_experiment("inductance_static", "St", {"current_peak": 10, "phases": phases,
                                                                     "d_axis_elec_deg": theta}, call, None))


def test_ld_lq_does_not_depend_on_phase_key_order():
    r = _ldlq(_static_machine(40.0, 0.08, 2e-3, 5e-3), {"W": ["W"], "U": ["U"], "V": ["V"]})
    assert r["Ld_H"] == pytest.approx(2e-3) and r["Lq_H"] == pytest.approx(5e-3) and "warning" not in r


def test_ld_lq_missing_flux_column_is_an_error_not_zero():
    with pytest.raises(RuntimeError, match="no column"):
        _ldlq(_static_machine(40.0, 0.08, 2e-3, 5e-3, drop=("V",)), {"U": ["U"], "V": ["V"], "W": ["W"]})


def test_reluctance_machine_does_not_get_the_magnet_axis_warning():
    r = _ldlq(_static_machine(40.0, -1e-18, 6e-3, 2e-3), {"U": ["U"], "V": ["V"], "W": ["W"]})
    assert "warning" not in r and "note_no_magnet_flux" in r and r["Ld_H"] == pytest.approx(6e-3)


# ------------------------------------------------------------------------------------------------ materials, compare

def test_material_tables_in_wrong_units_warn():
    kam = materials.check_magnet(bh=[[-900, 0], [-800, 0.133], [0, 1.2]])       # kA/m given as A/m: mu_r ~ 1061
    assert any("kA/m" in w for w in kam["warnings"])
    good = materials.check_magnet(bh=[[-900000, 0], [-800000, 0.133], [0, 1.2]])  # 1.067/8e5/mu0 = 1.06
    assert not good["warnings"]
    assert any("CoFe" in w for w in materials.check_bh_table([[0, 0], [100, 10], [30000, 18]])["warnings"])   # kG


def test_compare_ignores_rounding_noise_and_lists_lost_columns():
    ac = [math.sin(2 * math.pi * k / 60) for k in range(60)]
    # The means of two equal AC waveforms differ by rounding only; which values come out depends on the platform.
    a, b = {**health.waveform_stats(ac), "mean": 5.2e-17}, {**health.waveform_stats(ac), "mean": -3.1e-17}
    r = compare.compare_results({"I": {"U": a, "V": a}}, {"I": {"U": b}})
    assert not [x for x in r["significant"] if x["stat"] == "mean"]
    assert r["columns_only_in_a"] == {"I": ["V"]} and r["columns_only_in_b"] == {}


def test_compare_sees_moved_condition_parts_and_repeated_part_names():
    f = lambda parts, mat: {"parts": [{"name": "M", "material": mat}, {"name": "M", "material": "N40"}],  # noqa: E731
                            "conditions": [{"name": "Torque", "type": "Torque", "parts": parts}]}
    d = compare.diff_flat(compare.flatten_facts(f([1, 2], "N42")), compare.flatten_facts(f([1], "N35")))
    assert {r["key"] for r in d["changed"]} == {"condition[Torque].parts", "material[M]"}
