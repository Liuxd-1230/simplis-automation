"""Native SIMetrix/SIMPLIS 8.40 schematic runner: multi-group export, scalar metrics,
DOM parameter overrides, pre-run budget checking, diagnostics & single-session sweeps.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import shutil
import time
from typing import Any, Callable, Mapping, Sequence

from .diagnostics import diagnose_run
from .execution import (
    _group_slug,
    _vector_slug,
    assess_simulation_status,
    build_simulation_script,
    build_single_session_sweep_script,
    parse_scalar_metrics_file,
    validate_group_evidence,
)
from .measurements import estimate_waveform_bytes
from .run_storage import check_budget, finish_run, fresh_directory
from .runtime import resolve_runtime
from .units import parse_quantity
from .vectors import summarize_show_file
from .watchdog import WatchdogConfig, run_script_with_watchdog


_ATTR_TOKEN_RE = re.compile(r'(\w+)=(?:"((?:\\.|[^"\\])*)"|([^\s]+))')
_VERILOG_PATH_RE = re.compile(
    r"""(?i)(?:verilog_file|verilog|file|model|script)\s*=\s*(?:"([^"]+\.v)"|'([^']+\.v)'|([^\s"'\\/;,]+\.v|[^\s"']+[/\\][^\s"']+\.v))"""
)
_QUOTED_VERILOG_RE = re.compile(r"""["']([^"'\r\n]+\.v)["']""", re.I)
_PSP_NPT_RE = re.compile(r"(?i)\bPSP_NPT\s*=\s*([0-9eE.+_-]+[A-Za-z]?)")
_INCLUDE_CARD_RE = re.compile(r"""(?im)^\s*\.(?:include|inc|lib)\s+(?:"([^"]+)"|'([^']+)'|(\S+))""")


def _parse_attrs(line: str) -> dict[str, str]:
    return {
        m.group(1): m.group(2) if m.group(2) is not None else m.group(3)
        for m in _ATTR_TOKEN_RE.finditer(line)
    }


def _extract_native_dependencies(source_file: Path, text: str) -> tuple[list[str], list[str]]:
    """Extract hierarchical .sxcmp component paths and relative .v/.inc/.lib paths from .sxsch/.sxcmp."""

    components: list[str] = []
    auxiliary: list[str] = []
    in_instance = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line == ".Instance":
            in_instance = True
            continue
        if line == ".EndInstance":
            in_instance = False
            continue
        if in_instance and line.startswith("Attributes "):
            attrs = _parse_attrs(line)
            if attrs.get("type") == "component" and attrs.get("path"):
                components.append(attrs["path"])
        # Check Verilog references in Property lines or attributes
        for m in _VERILOG_PATH_RE.finditer(line):
            vpath = m.group(1) or m.group(2) or m.group(3)
            if vpath:
                auxiliary.append(vpath)
        if ".v" in line.casefold():
            for qm in _QUOTED_VERILOG_RE.finditer(line):
                cand = qm.group(1)
                if cand and cand not in auxiliary:
                    auxiliary.append(cand)
        # Check .include/.inc/.lib lines embedded in schematic Text blocks
        inc_m = _INCLUDE_CARD_RE.match(line)
        if inc_m:
            ref = inc_m.group(1) or inc_m.group(2) or inc_m.group(3)
            if ref:
                auxiliary.append(ref)
    return components, auxiliary


