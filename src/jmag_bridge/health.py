"""Engineering health checks: is this simulation set up right, and are the results plausible?

Pure Python (no JMAG import) so every rule is unit-testable. The worker gathers
facts (``study_facts``); this module turns facts and results into findings:

    {"level": "error"|"warning"|"info", "code": "...", "message": "...", "fix": "..."}

Levels: *error* = the run is wrong or will fail; *warning* = likely wrong or
inaccurate; *info* = context worth knowing.
"""
from __future__ import annotations

import bisect
import cmath
import math
import re
from typing import Iterable, Sequence

COIL_CONDITIONS = ("Current", "FEMCoil")

# Single source of truth for the numeric limits used by the checks (and quoted in the docs).
# These are FAIL limits; healthy runs are usually far inside them (see README feedback ladder).
THRESHOLDS = {
    "kvl_rel": 1e-3,            # max |R i + dpsi/dt - v| / max|v|
    "energy_rel": 0.05,         # |1/2 sum(i psi) - W| / W   (linear-circuit identity)
    "power_balance_rel": 0.05,  # |<sum i dpsi/dt> - <T> omega| / max of the two
    "steady_rel": 0.02,         # last two periods differ by less than this
    "min_steps_per_period": 20,
    "flat_rel": 1e-9,           # a torque table whose pk-pk is below this (relative to max(1, |max|)) is flat
}

#: Equation names (case-insensitive) read as the pole count 2p / the pole-pair count p when deriving f_e; only
#: plausible values count (poles: even integer 2..120, pole pairs: integer 1..60), others are ignored.
POLE_EQUATIONS = ("poles", "pole", "n_poles", "npoles", "num_poles", "pole_number", "number_of_poles")
POLE_PAIR_EQUATIONS = ("pole_pairs", "polepairs", "pp", "p")


def _f(level: str, code: str, message: str, fix: str = "") -> dict:
    d = {"level": level, "code": code, "message": message}
    if fix:
        d["fix"] = fix
    return d


def _prop(row: dict, name: str):
    for p in row.get("properties", []) or []:
        if p.get("name") == name:
            return p.get("value")
    return None


def summarize(findings: list[dict]) -> dict:
    counts = {lvl: sum(1 for f in findings if f["level"] == lvl) for lvl in ("error", "warning", "info")}
    verdict = "FAIL" if counts["error"] else ("CHECK" if counts["warning"] else "PASS")
    return {"verdict": verdict, "counts": counts, "findings": findings}


# --------------------------------------------------------------------------- facts -> operating point

def motion_speed_rpm(facts: dict) -> float | None:
    """AngularVelocity [rpm] of the first RotationMotion condition with a non-zero speed, else None."""
    for c in facts.get("conditions", []) or []:
        if c.get("type") == "RotationMotion":
            w = _prop(c, "AngularVelocity")
            try:
                if w is not None and float(w) != 0.0:
                    return float(w)
            except (TypeError, ValueError):
                continue
    return None


def _is_poles(v: float) -> bool:
    """A plausible pole count 2p: an even integer 2..120."""
    return float(v).is_integer() and 2 <= v <= 120 and int(v) % 2 == 0


def _is_pole_pairs(v: float) -> bool:
    """A plausible pole-pair count p: an integer 1..60 (an equation 'P' = 1000 W is not one)."""
    return float(v).is_integer() and 1 <= v <= 60


def _equation_value(facts: dict, names: Sequence[str], plausible) -> float | None:
    """Value of the first equation named in `names` (case-insensitive) that passes `plausible`; others are ignored."""
    eqs = facts.get("equations") or {}
    low = {str(k).lower(): v for k, v in eqs.items()}
    for n in names:
        e = low.get(n)
        v = e.get("value") if isinstance(e, dict) else e
        try:
            if v is not None and math.isfinite(float(v)) and plausible(float(v)):
                return float(v)
        except (TypeError, ValueError):
            continue
    return None


def _source_frequency(facts: dict) -> tuple[float, str] | None:
    circuit = facts.get("circuit") or {}
    for k in circuit.get("components", []) if circuit.get("has_circuit") else []:
        if "Source" in str(k.get("type", "")):
            f = _prop(k, "Frequency")
            try:
                if f is not None and float(f) > 0:
                    return float(f), str(k.get("name"))
            except (TypeError, ValueError):
                continue
    return None


