# Feedback: finding codes, what they mean, what to do

Every tool returns `{"ok", "result" | "error": {"message", "hint"}, "jmag_messages", "seconds"}`.
`jmag_check` / `jmag_physics_check`: `ok` only means "the tool ran"; the judgement is `passed` (bool) and
`verdict` inside `result`, plus `hint` (the fixes to apply). Read `passed`/`verdict`, never `ok`, to decide
whether the model is fine. `jmag_check`: PASS = no warnings/errors (infos allowed), CHECK = warnings to think
about (`passed` is still true), FAIL = errors (`passed` false); the findings list stays at the top level
(`findings` for `stage='pre'`, `health.findings` for `stage='post'`). `jmag_physics_check`: PASS or FAIL; a
failed invariant is `ok: true, passed: false` and `result.hint` names the likely causes.
Result reads (`jmag_get_result`, `jmag_export_results`, `jmag_plot`, `jmag_experiment`) carry
`result.unverified`: the checks not yet run on that study's current results this session (`post-check`,
`physics-check`; `[]` when both ran; reset when the study is solved again). Run them before quoting a number,
or repeat the number to the user as unverified.

## Call level

| Signal | Meaning | Action |
|---|---|---|
| `error.type = JmagError` | JMAG logged an error while the call ran | read `jmag_messages`; the partial result may be wrong |
| `error.type = OpError` | the bridge refused or verified a failure (unknown name, missing part, readback mismatch) | follow `hint` (closest names are listed) |
| `JmagCrashed` | Designer died during the call | `jmag_connect(launch_new=true)`, reopen last saved project, `jmag_cleanup` |
| timeout ("did not answer within ...", `error.dialogs` attached) | JMAG is probably blocked by a modal dialog; the worker was restarted | `jmag_dialogs`, `jmag_screenshot`, click a safe button (Cancel/No, never on `Run Analysis`), `jmag_connect` |
| `mismatch: true` in `applied` | value read back differs from what was set | unit or range problem; check `jmag_get_properties(with_help=true)` |

## Pre-run (`jmag_check stage='pre'`)

| Code | Level | Fix |
|---|---|---|
| NO_MATERIAL | error | assign materials; air pockets get `Air` or are suppressed |
| DEFAULT_STACK_LENGTH | warning | set `ModelThickness` (2D results scale with it) |
| NO_EXCITATION | error | add Current / FEM coil / magnets |
| COND_NO_PARTS | error | condition or coil side without parts |
| UNLINKED / BAD_LINK | error | FEM coil must link to an existing circuit component |
| SAME_DIRECTION | warning | go/return sides of a coil normally up/down |
| COIL_EDDY | warning | stranded coils: `EddyCurrentCalculation: 0` |
| NO_SOURCE / NO_GROUND | error / warning | circuit incomplete |
| DEFAULT_TURNS / ZERO_CURRENT | warning | default Turn=1 or zero current |
| ONE_STEP / COARSE_TIME_STEP / SHORT_SPAN | error / warning | step control vs electrical frequency |
| ZERO_SPEED | warning | RotationMotion `AngularVelocity` is 0 |
| NO_TORQUE_COND | info | no torque table will exist |
| COARSE_MESH / NO_MESH_YET | warning / info | mesh |
| CHECK_MAGNETIZATION | info | look at a B contour after the run |
| STEP_CHECKS_SKIPPED | info | electrical frequency unknown: COARSE_TIME_STEP / SHORT_SPAN not checked - pass `electrical_frequency_hz` |
| FE_DERIVED | info | electrical frequency derived from speed + `poles` equation or source `Frequency`; check the named source |

## Post-run

