"""Watch a running JMAG solve from the outside (files + processes), no JMAG API needed.

The calculation folder of a case (``<project>.jfiles/<model>~N/<study>~M/CaseK``) contains

* ``jmonitor``  - one ``*End_of_Step`` block per finished step  -> progress
* ``jcgmntr``   - rows ``step  nonlinear_iteration  linear_iterations`` -> convergence
* ``Designer.log`` - XML-ish messages with ``<status>Warning|Error</status>``

The solver runs as ``ExecSolver.exe <calc folder>/Designer.jcf`` -> ``jam.exe``.
``Application.CancelProcess`` blocks from a second connection, so cancelling is
done by terminating that process tree (Designer then returns with no result).
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from collections import defaultdict
from pathlib import Path


#: Start of a run in jmonitor: the control block of step 1. The solver appends to the file of an earlier run when that
#: run left no result to delete (seen on 23.0 after Designer crashed mid-solve: 310 old + 120 new steps).
_RUN_START = re.compile(r"\*CONTROL_DATA[^\n]*\n\s*1\s")


def _steps_of_last_run(text: str) -> int:
    start = max((m.start() for m in _RUN_START.finditer(text)), default=0)
    return text.count("*End_of_Step", start)


def progress(folder: str | os.PathLike) -> dict:
    f = Path(folder) / "jmonitor"
    if not f.is_file():
        return {"steps_done": 0, "monitor_found": False}
    try:
        text = f.read_text(errors="ignore")
        written = f.stat().st_mtime
    except OSError:
        return {"steps_done": 0, "monitor_found": True}
    return {"steps_done": _steps_of_last_run(text), "monitor_found": True,
            "last_write_age_s": round(max(0.0, _now() - written), 1)}


def _now() -> float:
    return time.time()


def _read(f: Path) -> str:
    """Text of a solver file, "" when it is missing or the running solver holds or removes it at this moment."""
    try:
        return f.read_text(errors="ignore")
    except OSError:
        return ""


def convergence(folder: str | os.PathLike, max_iter: int | None = None) -> dict:
    """Nonlinear iterations per step from jcgmntr; flags steps that hit the limit."""
    f = Path(folder) / "jcgmntr"
    iters: dict[int, int] = defaultdict(int)
    for line in _read(f).splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            step, it = int(parts[0]), int(parts[1])
            iters[step] = max(iters[step], it)
    if not iters:
        return {"available": False}
    vals = list(iters.values())
    out = {"available": True, "steps": len(iters), "max_nonlinear_iterations": max(vals),
           "mean_nonlinear_iterations": round(sum(vals) / len(vals), 2)}
    if max_iter:
        hit = sorted(s for s, v in iters.items() if v >= max_iter)
        out["steps_at_iteration_limit"] = hit[:50]
        out["n_steps_at_limit"] = len(hit)
    return out


_MSG = re.compile(r"<message>(.*?)</message>", re.S)


def log_messages(folder: str | os.PathLike, statuses=("Warning", "Error")) -> list[dict]:
    f = Path(folder) / "Designer.log"
    out = []
    for block in _MSG.findall(_read(f)):
        st = re.search(r"<status>(\w+)</status>", block)
        if not st or st.group(1) not in statuses:
            continue
        tx = re.search(r"<text>(.*?)</text>", block, re.S)
        step = re.search(r'<data key="STEP">(\d+)</data>', block)
        text = re.sub(r"<[^>]+>", " ", tx.group(1) if tx else "")
        out.append({"status": st.group(1), "text": " ".join(text.split())[:400],
                    "step": int(step.group(1)) if step else None})
    return out


#: Solver executables, as seen on JMAG-Designer 23.0 (2026-11-09, 2D Transient with rotation): designer.exe starts
#: jcwrap.exe "<console title>" <calc folder> "<install>/ExecSolver.exe" <calc folder>/Designer.jcf, which starts
#: "<install>/ExecSolver.exe" <calc folder>/Designer.jcf (unquoted path, forward slashes, trailing space). Its
#: children are the solver modules: mg2dnv.exe -rotation (2D mesh / rotation, first run of a study) and jam.exe
#: (no arguments). jam.exe "100 . 0" was also seen under a short-lived parent. Only ExecSolver.exe and jcwrap.exe
#: name the calc folder; killing the ExecSolver tree (taskkill /T) also ends mg2dnv / jam.
SOLVER_EXES = ("ExecSolver.exe", "jam.exe", "mg2dnv.exe")

# A .jcf argument: quoted, or an absolute drive/UNC path that may contain spaces (the match starts at the last
# drive root before ".jcf", so an executable path earlier on the line is not swallowed), or a bare token.
_JCF = re.compile(r'"([^"]*\.jcf)"'
                  r'|((?:[A-Za-z]:[\\/]|\\\\)(?:(?![A-Za-z]:[\\/]).)*?\.jcf)(?=\s|$)'
                  r'|(\S+\.jcf)(?=\s|$)', re.I)
_ABS = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/)")


def folder_from_command(cmd: str) -> str | None:
    """Calc folder from a solver command line: the directory of its ``...Designer.jcf`` argument. Only absolute
    paths count; a relative fragment (e.g. the tail of an unquoted path) gives None."""
    m = _JCF.search(cmd or "")
    if not m:
        return None
    path = (m.group(1) or m.group(2) or m.group(3)).strip()
    if not _ABS.match(path):
        return None
    return str(Path(path).parent)


def _under(child: str, parent: str) -> bool:
    c, p = _norm(child), _norm(parent)
    return c == p or c.startswith(p + "/")


def parse_process_lines(out: str, folder: str | None = None) -> list[dict]:
    """Rows 'pid<TAB>name<TAB>command' (or 'pid<TAB>command') -> [{pid, name, command}]. With `folder`: only
    processes whose parsed .jcf argument lies in that folder (path prefix, not a substring of the command line)."""
    procs = []
    for line in out.splitlines():
        if "	" not in line:
            continue
        cells = line.split("	", 2)
        pid, name, cmd = (cells if len(cells) == 3 else [cells[0], "ExecSolver.exe", cells[1]])
        if not pid.strip().isdigit():
            continue
        if folder:
            own = folder_from_command(cmd)
            if not own or not _under(own, folder):
                continue
        procs.append({"pid": int(pid), "name": name.strip(), "command": cmd.strip()})
    return procs


class ProcessList(list):
    """Process rows. ``error`` is set when the query itself failed: the list is then empty because nothing is known,
    not because nothing runs."""

    def __init__(self, rows=(), error: str | None = None) -> None:
        super().__init__(rows)
        self.error = error


def query_error(procs) -> str | None:
    """Why a solver_processes() answer is unknown, None when the query worked."""
    return getattr(procs, "error", None)


#: Last line of every process query: without it the script stopped half-way and an empty answer means "unknown".
_END = "#END-OF-QUERY"


def _query(script: str, timeout: float) -> str:
    """stdout of a PowerShell process query; OSError when it did not run to its end (WMI down, blocked by policy)."""
    out = _powershell(f"$ErrorActionPreference = 'Stop'; {script}; '{_END}'", timeout).rstrip()
    if not out.endswith(_END):
        raise OSError("the PowerShell process query (Win32_Process) failed")
    return out[: -len(_END)]


def _powershell(script: str, timeout: float) -> str:
    """stdout of a PowerShell snippet, exchanged as UTF-8. The console default is the OEM code page (936 on a Chinese
    Windows): a calc folder with non-ASCII characters then came back garbled, or failed to decode, and its solver
    was not found."""
    script = "try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch {}; " + script
    return subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


def _taskkill(pid: int, *flags: str) -> bool:
    try:
        return subprocess.run(["taskkill", "/PID", str(pid), *flags, "/F"], capture_output=True, timeout=30,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def solver_processes(folder: str | None = None, names: tuple[str, ...] = ("ExecSolver.exe",)) -> list[dict]:
    """Solver processes (default ExecSolver.exe only; optionally only the ones working in `folder`), as a
    ProcessList: check query_error() before reading an empty list as "no solver runs"."""
    if os.name != "nt":
        return []
    flt = " or ".join(f"Name='{n}'" for n in names)
    ps = (f"Get-CimInstance Win32_Process -Filter \"{flt}\" | "
          "ForEach-Object { \"$($_.ProcessId)`t$($_.Name)`t$($_.CommandLine)\" }")
    try:
        out = _query(ps, 30)
    except (OSError, subprocess.SubprocessError) as e:
        return ProcessList(error=str(e) or type(e).__name__)
    return ProcessList(parse_process_lines(out, folder))


def _norm(p: str) -> str:
    return str(p).replace("\\", "/").lower().rstrip("/")


def kill_solver(folder: str | None) -> list[int]:
    """Terminate the ExecSolver trees working in `folder`. Refuses without a folder: solver_processes(None) is every
    solver on the machine, including other JMAG instances' runs. Returns the pids taskkill confirmed as terminated."""
    if not folder or re.fullmatch(r"[A-Za-z]:", _norm(folder).strip()):  # a drive root contains every solver, too
        raise ValueError("kill_solver needs the calc folder of the run to stop; refusing to kill every solver")
    return [p["pid"] for p in solver_processes(folder) if _taskkill(p["pid"], "/T")]