def derive_electrical_frequency(facts: dict) -> dict | None:
    """Electrical frequency of a rotating-machine study from what study_facts already carries (no JMAG probe).

    1. RotationMotion speed + a study equation naming the pole count (``poles`` ...) or pole pairs (``p`` ...):
       f_e = poles / 2 * rpm / 60.
    2. RotationMotion speed + the Frequency property of a circuit source (3-phase sources carry it), accepted
       only when the implied pole count 2 * 60 * f / rpm is an even integer (a synchronous drive).
    Returns {"hz", "source", "speed_rpm", "poles"} or None. Magnet part counts are not used: V-shaped poles and
    sector models make them differ from the pole count."""
    rpm = motion_speed_rpm(facts)
    if not rpm:
        return None
    poles = _equation_value(facts, POLE_EQUATIONS, _is_poles)
    if poles is None:
        pp = _equation_value(facts, POLE_PAIR_EQUATIONS, _is_pole_pairs)
        poles = 2 * pp if pp else None
    src = _source_frequency(facts)
    if poles:
        hz = poles / 2.0 * abs(rpm) / 60.0
        origin = "RotationMotion speed and the study's pole equation"
        if src and abs(src[0] - hz) > 1e-6 * hz:  # slip machine, or a source left at another frequency
            origin += (f"; circuit source '{src[1]}' runs at {src[0]:g} Hz instead: for an induction machine the stator "
                       "quantities have the source frequency")
        return {"hz": hz, "source": origin, "speed_rpm": rpm, "poles": poles}
    if src:
        implied = 2 * 60.0 * src[0] / abs(rpm)
        whole = round(implied)
        if abs(implied - whole) < 1e-6 * max(1.0, implied) and whole >= 2 and whole % 2 == 0:
            return {"hz": src[0], "source": f"Frequency of circuit source '{src[1]}' (consistent with "
                                            f"{whole} poles at {rpm:g} rpm)",
                    "speed_rpm": rpm, "poles": whole}
    return None


# --------------------------------------------------------------------------- preflight