def snapshot_native(source: Path, project: Path, destination: Path) -> Path:
    """Recursively copy a native .sxsch, its .sxcmp hierarchy, and relative .v/.inc/.lib files."""

    project = Path(project).resolve()
    destination = Path(destination).resolve()
    source = Path(source).resolve()

    pending: list[Path] = [source]
    seen: set[Path] = set()

    while pending:
        path = pending.pop().resolve()
        if path in seen:
            continue
        if not path.is_relative_to(project):
            raise ValueError(f"Native module is outside declared project root: {path}")
        if not path.is_file():
            raise FileNotFoundError(f"Native module or referenced dependency not found: {path}")

        target = destination / path.relative_to(project)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        seen.add(path)

        if path.suffix.casefold() in {".sxsch", ".sxcmp"}:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            components, auxiliary = _extract_native_dependencies(path, text)
            for comp_ref in components:
                dep = Path(comp_ref)
                if dep.is_absolute():
                    raise ValueError(f"Staged native modules must use project-relative component paths: {comp_ref}")
                resolved = (path.parent / dep).resolve()
                if not resolved.is_relative_to(project):
                    raise ValueError(f"Native component escapes project root: {comp_ref}")
                pending.append(resolved)
            for aux_ref in auxiliary:
                dep = Path(aux_ref)
                if dep.is_absolute():
                    raise ValueError(f"Staged native auxiliary file must be project-relative: {aux_ref}")
                resolved = (path.parent / dep).resolve()
                if not resolved.is_relative_to(project):
                    raise ValueError(f"Native auxiliary dependency escapes project root: {aux_ref}")
                if resolved.is_file():
                    pending.append(resolved)

    return destination / source.relative_to(project)


def _infer_analysis(group: str) -> str:
    low = str(group).casefold()
    if low.startswith("simplis_ac") or "_ac" in low:
        return "ac"
    if low.startswith("simplis_pop") or "_pop" in low:
        return "pop"
    return "tran"


def _simulation_info_matches_current_run(
    status_values: Mapping[str, Any],
    *,
    schematic: Path,
    run_root: Path,
    run_started_at: float,
) -> dict[str, Any]:
    """Tie GetSimulationInfo paths and analysis text to this isolated run."""

    normalized = {str(key).casefold(): value for key, value in status_values.items()}
    raw_path = str(normalized.get("simulation_info.netlist_path", "")).strip()
    raw_analysis = str(normalized.get("simulation_info.analysis", "")).strip()
    errors: list[dict[str, Any]] = []
    path: Path | None = None
    if not raw_path or raw_path.casefold() in {"none", "<none>"}:
        errors.append({"code": "simulation_info_netlist_missing"})
    else:
        path = Path(raw_path)
        try:
            path = path.resolve()
            st = path.stat()
        except OSError:
            errors.append({"code": "simulation_info_netlist_unreadable", "path": raw_path})
        else:
            if not path.is_relative_to(run_root.resolve()):
                errors.append({"code": "simulation_info_netlist_outside_run", "path": str(path)})
            if st.st_mtime < float(run_started_at) - 1.0:
                errors.append({"code": "simulation_info_netlist_stale", "path": str(path)})
            if path.stem.casefold() != schematic.stem.casefold():
                errors.append(
                    {
                        "code": "simulation_info_schematic_mismatch",
                        "expected": schematic.stem,
                        "actual": path.stem,
                    }
                )
    if not raw_analysis or raw_analysis.casefold() in {"none", "<none>"}:
        errors.append({"code": "simulation_info_analysis_missing"})
    return {
        "matched": not errors,
        "netlist_path": str(path) if path else None,
        "analysis": raw_analysis or None,
        "errors": errors,
    }


def _estimate_native_waveform_bytes(
    schematic: Path,
    group_vectors: Mapping[str, Sequence[str]],
    *,
    skip_show_export: bool,
    multiplier: int = 1,
) -> dict[str, Any]:
    if skip_show_export:
        return {"psp_npt": None, "exported_vectors": 0, "estimated_bytes": 0, "estimated_mb": 0.0}
    text = schematic.read_text(encoding="utf-8-sig", errors="replace")
    m = _PSP_NPT_RE.search(text)
    psp_npt: int | None = None
    if m:
        raw_val = m.group(1)
        try:
            psp_npt = int(round(parse_quantity(raw_val).value))
        except Exception:
            psp_npt = int(round(float(raw_val)))
    total_vectors = sum(len(v) for v in group_vectors.values())
    if psp_npt is None or total_vectors == 0:
        return {
            "psp_npt": psp_npt,
            "exported_vectors": total_vectors,
            "estimated_bytes": 0,
            "estimated_mb": 0.0,
        }
    # Each Show file contains 2 columns (axis + value) per exported vector
    est = estimate_waveform_bytes(points=max(0, psp_npt) * max(1, multiplier), columns=total_vectors * 2)
    return {
        "psp_npt": psp_npt,
        "exported_vectors": total_vectors,
        "estimated_bytes": est["estimated_bytes"],
        "estimated_mb": est["estimated_mb"],
    }