def _orphans(rows: list[dict]) -> tuple[list[int], list[int]]:
    """(orphaned, kept) modeller.exe pids from process rows {pid, ppid, name, started}. Orphaned: the parent process
    is gone (its pid is free, or was reused by a process younger than the helper). Any living parent keeps it: a
    Geometry Editor the engineer opened from the Start menu is a child of explorer.exe and holds their work."""
    by_pid = {r["pid"]: r for r in rows}
    orphaned, kept = [], []
    for r in rows:
        if str(r.get("name", "")).lower() != "modeller.exe":
            continue
        parent = by_pid.get(r.get("ppid"))
        if parent is None or parent.get("started", 0) > r.get("started", 0):
            orphaned.append(r["pid"])
        elif str(parent.get("name", "")).lower() != "designer.exe":
            kept.append(r["pid"])
    return orphaned, kept


def _process_rows() -> list[dict]:
    out = _query("Get-CimInstance Win32_Process | ForEach-Object { $t = 0; "
                 "if ($_.CreationDate) { $t = $_.CreationDate.Ticks }; "
                 "\"$($_.ProcessId)`t$($_.ParentProcessId)`t$t`t$($_.Name)\" }", 60)
    rows = []
    for line in out.splitlines():
        cells = line.split("\t", 3)
        if len(cells) == 4 and all(c.strip().isdigit() for c in cells[:3]):
            rows.append({"pid": int(cells[0]), "ppid": int(cells[1]), "started": int(cells[2]), "name": cells[3].strip()})
    return rows


def cleanup_orphans() -> dict:
    """Terminate modeller.exe helpers whose parent designer.exe is gone; one with a living parent other than
    Designer (started by hand) is left alone and listed in kept_modeller_pids."""
    if os.name != "nt":
        return {"killed": []}
    orphaned, kept = _orphans(_process_rows())
    solvers = solver_processes()
    out = {"killed_orphan_modeller_pids": [p for p in orphaned if _taskkill(p)], "kept_modeller_pids": kept,
           "solver_processes": list(solvers)}
    return {**out, "solver_query_error": query_error(solvers)} if query_error(solvers) else out