def preflight(facts: dict, electrical_frequency_hz: float | None = None) -> list[dict]:
    out: list[dict] = []
    if electrical_frequency_hz is None and str(facts.get("type", "")).startswith("Transient"):
        d = derive_electrical_frequency(facts)
        if d:
            electrical_frequency_hz = d["hz"]
            out.append(_f("info", "FE_DERIVED", f"electrical frequency {d['hz']:.6g} Hz taken from {d['source']}",
                          "pass electrical_frequency_hz explicitly if this is not the electrical frequency"))
        else:
            rpm = motion_speed_rpm(facts)
            out.append(_f("info", "STEP_CHECKS_SKIPPED",
                          "COARSE_TIME_STEP and SHORT_SPAN were not checked: the electrical frequency is unknown",
                          f"pass electrical_frequency_hz=<poles/2 * {rpm:g}/60>" if rpm else
                          "pass electrical_frequency_hz=<excitation frequency; poles/2 * rpm/60 for a machine>"))
    stype = facts.get("type", "")
    transient = stype.startswith("Transient")
    dim = facts.get("dimension")
    parts = facts.get("parts", [])
    conds = facts.get("conditions", [])
    circuit = facts.get("circuit") or {}
    comps = circuit.get("components", []) if circuit.get("has_circuit") else []
    id2name = {p["id"]: p["name"] for p in parts}

    # materials
    missing = [p["name"] for p in parts if not p.get("material")]
    if missing:
        out.append(_f("error", "NO_MATERIAL", f"parts without material: {missing}",
                      "assign materials with jmag_set_material (air pockets: 'Air', or suppress the part)"))

    # stack length (2D)
    if dim == 2 and facts.get("model_thickness") is not None and abs(float(facts["model_thickness"]) - 1.0) < 1e-12:
        out.append(_f("warning", "DEFAULT_STACK_LENGTH",
                      "ModelThickness is 1 (JMAG default). Torque, flux linkage and EMF scale with it.",
                      "set the real stack length: jmag_set_properties(kind='study', values={'ModelThickness': L_mm})"))

    # excitation
    coil_part_ids: set[int] = set()
    for c in conds:
        if c["type"] in COIL_CONDITIONS:
            coil_part_ids.update(c.get("parts") or [])
            for sc in c.get("subconditions", []) or []:
                coil_part_ids.update(sc.get("parts") or [])
    has_magnet = any(p.get("is_magnet") for p in parts)
    exc_types = {"Current", "FEMCoil", "FEMConductor", "CurrentDensity", "MagneticFlux"}
    if not any(c["type"] in exc_types for c in conds) and not has_magnet:
        out.append(_f("error", "NO_EXCITATION", "no current/coil condition and no magnet: the field will be zero",
                      "add jmag_add_current (static) or a circuit + jmag_add_fem_coil (transient)"))

    for c in conds:
        t = c["type"]
        if t == "Current":
            if not c.get("parts"):
                out.append(_f("error", "COND_NO_PARTS", f"Current condition '{c['name']}' has no parts"))
            turns, cur = _prop(c, "Turn"), _prop(c, "Current")
            if turns is not None and float(turns) == 1.0:
                out.append(_f("warning", "DEFAULT_TURNS", f"Current condition '{c['name']}' has Turn=1 (default)"))
            if cur is not None and float(cur) == 0.0:
                out.append(_f("warning", "ZERO_CURRENT", f"Current condition '{c['name']}' has Current=0"))
        if t in ("FEMCoil", "FEMConductor"):
            link = c.get("link")
            names = [k["name"] for k in comps]
            if not link:
                out.append(_f("error", "UNLINKED", f"{t} '{c['name']}' is not linked to a circuit component",
                              "pass component=<name> to jmag_add_fem_coil"))
            elif link not in names:
                out.append(_f("error", "BAD_LINK", f"{t} '{c['name']}' links to missing component '{link}'",
                              f"components: {names}"))
            subs = c.get("subconditions", []) or []
            for sc in subs:
                if not sc.get("parts"):
                    out.append(_f("error", "COND_NO_PARTS", f"{t} '{c['name']}' side '{sc['name']}' has no parts"))
            if t == "FEMCoil" and dim == 2 and len(subs) == 2:
                d = [_prop(sc, "Direction2D") for sc in subs]
                if d[0] is not None and d[0] == d[1]:
                    out.append(_f("warning", "SAME_DIRECTION",
                                  f"FEM coil '{c['name']}' has both sides with the same Direction2D; "
                                  "a go/return pair is normally up/down", "check the winding layout"))

    # coils should not carry eddy currents
    eddy = [p["name"] for p in parts if p["id"] in coil_part_ids and p.get("eddy_current")]
    if eddy:
        out.append(_f("warning", "COIL_EDDY", f"coil parts with eddy-current calculation on: {eddy}",
                      "stranded coils: set EddyCurrentCalculation=0 on their material"))

    # circuit sanity
    if transient and any(c["type"] in ("FEMCoil", "FEMConductor") for c in conds):
        types = [k["type"] for k in comps]
        if not any("Source" in t for t in types):
            out.append(_f("error", "NO_SOURCE", "circuit has no voltage/current source"))
        if "Ground" not in types:
            out.append(_f("warning", "NO_GROUND", "circuit has no Ground; node potentials may be undefined"))
        for k in comps:
            if k["type"] == "Coil":
                turns = _prop(k, "Turn")
                if turns is not None and float(turns) == 1.0:
                    out.append(_f("warning", "DEFAULT_TURNS", f"coil component '{k['name']}' has Turn=1 (default)"))

    # step control
    step = facts.get("step") or {}
    if transient:
        n = step.get("Step")
        if n is not None and int(n) <= 1:
            out.append(_f("error", "ONE_STEP", "transient study has only one step"))
        dt = step.get("TimeStep") if step.get("StepType") == 0 else None
        if electrical_frequency_hz and dt:
            spp = 1.0 / (float(electrical_frequency_hz) * float(dt))
            if spp < THRESHOLDS["min_steps_per_period"] * (1 - 1e-6):   # 1/(f dt) carries float rounding
                out.append(_f("warning", "COARSE_TIME_STEP",
                              f"only {spp:.1f} steps per electrical period", "use >= 30-60 steps/period for EMF and torque"))
            span = float(dt) * (int(n) - 1) * float(electrical_frequency_hz) if n else 0
            if span < 1.0 - 1e-6:                      # exactly one period can come out as 0.999...9
                out.append(_f("warning", "SHORT_SPAN", f"simulated span is {span:.2f} electrical periods",
                              "simulate >= 1 period (more if the transient start matters)"))
        motion = [c for c in conds if c["type"] == "RotationMotion"]
        for c in motion:
            if not c.get("parts"):
                out.append(_f("error", "COND_NO_PARTS", f"RotationMotion '{c['name']}' has no parts"))
            w = _prop(c, "AngularVelocity")
            if w is not None and float(w) == 0.0 and not _prop(c, "LoadType"):
                out.append(_f("warning", "ZERO_SPEED", f"RotationMotion '{c['name']}' has AngularVelocity=0 (rotor will not move)",
                              "jmag_set_properties(kind='condition', name='<motion>', values={'AngularVelocity': rpm})"))
        if motion and not any(c["type"] in ("Torque", "Torque_Surface", "LorentzTorque") for c in conds):
            out.append(_f("info", "NO_TORQUE_COND", "rotation motion without a Torque condition: no torque table will be produced"))

    # mesh
    if facts.get("has_mesh") and facts.get("elements") is not None and facts["elements"] < 500:
        out.append(_f("warning", "COARSE_MESH", f"mesh has only {facts['elements']} elements",
                      "add local sizes (jmag_mesh_size) in air gap / thin features and compare a refined run"))
    if not facts.get("has_mesh"):
        out.append(_f("info", "NO_MESH_YET", "no mesh yet; it will be generated at run time"))
    if has_magnet:
        out.append(_f("info", "CHECK_MAGNETIZATION", "magnets present: verify the magnetization pattern with a B contour after the run"))
    return out