def _apply_param_overrides(
    staged_schematic: Path,
    param_overrides: Mapping[str, str],
    *,
    patcher: Callable[[Path, Mapping[str, str]], Any] | None = None,
) -> Any:
    """Apply parameter overrides via injected patcher or lazy schematic_dom.patch_parameters."""

    if patcher is not None:
        return patcher(staged_schematic, param_overrides)
    try:
        from .schematic_dom import patch_parameters  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "param_overrides requires simplis_v4.schematic_dom.patch_parameters (or an explicit patcher callable)"
        ) from exc
    return patch_parameters(staged_schematic, param_overrides)


def _normalize_group_vectors(
    group_vectors: Mapping[str, Sequence[str]] | None,
    vectors: Sequence[str] | None,
    group: str,
) -> dict[str, list[str]]:
    if group_vectors is not None:
        return {str(g): [str(v) for v in vs] for g, vs in group_vectors.items()}
    if vectors is not None:
        return {str(group): [str(v) for v in vectors]}
    return {}


def run_native(
    schematic: str | Path,
    out: str | Path,
    *,
    runtime: Mapping[str, Any] | None = None,
    group_vectors: Mapping[str, Sequence[str]] | None = None,
    vectors: Sequence[str] | None = None,
    group: str = "simplis_tran1",
    scalar_expressions: Mapping[str, Mapping[str, str]] | None = None,
    skip_show_export: bool = False,
    param_overrides: Mapping[str, str] | None = None,
    project_root: str | Path | None = None,
    kind: str = "candidate",
    timeout: float = 120.0,
    max_raw_mb: float | None = None,
    patcher: Callable[[Path, Mapping[str, str]], Any] | None = None,
) -> dict[str, Any]:
    """Run a native .sxsch in SIMetrix/SIMPLIS 8.40 with multi-group export and diagnostics."""

    source = Path(schematic).resolve()
    if source.suffix.casefold() != ".sxsch":
        raise ValueError("The native authoritative source must be a .sxsch")
    gv = _normalize_group_vectors(group_vectors, vectors, group)
    if not gv and not scalar_expressions:
        raise ValueError("Specify group_vectors (or vectors) and/or scalar_expressions")

    # Pre-run size budget check BEFORE creating run dir or launching SIMetrix
    wf_est = _estimate_native_waveform_bytes(source, gv, skip_show_export=skip_show_export)
    budget = check_budget(wf_est["estimated_bytes"], max_raw_mb)
    if budget["exceeded"]:
        raise ValueError(
            f"Estimated native Show export size ({budget['estimated_mb']:.2f} MB) exceeds "
            f"max_raw_mb budget ({budget['max_raw_mb']:.2f} MB); enable skip_show_export or reduce PSP_NPT"
        )

    root = fresh_directory(Path(out))
    result: dict[str, Any] = {
        "completed": False,
        "behavior_validated": False,
        "workflow": "native",
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "waveform_estimate": wf_est,
        "budget": budget,
        "skip_show_export": bool(skip_show_export),
        "source": {
            "kind": "native",
            "authoritative": [str(source)],
            "snapshots": "execution/source",
            "generated_outputs": "netlists and waveforms; edit original .sxsch and rerun",
        },
    }

    try:
        work = root / "execution"
        proj_root = Path(project_root or source.parent).resolve()
        staged = snapshot_native(source, proj_root, work / "source")
        result["source"]["staged_schematic"] = staged.relative_to(root).as_posix()

        if param_overrides:
            patch_info = _apply_param_overrides(staged, param_overrides, patcher=patcher)
            result["param_overrides"] = dict(param_overrides)
            if patch_info is not None:
                result["patch_result"] = patch_info

        active = resolve_runtime(runtime, project_dir=source.parent)
        result["runtime"] = active
        if not active.get("watchdog_ready"):
            raise ValueError(active.get("errors") or active.get("warnings") or "Runtime not watchdog-ready")

        status_path = work / "native-status.txt"
        log_path = work / "native.log"
        vector_dir = work / "vectors"
        vector_dir.mkdir(parents=True, exist_ok=True)
        metrics_file = (work / "scalar-metrics.txt") if scalar_expressions else None

        script = work / "native-run.sxscr"
        script.write_text(
            build_simulation_script(
                schematic=staged,
                status_file=status_path,
                message_log=log_path,
                required_vectors=gv,
                vector_dir=vector_dir,
                scalar_expressions=scalar_expressions,
                metrics_file=metrics_file,
                skip_show_export=skip_show_export,
            ),
            encoding="utf-8",
        )

        begun = time.time()
        process = run_script_with_watchdog(
            simetrix_exe=Path(active["executable"]),
            script=script,
            status_file=status_path,
            work_dir=work,
            message_log=log_path,
            job_id=root.name,
            config=WatchdogConfig(hard_timeout=timeout),
            assess_completion=False,
        )
        result["execution"] = process

        if process["ok"]:
            state = process["status_values"]
            contracts = {
                grp: {"analysis": _infer_analysis(grp), "vectors": vecs}
                for grp, vecs in gv.items()
            }
            if scalar_expressions:
                for grp in scalar_expressions:
                    contracts.setdefault(grp, {"analysis": _infer_analysis(grp), "vectors": []})

            groups_check = validate_group_evidence(state, contracts)
            info = _simulation_info_matches_current_run(
                state, schematic=staged, run_root=work, run_started_at=begun
            )
            exports: list[dict[str, Any]] = []
            if not skip_show_export:
                for grp, vecs in gv.items():
                    analysis = _infer_analysis(grp)
                    for vector in vecs:
                        vpath = vector_dir / f"{_group_slug(grp)}_{_vector_slug(vector)}.txt"
                        if not vpath.is_file():
                            result.setdefault("errors", []).append(
                                {
                                    "code": "native_vector_not_exported",
                                    "group": grp,
                                    "vector": vector,
                                    "length": state.get(f"group.{grp}.vector.{_vector_slug(vector)}.length"),
                                    "message": "Check group, .PRINT and PSP_NPT for POP/time-domain data",
                                }
                            )
                            exports.append(
                                {
                                    "group": grp,
                                    "file": vpath.relative_to(root).as_posix(),
                                    "vector": vector,
                                    "samples": 0,
                                    "finite": False,
                                    "monotonic": False,
                                    "fresh": False,
                                    "axis_valid": False,
                                }
                            )
                            continue
                        data = summarize_show_file(vpath)
                        axis_ok = (
                            (data["x_name"].casefold() in {"freq", "frequency"} and data["x_positive"])
                            if analysis == "ac"
                            else data["x_name"].casefold() == "time"
                        )
                        exports.append(
                            {
                                "group": grp,
                                "file": vpath.relative_to(root).as_posix(),
                                "vector": vector,
                                "samples": data["samples"],
                                "finite": data["finite"],
                                "analysis": analysis,
                                "x_name": data["x_name"],
                                "axis_valid": axis_ok,
                                "monotonic": data["monotonic"],
                                "fresh": vpath.stat().st_mtime >= begun - 1.0,
                            }
                        )

            scalar_results = parse_scalar_metrics_file(metrics_file) if metrics_file is not None else {}
            if scalar_expressions:
                result["scalar_metrics"] = scalar_results

            result.update(group_evidence=groups_check, simulation_info_evidence=info, vectors=exports)

            netlist = staged.parent / "SIMPLIS_Data" / (staged.stem + ".net")
            current_netlist = netlist.is_file() and netlist.stat().st_mtime >= begun - 1.0
            if current_netlist:
                with netlist.open(encoding="utf-8", errors="replace") as stream:
                    header = stream.readline().strip().replace("\\", "/")
                current_netlist = header == "* " + staged.as_posix()

            if skip_show_export:
                vectors_ok = groups_check["valid"] and (
                    bool(scalar_results) if scalar_expressions else True
                )
            else:
                vectors_ok = (
                    groups_check["valid"]
                    and bool(exports)
                    and all(
                        v["samples"] and v["finite"] and v["monotonic"] and v["fresh"] and v["axis_valid"]
                        for v in exports
                    )
                )

            evidence = {
                "watchdog_progress_observed": any(t.get("progressed") for t in process.get("timeline", [])),
                "stage_tokens_complete": all(
                    state.get(k) == "true"
                    for k in (
                        "simulation_started",
                        "simulation_returned",
                        "errors_collected",
                        "vector_export_done",
                        "completion_token",
                    )
                ),
                "vectors_fresh_complete": vectors_ok,
            }
            trust = assess_simulation_status(
                state,
                warning_allowlist=[],
                recent_error_files=process.get("recent_error_files", []),
                completion_evidence=evidence,
            )
            result.update(execution_trust=trust, current_native_netlist=current_netlist)
            result["completed"] = bool(trust["trusted"] and current_netlist)

        result["diagnostics"] = diagnose_run(work)
    except Exception as exc:
        result["error"] = repr(exc)
        if (root / "execution").exists():
            result["diagnostics"] = diagnose_run(root / "execution")
        raise
    finally:
        finish_run(root, result, kind=kind)
    return result


