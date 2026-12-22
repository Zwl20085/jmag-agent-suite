# Tool map: every jmag_* tool in one line

Contents: Session - Project - Geometry - Design helpers - Study setup - Materials - Excitation -
Circuit - Mesh - Run - Standard tests - Losses and efficiency - Parametric - Results -
Knowledge - Meta - Blocking times

Every tool returns `{"ok", "result" | "error": {"message", "hint"}, "jmag_messages", "seconds"}` (except
`jmag_dialogs`, a list, and image tools, `[json, image]`). Result reads carry `result.unverified`: the checks
(`post-check`, `physics-check`) not yet run on that study's current results. For `jmag_check` /
`jmag_physics_check` / `jmag_self_test`, `ok` means "the tool ran"; read `passed` and `verdict` in `result`.
A misspelt argument name is refused (`UnknownArgument`, nothing was run). Output files must carry the extension of
their kind (.png, .csv, .jproj ...); a missing one is added.
The tool's own description is authoritative for parameters; this file is for finding the tool.

## Session
- `jmag_status` - installation, worker and connection state, running JMAG instances, open dialogs; `solver_processes`, `newest_monitor_age_s`, `stalled` for a running solve; `worker.busy` = a long call still runs. Call first.
- `jmag_connect(pid?, launch_new?, visible?)` - attach to a JMAG (by pid / last used) or start a detached new one.
- `jmag_capabilities(model?)` - JMAG version, study types offered (magnetic, thermal, structural ...), API members present for cases/loss/maps/optimisation/winding/export, solver executables. No licence query exists: a listed type can still fail at Run.
- `jmag_dialogs(click?, title_filter?, pid?)` - list the dialogs of the connected JMAG (`pid=0`: of every JMAG); `click="Cancel"` presses a button. No dialogs = an empty list, which reaches the client without any text content: not a failure.
- `jmag_screenshot(out_dir?)` - images of every JMAG window, including hidden dialogs.
- `jmag_cleanup` - kill orphaned `modeller.exe` helpers of dead Designers; report solver processes and `kept_modeller_pids` (editors started by hand).
- `jmag_quit(save?)` - close the connected Designer (`save=true` can block up to 600 s).
- `jmag_doctor` - install diagnostics without touching JMAG (Python, mcp, JMAG_HOME, JMAG's Python and PyJmag import, state dir, skills); relay each non-PASS `fix`.

## Project
- `jmag_new_project(path, overwrite?)` - create and save a `.jproj` (required before DXF import).
- `jmag_open_project(path)` - open a project (work on a copy).
- `jmag_save_project(path?, overwrite?)` - save, or Save As with `path` (*.jproj; another existing project there needs `overwrite=true`).
- `jmag_summary` - models (dimension, parts) and studies (type, results).
- `jmag_inventory` - project tree: models -> studies (type, solved, conditions, result tables, calc folder); flags unsolved studies. Use first in a project you did not build.

## Geometry
- `jmag_import_dxf(path, model_name?)` - 2D import; every closed loop becomes a part (area, centroid returned).
- `jmag_import_cad(path, model_name?, healing?, remove_sheet?, unit?)` - 3D STEP/IGES/Parasolid/SAT import; parts arrive as `<assembly>/<product>` (verified 23.0). Preview the names offline: `python -m jmag_bridge.cad3d model.step`. 3D Static workflow: `jmag-simulation` -> `references/static-3d.md`.
- `jmag_dxf_inspect(path)` - offline look at a user-supplied DXF: closed loops, draft labels and inside points, to review before import. See `jmag-geometry` -> User-supplied DXF.
- `jmag_list_parts(model?)` - id, name, area/volume, centroid (area/volume units unverified).
- `jmag_rename_parts(renames)` - rename by name, id or an `[x, y]` point inside the part. Names must be unique: every other tool refuses a name that several parts carry.
- `jmag_suppress_parts(parts, suppress?, study?)` - treat parts as absent (e.g. a DXF air-gap ring).
- `jmag_model_image(path?, show_mesh?)` - PNG of geometry or mesh.

## Design helpers (pure Python, no JMAG needed)
- `jmag_estimate(kind, params?)` - hand calculation with value, formula, assumptions and expected FEA tolerance; `kind='list'` lists kinds (`dq_to_phase` and `phase_to_dq` convert dq currents/fluxes to phase quantities and back; gap B, Carter, winding factor, EMF/torque constant, dq torque, inductances, gapped core, tooth/yoke B, slot fill, copper loss, electrical frequency, step plan, Steinmetz iron loss).
- `jmag_units(convert, value, from_unit, to_unit, poles?, base?)` - speed (mech/electrical), length, flux density, angle (mech/electrical), area incl. AWG, per-unit.
- `jmag_winding_plan(slots, poles, phases?, layers?, coil_pitch?, turns?, parallel_paths?)` - star-of-slots layout: balance check, slot map with part names, kw per harmonic, MMF harmonics, symmetry sector, `labels_coils` for FEM-coil sides.

## Study setup
- `jmag_create_study(study_type, name, model?)` - Static2D / Transient2D / Frequency2D (+AX), Static / Transient / Frequency (3D; only 3D Static is verified).
- `jmag_duplicate_study(study, new_name)` - copy settings without results (variants, operating points).
- `jmag_delete_study(study)` - delete a study and its results (ask first).
- `jmag_get_properties(study, kind?, name?, index?, names?, with_help?)` - list property names/types/values.
- `jmag_set_properties(study, values, kind?, name?, index?, strict?)` - set with read-back; unknown names get suggestions.
- `jmag_set_step(study, steps?, time_step?, end_time?, step_type?)` - transient step control: `steps` + `time_step`, or `steps` + `end_time` (both together are refused); `steps` alone keeps the time axis type.
- `jmag_set_equations(study, equations, descriptions?)` - study parameters/equations usable as property values.
- `jmag_get_equations(study)` - list equations with expression and value.

## Materials
- `jmag_find_materials(query?, limit?)` - search the material library.
- `jmag_create_material(name, bh?, density?, conductivity?, loss?, overwrite?, kind?, br?, mu_r?, temperature?, br_temp_coeff?)` - custom soft-magnetic B-H material (kind `steel`, verified) or permanent magnet (kind `magnet`: linear Br + mu_r with optional Br(T) scaling, verified; or a demagnetisation `bh` curve, read-back verified, solver use unverified).
- `jmag_set_material(study, parts, material, properties?, orientation?)` - assign material and magnet orientation.

## Excitation and conditions
- `jmag_add_current(study, name, parts, turns, current, direction?)` - static `Current` condition (no circuit); 2D only (writes `Direction2D`). A 3D `Current` needs an inflow face: snippet S-3D-2 in `jmag-scripting`.
- `jmag_add_fem_coil(study, name, component, sides, turns?, resistance?)` - FEM coil linked to a circuit Coil.
- `jmag_add_fem_conductor(study, name, component, conductors)` - solid conductors with eddy currents (bars, hairpins).
- `jmag_winding(study, coils, mode?, ...)` - apply a `jmag_winding_plan` layout: `mode='fem_coil'` (verified) one FEM coil per phase; `mode='jmag_winding'` JMAG's winding definition (unverified).
- `jmag_add_condition(study, condition_type, name, parts?, properties?)` - RotationMotion, Torque, Force, boundaries ...
- `jmag_list_conditions(study)` - conditions with parts, links, sub-conditions, properties.
- `jmag_delete_condition(study, name)` - delete a condition.

## Circuit
- `jmag_circuit_quick(study, topology, coils, source, probe?)` - standard 1-phase / 3-phase source circuits, correctly wired. A sin source needs `amplitude` (peak) and `frequency`; a 3-phase one is always sin.
- `jmag_circuit_add(study, components?, wires?)` - free-form circuit editing on JMAG's grid.
- `jmag_circuit_summary(study)` - components, properties, wire count, terminal offsets.
- `jmag_circuit_image(study, path?)` - render the circuit to check the wiring.

## Mesh
- `jmag_mesh(study)` - generate now (blocks up to 3600 s, no background mode); element/vertex counts; fails loudly on bad geometry.
- `jmag_mesh_size(study, parts, size, name?)` - local mesh size on parts.

## Run
- `jmag_check(study, stage?, electrical_frequency_hz?)` - pre-run lint or post-run health; PASS/CHECK/FAIL; a read that failed is CHECK_NOT_RUN / CHECK_PARTIAL, never a silent PASS.
- `jmag_run(study, wait_seconds?, overwrite?, check_first?, force?, electrical_frequency_hz?)` - solve the current case in a runner process; `overwrite` replaces the results of that case only.
- `jmag_run_status` - progress, ETA, convergence, dialogs; solver report and post-check when finished. Top-level
  `ok` is false when the run failed or `solver_aborted` is true (JMAG's messages say the solver aborted): no usable
  results even if `state` is `finished`. After `jmag_cancel_run`: `cancelled: true`, `ok` false. Without a bridge-owned run (server restart, GUI solve): `owned: false`,
  `state: running` while a solver or 'Run Analysis' window exists, else `state: none` (`unknown` when Windows did not
  answer the process query); both ok false.
- `jmag_cancel_run` - safe cancel (Abort -> answer the prompt -> only then terminate the solver). Also works without a bridge-owned job when the connected JMAG shows a Run Analysis window (verified on 23.0;
  the study keeps the steps solved so far, flagged RUN_INTERRUPTED / solver_aborted). Blocks up to ~6 min; it goes on when
  your client gives up on the call, and a second call waits for the same stop.
- `jmag_solver_report(study)` - solver errors/warnings, element count, calc folder.

## Standard tests
- `jmag_experiment(kind, study, params, action?)` - `cogging` | `back_emf` | `load_point` | `inductance_static` on a duplicate study, read-back of every change, metrics plus the matching invariant; `action='analyze'` for long solves.

## Losses and efficiency
- `jmag_loss_study(action, study, ...)` (verified) - `create` an iron-loss study from a solved Transient study (parts, `frequency_hz`, reference steps) and run it; `results` = loss totals per part.
- `jmag_efficiency_map(action, study, ...)` (unverified) - EfficiencyMapDefinition settings (limits, control, loss options, temperatures) and results/exports/point queries.

## Parametric
- `jmag_case_table(study, action?, ...)` (verified) - design-table parameters and cases (0-based, case 0 = base), add/set/remove/activate, current case.
- `jmag_run_cases(study, cases?, method?, ...)` - solve cases in the runner: `loop` (verified), `all_cases`, `optimization` (unverified); progress via `jmag_run_status`. `ok` is false when any case failed, was cancelled or interrupted.
- `jmag_optimization_table(study, action?, ...)` (unverified) - variable ranges, objectives, constraints, CSV monitoring of JMAG's optimiser.

## Results
- `jmag_list_results(study, case?)` - result tables (name, unit, columns, rows); `case` = design-table case.
- `jmag_get_result(study, table, columns?, electrical_frequency_hz?, max_points?, case?, n_harmonics?)` - one table with stats, harmonics (index k = order k, [0] = DC; limited by `n_harmonics`), periodicity.
- `jmag_export_results(study, out_dir, tables?)` - one CSV per table.
- `jmag_export_table(study, path, kind?, ...)` - JMAG's own writers: all tables, all cases, one table, field tables (save first: a field-export sequence crashed Designer once).
- `jmag_case_report(study, path, case?)` - JMAG's own case report (`WriteCaseReport`); save the project first.
- `jmag_contour_image(study, result_type?, component?, step?, path?)` - contour PNG with min/max.
- `jmag_field_data(study, step?, quantities?, out?, case?, per_part?)` (2D) - the field at one step as a JSON file (nodes, triangles, parts, B/Bx/By/Az/J ...) read from the result file outside JMAG, plus per-part max/min/mean; verified against `jmag_contour_image`.
- `jmag_field_plot(study | data_path, step?, quantity?, flux_lines?, parts?, hide_air?, smooth?, kind?, cmap?, vmin?, vmax?, dpi?)` (2D) - the bridge's own field plot (|B| + flux lines + part outlines, or the mesh) with the drawn numbers; air hidden by default (`hide_air=False` = full domain).
- `jmag_field_probe(study | data_path, circle | segment, quantity?, pole_pairs?, method?)` (2D) - values along a circle or segment (air-gap Br/Bt waveform) with harmonics and a PNG.
- `jmag_physics_check(study, check, ...)` - `kvl` | `energy` | `power_balance` invariants; `result.passed` /
  `verdict` (PASS | FAIL | UNVERIFIED = the data cannot decide it) / `hint`. Omitted speed, electrical frequency, coil, probe and resistance are derived from the study
  (`result.defaults_used`), so `jmag_physics_check(study, 'power_balance')` is one call for a 3-phase PMSM.
- `jmag_compare(study_a, study_b, tables?, threshold_pct?)` - setup differences that could explain a change, plus result statistics side by side with % deltas.
- `jmag_plot(kind, data | csv_path | study+table, ...)` - `waveform` | `fft` | `sweep` | `map` | `torque_speed` PNG plus the plotted numbers in text (needs the `plots` extra / matplotlib); field and mesh plots go through `jmag_field_plot`.
- `jmag_make_report(title, studies, out_dir, ...)` - Markdown folder (setup, every finding, convergence, statistics with sources, images, invariants you pass in or the ones recorded this session, sweeps, doubts incl. missing checks, replay script).

## Knowledge and escape hatch
- `jmag_docs_search(query, limit?)` - search the JMAG manual installed on this machine.
- `jmag_docs_page(page, max_chars?)` - full text of one manual page.
- `jmag_api_lookup(query, limit?)` - JMAG Python API methods from the installed `designer.py`.
- `jmag_exec_python(code, timeout_s?)` - run Python 3.8 in the worker with `app` in scope.

## Meta
- `jmag_self_test(keep_open?, work_dir?)` - known-answer C-core test of the toolchain (6 checks).
- `jmag_journal(export_script?, session_only?)` - log of state changes; exports a replayable script.
- `jmag_star_repo(action)` - the user's answer to the one-time `first_run_note` (star | open | dismiss), as `first_run_action` says; only after an explicit answer.
- `jmag_guide(topic?, reference?)` - these skills and their references as text, for clients that do not load skills.

## Blocking times
A call that blocks longer than your client's tool timeout fails on the client while JMAG keeps working: check
`jmag_status` and `jmag_dialogs` before retrying. `jmag_import_cad` and `jmag_mesh` have no background mode:
`jmag_status` shows `worker.busy` until they are done.

| Tool | Blocks up to |
|---|---|
| `jmag_mesh` | 3600 s |
| `jmag_import_cad` | 1800 s |
| `jmag_loss_study` (run) | 3600 s |
| `jmag_export_table`, `jmag_case_report` | 1800 s |
| `jmag_export_results`, `jmag_efficiency_map` (results) | 900 s |
| `jmag_import_dxf` | 600 s |
| `jmag_experiment` | 600 s (`wait_seconds`; then `action='analyze'`) |
| `jmag_exec_python` | 600 s (`timeout_s`) |
| `jmag_open_project`, `jmag_save_project`, `jmag_quit(save=true)` | 600 s |
| `jmag_self_test` | ~120 s |
| `jmag_docs_search` | ~60 s on the first call (builds the index), fast afterwards |
| `jmag_run` | `wait_seconds` (default 120), then returns `state: running`; poll `jmag_run_status` |