# --------------------------------------------------------------------------- waveforms

def finite(xs: Iterable[float]) -> bool:
    return all(isinstance(v, (int, float)) and math.isfinite(v) for v in xs)


def waveform_stats(y: Sequence[float]) -> dict:
    n = len(y)
    if n == 0:
        return {"n": 0}
    mean = sum(y) / n
    rms = math.sqrt(sum(v * v for v in y) / n)
    lo, hi = min(y), max(y)
    st = {"n": n, "mean": mean, "rms": rms, "min": lo, "max": hi, "pk_pk": hi - lo}
    if abs(mean) > 0.1 * rms:  # ripple is only meaningful for DC-like signals (torque, DC link)
        st["ripple_pct_of_mean"] = 100.0 * (hi - lo) / abs(mean)
    return st


def _interp(x: Sequence[float], y: Sequence[float], t: float) -> float:
    """4-point (cubic) Lagrange interpolation in increasing x; exact at the samples. Linear interpolation would lose
    5 % of a 6th-harmonic torque ripple sampled 60 times per period (relative error (6*2 pi/60)^2 / 8)."""
    k = min(max(bisect.bisect_left(x, t) - 2, 0), max(len(x) - 4, 0))
    xs, ys = x[k:k + 4], y[k:k + 4]
    out = 0.0
    for i, (xi, yi) in enumerate(zip(xs, ys)):
        w = 1.0
        for j, xj in enumerate(xs):
            if j != i:
                w *= (t - xj) / (xi - xj)
        out += w * yi
    return out


def _rounding(dt: float, period: float) -> float:
    """Mismatch between the data and the stated period that comes from a time step or frequency given in rounded
    figures (f = 33.3 Hz: 0.1 % of the period), not from missing data: 0.1 step or 0.3 % of the period, never more than
    half a step."""
    return min(0.5 * dt, max(0.1 * dt, 3e-3 * period))


def _period_grid(x: Sequence[float], period: float) -> tuple[int, list[float]] | None:
    """Uniform grid (both ends included) over the last period of x.

    Returns (index, []) when the samples x[index:] already are that grid, (-1, times) when the signal must be
    interpolated onto it (period not a whole number of steps - JMAG retimes steps for the slide mesh - or steps that
    are not uniform), None when x does not reach back one period (within _rounding)."""
    n = len(x)
    if n < 3 or period <= 0 or any(b <= a for a, b in zip(x, x[1:])):
        return None
    t0 = x[-1] - period
    j = bisect.bisect_left(x, t0)
    if j >= n - 1:
        return None                                    # less than one step per period
    dt = (x[-1] - x[j]) / (n - 1 - j)
    tol = 1e-3 * dt
    if j > 0 and t0 - x[j - 1] <= tol:
        j -= 1
    if t0 < x[0] - _rounding(dt, period):
        return None
    if abs(x[j] - t0) <= tol and all(abs(x[k] - (t0 + (k - j) * period / (n - 1 - j))) <= tol
                                                    for k in range(j, n)):
        return j, []
    m = max(4, math.ceil(period / dt - 1e-3))
    return -1, [t0 + k * period / m for k in range(m + 1)]


def _on_grid(x: Sequence[float], y: Sequence[float], grid: tuple[int, list[float]]) -> list[float]:
    j, times = grid
    return list(y[j:]) if j >= 0 else [_interp(x, y, t) for t in times]


def last_period(x: Sequence[float], y: Sequence[float], period: float) -> tuple[list[float], list[float]]:
    """Uniform samples of the last full period, first endpoint excluded (ready for `harmonics`).

    A period that is not a whole number of steps, or non-uniform steps, is interpolated onto a uniform grid of
    exactly one period: rounding the period to whole samples leaks the fundamental into every order (0.8 % too many
    samples read as several % EMF THD). Data holding exactly one period without its repeated end point is returned
    whole. Data shorter than one period gives ([], []): no spectrum or period mean can be stated from it."""
    if len(x) < 3 or period <= 0:
        return list(x), list(y)
    grid = _period_grid(x, period)
    if grid is None:
        span, dt = x[-1] - x[0], (x[-1] - x[0]) / (len(x) - 1)
        whole = dt > 0 and abs(span + dt - period) <= _rounding(dt, period)
        return (list(x), list(y)) if whole else ([], [])
    j, times = grid
    return (list(x[j + 1:]) if j >= 0 else times[1:]), _on_grid(x, y, grid)[1:]