def run_native_sweep(
    schematic: str | Path,
    out_root: str | Path,
    cases: Sequence[Mapping[str, Any]],
    *,
    runtime: Mapping[str, Any] | None = None,
    group_vectors: Mapping[str, Sequence[str]] | None = None,
    scalar_expressions: Mapping[str, Mapping[str, str]] | None = None,
    skip_show_export: bool = False,
    project_root: str | Path | None = None,
    kind: str = "candidate",
    timeout: float = 300.0,
    max_raw_mb: float | None = None,
    patcher: Callable[[Path, Mapping[str, str]], Any] | None = None,
    use_dom_patch: bool = False,
) -> dict[str, Any]:
    """Execute a multi-case parameter sweep inside a single SIMetrix 8.40 GUI session."""

    if not cases:
        raise ValueError("run_native_sweep requires at least one sweep case")
    source = Path(schematic).resolve()
    if source.suffix.casefold() != ".sxsch":
        raise ValueError("The native authoritative source must be a .sxsch")
    gv = _normalize_group_vectors(group_vectors, None, "simplis_tran1")
    if not gv and not scalar_expressions:
        raise ValueError("Specify group_vectors and/or scalar_expressions for sweep")

    wf_est = _estimate_native_waveform_bytes(
        source, gv, skip_show_export=skip_show_export, multiplier=len(cases)
    )
    budget = check_budget(wf_est["estimated_bytes"], max_raw_mb)
    if budget["exceeded"]:
        raise ValueError(
            f"Estimated sweep Show export size ({budget['estimated_mb']:.2f} MB) exceeds "
            f"max_raw_mb budget ({budget['max_raw_mb']:.2f} MB)"
        )

    root = fresh_directory(Path(out_root))
    result: dict[str, Any] = {
        "workflow": "native_sweep",
        "completed": False,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "case_count": len(cases),
        "waveform_estimate": wf_est,
        "budget": budget,
        "skip_show_export": bool(skip_show_export),
        "source": {
            "kind": "native",
            "authoritative": [str(source)],
        },
        "cases": [],
    }

    try:
        work = root / "execution"
        proj_root = Path(project_root or source.parent).resolve()
        cases_root = work / "cases"
        cases_root.mkdir(parents=True, exist_ok=True)

        base_staged = snapshot_native(source, proj_root, work / "source")
        result["source"]["staged_schematic"] = base_staged.relative_to(root).as_posix()

        script_cases: list[dict[str, Any]] = []
        for idx, raw_case in enumerate(cases):
            cid = str(raw_case.get("case_id") or f"case_{idx:03d}")
            case_dir = cases_root / cid
            (case_dir / "vectors").mkdir(parents=True, exist_ok=True)
            params = dict(raw_case.get("params") or {})
            entry: dict[str, Any] = {"case_id": cid}
            if use_dom_patch or patcher is not None:
                case_staged = snapshot_native(source, proj_root, case_dir / "source")
                if params:
                    _apply_param_overrides(case_staged, params, patcher=patcher)
                entry["schematic"] = case_staged
            else:
                entry["params"] = params
            script_cases.append(entry)

        active = resolve_runtime(runtime, project_dir=source.parent)
        result["runtime"] = active
        if not active.get("watchdog_ready"):
            raise ValueError(active.get("errors") or active.get("warnings") or "Runtime not watchdog-ready")

        status_path = work / "sweep-status.txt"
        log_path = work / "native.log"
        script = work / "native-sweep.sxscr"
        script.write_text(
            build_single_session_sweep_script(
                schematic=base_staged,
                cases=script_cases,
                status_file=status_path,
                message_log=log_path,
                required_vectors=gv,
                scalar_expressions=scalar_expressions,
                skip_show_export=skip_show_export,
                out_root=cases_root,
            ),
            encoding="utf-8",
        )

        process = run_script_with_watchdog(
            simetrix_exe=Path(active["executable"]),
            script=script,
            status_file=status_path,
            work_dir=work,
            message_log=log_path,
            job_id=root.name,
            config=WatchdogConfig(hard_timeout=timeout),
            assess_completion=False,
        )
        result["execution"] = process

        state = process.get("status_values", {})
        case_summaries: list[dict[str, Any]] = []
        for sc in script_cases:
            cid = sc["case_id"]
            prefix = f"case.{cid}."
            c_dir = cases_root / cid
            c_exit_raw = state.get(prefix + "simplis_exit_code")
            try:
                c_exit = int(str(c_exit_raw).strip()) if c_exit_raw is not None else -1
            except ValueError:
                c_exit = -1
            c_done = str(state.get(prefix + "done", "")).casefold() == "true"
            c_has_err = str(state.get(prefix + "simulation_has_errors", "")).casefold() in {"1", "true", "yes"}
            c_scalars = parse_scalar_metrics_file(c_dir / "scalar-metrics.txt") if scalar_expressions else {}
            c_vectors: list[dict[str, Any]] = []
            if not skip_show_export:
                for grp, vecs in gv.items():
                    for vec in vecs:
                        vpath = c_dir / "vectors" / f"{_group_slug(grp)}_{_vector_slug(vec)}.txt"
                        if vpath.is_file():
                            info = summarize_show_file(vpath)
                            c_vectors.append(
                                {
                                    "group": grp,
                                    "vector": vec,
                                    "file": vpath.relative_to(root).as_posix(),
                                    "samples": info["samples"],
                                    "finite": info["finite"],
                                    "monotonic": info["monotonic"],
                                }
                            )
            c_ok = bool(c_done and c_exit == 0 and not c_has_err)
            case_summaries.append(
                {
                    "case_id": cid,
                    "completed": c_ok,
                    "exit_code": c_exit,
                    "simulator_status": state.get(prefix + "simulator_status"),
                    "scalar_metrics": c_scalars,
                    "vectors": c_vectors,
                }
            )

        result["cases"] = case_summaries
        result["completed"] = bool(
            process.get("ok") and case_summaries and all(c["completed"] for c in case_summaries)
        )
        result["diagnostics"] = diagnose_run(work)
    except Exception as exc:
        result["error"] = repr(exc)
        if (root / "execution").exists():
            result["diagnostics"] = diagnose_run(root / "execution")
        raise
    finally:
        finish_run(root, result, kind=kind)
    return result