| Code | Level | Meaning |
|---|---|---|
| NO_RESULT | error | the study has no results (the solve failed or never produced any) |
| NEGATIVE_ELEMENT_VOLUME | error | moving parts on a normal mesh / part bridging rotor-stator -> slide mesh, suppress gap region |
| RUN_INTERRUPTED | error | the solve was stopped (Abort / `jmag_cancel_run`): partial results only - re-run |
| RUN_INCOMPLETE | error | jmonitor counted fewer steps than configured (no retiming message): stopped early - re-run |
| SOLVER_ERROR / SOLVER_WARNING | error / warning | unknown message - read it |
| NONLINEAR_NOT_CONVERGED, ITERATION_LIMIT | warning | see "convergence" below |
| STEP_AUTO_UPDATED | info | JMAG retimed steps for motion - normal |
| TORQUE_AREA_EXTENDED | info | normal |
| LEAKAGE_L_IGNORED | info | normal unless you set leakage L on purpose |
| STEPS_CHANGED | warning | rows != configured steps: use the returned time axis |
| NON_FINITE | error | NaN/Inf in results |
| CHECK_NOT_RUN | error | report or tables could not be read: nothing was judged - reconnect, repeat the check |
| CHECK_PARTIAL | warning | the part named in the message was not judged - repeat the check |
| STEADY_NOT_CHECKED | info | less than two electrical periods: NOT_STEADY could not be judged |
| ZERO_CURRENT | warning / error | every circuit current is zero (warning: expected for cogging / open circuit; error when flux linkage is zero too) |
| NOT_STEADY | warning (torque, flux) / info (current) | last two electrical periods differ > 2 %: simulate more periods before quoting means |
| TORQUE_ZERO | warning | torque identically zero or flat to 1e-9 (>= 2 rows) with a Torque condition: check the Torque condition parts, excitation, speed, rotor position |

### Convergence
`convergence.steps_at_iteration_limit` lists steps where Newton hit `NonlinearMaxIteration`.
If they are spaced exactly half an electrical period apart (current zero crossings, B ~ 0) this
is a relative-tolerance artefact and harmless. If they cluster at peak load, raise the limit
(`NonlinearMaxIteration: 50`), refine the mesh where B changes quickly, shorten the time step, or
check the BH curve.

## Physics invariants (`jmag_physics_check`)

| check | identity | normal |
|---|---|---|
| `kvl` | v_probe = R i + dpsi/dt (backward Euler, as JMAG integrates) | rel. residual ~1e-7; > 1e-3 = wiring/polarity/link wrong |
| `energy` | W = 1/2 sum(i psi) | < 1 % linear iron; few % when saturated |
| `power_balance` | mean(sum i dpsi/dt) = mean(T) omega over one period (mid-point rule: no numerical loss from the reactive power, so field-weakening and off-angle points balance too) | < 1 %; larger = eddy losses in conducting parts, wrong speed, wrong torque parts |

Verdict UNVERIFIED (`passed: false`, `unverified: true`) = the data cannot decide the identity: zero current (cogging,
open circuit), less than one period, or almost no active power. Not a failure and not a pass: check a load point.

## Waveform statistics (`jmag_get_result` with `electrical_frequency_hz`)

`stats.<column>.last_period` gives the mean, fundamental and harmonic amplitudes over the last
electrical period (sample count taken from the actual time axis). THD is only reported for AC
quantities; torque ripple is in `harmonic_amplitudes` (6k harmonics for 3-phase machines; orders
0..9 unless `n_harmonics` asks for more) and in `stats.<column>.ripple_pct_of_mean`.
`stats.<column>.periodicity.steady` tells whether the last two periods agree.

## Visual checks

- B contour: alternating poles, flux closing through yokes, teeth 1.4-1.8 T and yoke 1.2-1.6 T
  for typical silicon steel designs; max markers at sharp inner corners are singularities.
- Circuit image: every terminal connected, ground present, probes on the intended node.
- Model image (`show_mesh`): elements across the air gap (>= 2-4 layers), no slivers.

## Toolchain

`jmag_self_test` (C-core inductor, static + transient): six checks must PASS. Run it after
installing, after JMAG updates, or when results look suspicious before you blame the model.