def harmonics(y: Sequence[float], orders: int = 15) -> dict:
    """DFT of exactly one period of samples (endpoint excluded)."""
    n = len(y)
    if n < 4:
        return {}
    amps = []
    for k in range(0, min(orders, n // 2) + 1):
        s = sum(y[i] * cmath.exp(-2j * math.pi * k * i / n) for i in range(n))
        amps.append(abs(s) / n * (1 if k == 0 or 2 * k == n else 2))   # DC and Nyquist have no mirror bin
    fund = amps[1] if len(amps) > 1 else 0.0
    out = {"dc": amps[0], "fundamental": fund, "amplitudes": amps}
    # THD only means something for AC quantities (EMF, current, flux); torque is DC + 6k harmonics.
    if fund > 1e-15 and fund >= amps[0]:
        out["thd_pct"] = math.sqrt(sum(a * a for a in amps[2:])) / fund * 100
    return out


def periodicity(x: Sequence[float], y: Sequence[float], period: float) -> dict | None:
    """Compare the last period with the one before it (steady-state indicator)."""
    grid = _period_grid(x, period)
    if grid is None:
        return None
    a = _on_grid(x, y, grid)[1:]
    prev_end = x[-1] - period
    m = len(a)
    if grid[0] >= 0 and grid[0] >= m - 1 and all(
            abs(x[-1 - k] - period - x[-1 - k - m]) <= 2e-3 * period / m for k in range(m)):
        b = list(y[-2 * m:-m])                         # both periods lie on the samples
    elif prev_end - period * (1 - 1.0 / m) >= x[0] - 1e-3 * period / m:
        b = [_interp(x, y, prev_end - period + (k + 1) * period / m) for k in range(m)]
    else:
        return None
    scale = max(max(abs(v) for v in a), 1e-15)
    diff = max(abs(p - q) for p, q in zip(a, b)) / scale
    return {"max_rel_diff_last_two_periods": diff, "steady": diff < THRESHOLDS["steady_rel"]}


# --------------------------------------------------------------------------- physics invariants

def kvl_residual(t: Sequence[float], i: Sequence[float], v: Sequence[float], psi: Sequence[float],
                 resistance: float) -> dict:
    """v = R i + dpsi/dt with backward differences (JMAG uses implicit Euler).

    A small residual proves circuit polarity, connectivity and the FEM-coil link.
    """
    if not all(finite(q) for q in (t, i, v, psi)):      # max() skips NaN: a broken waveform must not pass
        return {"max_abs_residual_V": None, "max_rel_residual": None, "ok": False,
                "reason": "time, current, voltage or flux linkage contains NaN / Inf"}
    res = [abs(resistance * i[k] + (psi[k] - psi[k - 1]) / (t[k] - t[k - 1]) - v[k]) for k in range(1, len(t))]
    vmax = max((abs(x) for x in v), default=0.0) or 1e-15
    rel = max(res) / vmax if res else None
    return {"max_abs_residual_V": max(res) if res else None, "max_rel_residual": rel, "ok": rel is not None and rel < THRESHOLDS["kvl_rel"]}


def inductance_consistency(flux_linkages: Sequence[float], currents: Sequence[float], energy: float) -> dict:
    """Linear-circuit identity W = 1/2 sum(i_k psi_k). Holds closely unless iron saturates."""
    w_flux = 0.5 * sum(i * p for i, p in zip(currents, flux_linkages))
    if not any(currents) or (w_flux == 0.0 and energy == 0.0):
        return {"energy_from_fields_J": energy, "energy_from_flux_J": w_flux, "rel_diff": None, "ok": False,
                "unverified": True,
                "reason": "every coil current is zero or nothing is excited: the identity W = 1/2 sum(i psi) says "
                          "nothing here (magnet-only fields do not obey it); check a step / case with current"}
    rel = abs(w_flux - energy) / max(abs(energy), 1e-15)
    return {"energy_from_fields_J": energy, "energy_from_flux_J": w_flux, "rel_diff": rel,
            "ok": rel < THRESHOLDS["energy_rel"]}


def power_balance(t: Sequence[float], currents: dict, fluxes: dict, torque: Sequence[float], speed_rpm: float,
                  period: float) -> dict:
    """Electromechanical power balance over the last electrical period.

    mean(sum_k i_k dpsi_k/dt) = mean(T) * omega_mech + (eddy losses in conducting parts), because the
    stored magnetic energy returns to the same value after one period. Agreement within a few percent proves
    that torque, flux linkage, winding layout and motion are mutually consistent.
    """
    def unjudged(reason: str, **numbers: float) -> dict:
        return {**numbers, "ok": False, "unverified": True, "reason": reason}

    if not currents:
        return unjudged("no coil appears in both the current and the flux-linkage table")
    n = len(t)
    if any(len(q) != n for q in (torque, *currents.values(), *(fluxes[c] for c in currents))):
        return unjudged("current, flux-linkage and torque tables have different numbers of steps")
    grid = _period_grid(t, period)
    if grid is None:
        return unjudged("need at least one electrical period of samples (plus the step before it)")
    m = (len(grid[1]) or n - grid[0]) - 1
    if m < 4:
        return unjudged("need at least 4 steps per electrical period")
    h = period / m
    # Mid-point rule: mean of i over a step times delta psi. i[k] * delta psi (backward) adds the numerical loss
    # sum(delta i * delta psi) / 2, i.e. omega*dt/2 (5 % at 60 steps per period) of the *reactive* power, which
    # fails a correct field-weakening point; the mid-point sum of a stored-energy term over a period is zero.
    p_e = s_app = 0.0
    for name, i in currents.items():
        ig, pg = _on_grid(t, i, grid), _on_grid(t, fluxes[name], grid)
        im = [(a + b) / 2 for a, b in zip(ig, ig[1:])]
        e = [(b - a) / h for a, b in zip(pg, pg[1:])]
        p_e += sum(a * b for a, b in zip(im, e)) / m
        s_app += math.sqrt(sum(a * a for a in im) * sum(b * b for b in e)) / m
    omega = speed_rpm * 2 * math.pi / 60.0
    t_mean = sum(_on_grid(t, torque, grid)[1:]) / m
    p_mech = t_mean * omega
    numbers = {"mean_torque_Nm": t_mean, "mechanical_power_W": p_mech, "electromagnetic_power_W": p_e,
               "apparent_power_VA": s_app, "samples": m}
    if all(v == 0.0 for i in currents.values() for v in i):
        return unjudged("all coil currents are zero (open circuit / cogging run): there is no electrical power to "
                        "balance; run the check on a load point", **numbers)
    if s_app == 0.0 and p_mech == 0.0:
        return unjudged("flux linkage and torque are zero at every step: there is no power to balance (is the coil "
                        "linked to the circuit, and is this the right case?)", **numbers)
    if max(abs(p_e), abs(p_mech)) < 0.01 * s_app:
        return unjudged("the active power is below 1 % of the apparent power (current almost purely on the d axis): "
                        "its relative error is not meaningful; run the check on a point with torque", **numbers)
    ref = max(abs(p_e), abs(p_mech), 1e-12)
    rel = abs(p_e - p_mech) / ref
    return {"mean_torque_Nm": t_mean, "mechanical_power_W": p_mech, "electromagnetic_power_W": p_e,
            "rel_diff": rel, "ok": rel < THRESHOLDS["power_balance_rel"], "samples": m, "apparent_power_VA": s_app,
            "note": "difference = eddy-current losses in conducting parts + discretisation; sign: + = motoring"}


# Solver messages seen in practice, with what they mean. (pattern, level, code, explanation)
KNOWN_MESSAGES = [
    ("step control has been automatically updated", "info", "STEP_AUTO_UPDATED",
     "JMAG changed step count / time step to match the motion (slide mesh). Normal. Use the returned time axis."),
    ("calculation area of the force condition or the torque condition was extended", "info", "TORQUE_AREA_EXTENDED",
     "JMAG widened the torque integration region into the air for accuracy. Normal."),
    ("leakage inductance of fem-coil is ignored", "info", "LEAKAGE_L_IGNORED",
     "Coil leakage inductance is zero/too small and was skipped. Normal unless you meant to model end-winding inductance."),
    ("not converged", "warning", "NONLINEAR_NOT_CONVERGED",
     "Newton-Raphson hit its iteration limit at some steps. If those steps are current zero-crossings (B~0) it is "
     "usually harmless; otherwise raise NonlinearMaxIteration, refine the mesh where B changes fast, reduce the "
     "time step, try the direct solver, and check the BH curve is monotonic."),
    (r"interrupt(?:ion)? key \( ?ctrl ?\+ ?c ?\) (?:is|was|has been) pressed", "error", "RUN_INTERRUPTED",
     "The solve was stopped (Abort in 'Run Analysis' / jmag_cancel_run; seen on 23.0 as a warning of a run that "
     "still reports has_result): the results cover only the steps before the stop. Re-run for complete results."),
    ("negative or zero", "error", "NEGATIVE_ELEMENT_VOLUME",
     "Distorted elements, usually moving parts on a normal mesh. Rotating machines: mesh MeshType=1 (slide), "
     "AutoSlide=1, CircumferentialDivision so one step moves an integer number of elements, and make sure no user "
     "part bridges rotor and stator (suppress an air-gap region)."),
]


def classify_message(text: str, default_level: str) -> tuple[str, str, str]:
    """KNOWN_MESSAGES patterns are lowercase regexes, matched on the lowercased text with whitespace collapsed."""
    low = " ".join(text.lower().split())
    for pat, level, code, why in KNOWN_MESSAGES:
        if re.search(pat, low):
            return level, code, why
    return default_level, "SOLVER_" + default_level.upper(), ""


# Messages meaning the solver did not finish (lowercase regexes). Seen on JMAG-Designer 23.0 in failed runs:
# "The solver module jam was aborted." / "The solver module mg2dnv was aborted." (run errors), "jam.exe failed to
# execute.", Designer.log "The solver module was aborted." / "fail to execute the solver.", and jam 20286
# "Size of point array is zero" (a magnet without a solver curve).
SOLVER_ABORT_PATTERNS = (
    r"solver module(?: \S+)? was aborted",
    r"\bfail(?:ed)? to execute\b",
    r"size of point array is zero",
)
#: A stopped (cancelled) solve: JMAG 23.0 reports it as a run *warning* and keeps the partial results
#: ("The interruption key (Ctrl+C) is pressed. The program will be terminated.", measured 2026-11-09). Matched on
#: the lowercased, whitespace-collapsed text; spacing around "Ctrl + C" and the tense ("was" / "has been pressed")
#: are tolerated because only the one English wording was observed. worker/ops.py keeps a copy (_INTERRUPT_RE).
SOLVER_INTERRUPT_PATTERNS = (r"interrupt(?:ion)? key \( ?ctrl ?\+ ?c ?\) (?:is|was|has been) pressed",)
STEP_AUTO_UPDATED_PATTERN = r"step control has been automatically updated"


def is_interrupt_message(text: str) -> bool:
    flat = " ".join(str(text).lower().split())
    return any(re.search(p, flat) for p in SOLVER_INTERRUPT_PATTERNS)


def run_incomplete(steps_done: int | None, configured_steps: int | None, messages: Iterable[str] = ()) -> dict | None:
    """Text-independent cross-check of a run reported finished: the solver's jmonitor counted fewer finished steps
    than the study was set to. None when it cannot be judged: no count, or JMAG retimed the steps for the motion
    (STEP_AUTO_UPDATED: the configured count is then no longer the total). Not verified live (a stopped run was
    only ever recognised by its message)."""
    if not steps_done or not configured_steps or steps_done >= int(configured_steps):
        return None
    if any(re.search(STEP_AUTO_UPDATED_PATTERN, " ".join(str(m).lower().split())) for m in messages):
        return None
    return _f("error", "RUN_INCOMPLETE",
              f"the solver finished {steps_done} of {int(configured_steps)} steps (jmonitor) but the run was "
              "reported finished",
              "the solve was stopped or died early: results cover only the first steps; jmag_run it again")


def solver_abort_messages(run_env: dict, log_entries: Iterable[dict] | None = None) -> list[str]:
    """The messages of a finished run that say the solver aborted (empty list = no sign of an abort).

    Looks at the errors the run op collected (``result.errors`` or ``error.data.errors``), the JMAG messages logged
    during the run (``jmag_messages``) and the Error entries of the solver's Designer.log (``log_entries`` from
    ``solver_monitor.log_messages``). Warnings are ignored, except the interruption message of a stopped solve
    (``SOLVER_INTERRUPT_PATTERNS``): its partial results are not a finished run.
    """
    texts: list[str] = []
    warn: list[str] = []
    for part in (run_env.get("result"), (run_env.get("error") or {}).get("data")):
        if isinstance(part, dict):
            texts += [str(t) for t in part.get("errors") or []]
            warn += [str(t) for t in part.get("warnings") or []]
    texts += [str(t) for t in run_env.get("jmag_messages") or []]
    texts += [str(e.get("text", "")) for e in log_entries or [] if e.get("status") == "Error"]
    out: list[str] = []
    for t, pats in [(t, SOLVER_ABORT_PATTERNS + SOLVER_INTERRUPT_PATTERNS) for t in texts] + \
            [(t, SOLVER_INTERRUPT_PATTERNS) for t in warn]:
        flat = " ".join(t.split())
        if flat not in out and any(re.search(p, flat.lower()) for p in pats):
            out.append(flat)
    return out


def _flat(ys: Sequence[float]) -> bool:
    """All zero, or (with >= 2 samples) constant to THRESHOLDS['flat_rel']."""
    if not ys:
        return False
    peak = max(abs(v) for v in ys)
    if peak == 0.0:
        return True
    return len(ys) >= 2 and (max(ys) - min(ys)) <= THRESHOLDS["flat_rel"] * max(1.0, peak)


def postflight(run_info: dict, convergence: dict | None = None, tables: dict | None = None,
               electrical_frequency_hz: float | None = None, configured_steps: int | None = None,
               has_torque_condition: bool | None = None, steps_done: int | None = None) -> list[dict]:
    """run_info: has_result/errors/warnings; tables: {title: {"x": [...], "columns": {name: [...]}}}.

    has_torque_condition: False skips TORQUE_ZERO (None = unknown: a torque table implies the condition).
    steps_done: finished steps counted in the solver's jmonitor (None = unknown) -> RUN_INCOMPLETE (run_incomplete)."""
    out: list[dict] = []
    if run_info.get("has_result"):
        short = run_incomplete(steps_done, configured_steps,
                               list(run_info.get("warnings") or []) + list(run_info.get("errors") or []))
        if short:
            out.append(short)
    if configured_steps and tables:
        rows = max((len(tb.get("x", [])) for tb in tables.values()), default=0)
        if rows and rows != int(configured_steps):
            xs = next(iter(tables.values())).get("x", [])
            dt = (xs[1] - xs[0]) if len(xs) > 1 and isinstance(xs[0], (int, float)) else None
            out.append(_f("warning", "STEPS_CHANGED",
                          f"results have {rows} rows but the study was set to {configured_steps} steps"
                          + (f" (actual time step {dt:.6g} s)" if dt else ""),
                          "JMAG adjusts the time step for slide meshes or the run stopped early; "
                          "use the returned x values, not your nominal dt, for FFTs and averages"))
    if not run_info.get("has_result"):
        out.append(_f("error", "NO_RESULT", "the study has no results",
                      "check solver errors below, jmag_dialogs, and the run log"))
    for e in run_info.get("errors", []):
        level, code, why = classify_message(e, "error")
        out.append(_f(level, code, " ".join(e.split())[:500], why))
    for w in run_info.get("warnings", []):
        level, code, why = classify_message(w, "warning")
        out.append(_f(level, code, " ".join(w.split())[:300], why))
    if convergence and convergence.get("n_steps_at_limit"):
        out.append(_f("warning", "ITERATION_LIMIT",
                      f"{convergence['n_steps_at_limit']} step(s) hit the nonlinear iteration limit: "
                      f"{convergence.get('steps_at_iteration_limit', [])[:10]}",
                      "results at those steps are less accurate"))
    period = 1.0 / electrical_frequency_hz if electrical_frequency_hz else None
    unsteady: list[str] = []
    for title, tb in (tables or {}).items():
        cols = tb.get("columns", {})
        if title.lower().startswith(("circuit current", "line current")) and cols:
            # a balanced 3-phase source column is legitimately zero, so only flag an all-zero table
            if all(ys and max(abs(v) for v in ys) == 0.0 for ys in cols.values()):
                # Same intent as preflight: zero sources are a legitimate cogging / open-circuit run, so only
                # a warning, unless the flux-linkage tables are all zero too (then nothing is excited at all).
                flux_tables = [tb2.get("columns", {}) for t2, tb2 in (tables or {}).items()
                               if "flux" in t2.lower() and tb2.get("columns")]
                flux_zero = bool(flux_tables) and all(
                    all(ys2 and max(abs(v) for v in ys2) == 0.0 for ys2 in c2.values()) for c2 in flux_tables)
                out.append(_f("error" if flux_zero else "warning", "ZERO_CURRENT",
                              f"{title}: every circuit current is identically zero"
                              + (" and so is the flux linkage" if flux_zero else ""),
                              "source not connected, wrong wiring or zero amplitude; "
                              "expected for cogging-torque / open-circuit runs"))
        if (has_torque_condition is not False and title.lower().startswith("torque") and cols
                and all(finite(ys) for ys in cols.values()) and all(_flat(ys) for ys in cols.values())):
            zero = all(ys and max(abs(v) for v in ys) == 0.0 for ys in cols.values())
            out.append(_f("warning", "TORQUE_ZERO",
                          f"{title}: torque is {'identically zero' if zero else 'constant (flat)'} over every step",
                          "Torque condition not on the moving parts, no excitation, rotor not moving (AngularVelocity "
                          "0) or a symmetric rotor position in a static study; check jmag_list_conditions and "
                          "jmag_contour_image"))
        for col, ys in cols.items():
            if not finite(ys):
                out.append(_f("error", "NON_FINITE", f"{title} / {col} contains NaN or Inf"))
                continue
            low = title.lower()
            if period and len(ys) > 4 and low.startswith(("torque", "coil flux", "fem coil flux", "circuit current")):
                p = periodicity(tb["x"], ys, period)
                if p is None and tb.get("x_name") == "time" and title not in unsteady:
                    unsteady.append(title)
                if p and not p["steady"]:
                    # torque and flux linkage feed every reported number: warning; currents settle slower: info
                    out.append(_f("info" if low.startswith("circuit current") else "warning", "NOT_STEADY",
                                  f"{title} / {col}: last two periods differ by {100 * p['max_rel_diff_last_two_periods']:.1f}%",
                                  "simulate more periods or use time-periodic (TP-EEC) settings"))
    if unsteady:
        out.append(_f("info", "STEADY_NOT_CHECKED",
                      f"NOT_STEADY was not checked for {unsteady}: the results hold less than two electrical periods",
                      "simulate >= 2 periods to prove the last one is steady state"))
    return out
