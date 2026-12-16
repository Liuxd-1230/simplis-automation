"""One opt-in acceptance path for the repository ACOT example, not a circuit sign-off."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from .errors import SimplisError
from .execution import _vector_slug
from .io import sha256_file, write_json
from .measurements import analyze_bode, bode_summary, measure_t2
from .native_runner import run_native
from .run_storage import fresh_directory
from .runtime import resolve_runtime

_ROOT = Path(__file__).resolve().parents[2]
_SOURCE = _ROOT / "examples/native/acot_buck/buck_pop_ac.sxsch"
_FIXTURE = _ROOT / "tests/fixtures/pop_ac/native_buck.f2"
_POP = ("#VOUT", "XBUCK.IPRB_L#P")
_AC = ("XBUCK.XSENSE.#FB_DIV", "XBUCK.XSENSE.#FB")
_GROUPS = {"simplis_pop1": _POP, "simplis_ac1": _AC}


def _check_scan(bode: dict[str, Any], *, live: bool) -> None:
    # Different sources and deliberately disjoint tolerances. The old .f2 is
    # useful parser evidence, but cannot stand in for today's native schematic.
    fc, pm, gm = (172_684, 81.11, 18.86) if live else (179_828, 87.61, 18.636)
    bounds = {
        "point_count": (186, 0), "freq_start_hz": (1_000, .01), "freq_end_hz": (5e6, 1),
        "fc_hz": (fc, 3_000 if live else 5), "pm_deg": (pm, 2 if live else .02),
        "gm_db": (gm, 1 if live else .01),
    }
    for key, (target, tolerance) in bounds.items():
        value = bode.get(key)
        if value is None or not math.isfinite(value) or abs(value - target) > tolerance:
            raise ValueError(f"Unexpected {key}={value}; expected {target} +/- {tolerance}. "
                             "Check the source revision, feedback vectors and injection sign.")
    if len(bode["gain_crossings"]) != 1 or bode["gain_crossings"][0]["direction"] != "falling":
        raise ValueError("Expected one bracketed, falling unity crossing; inspect all contacts.")


def _live_metrics(run: Path, result: dict[str, Any]) -> dict[str, Any]:
    process = result.get("execution", {})
    if not result.get("completed"):
        if process.get("classification") == "unrelated_instance_present":
            raise ValueError("A SIMetrix session is already open. Save and close it yourself before retrying.")
        advice = result.get("diagnostics", {}).get("next_step") or "Inspect run.json and execution/native.log."
        raise ValueError(f"Native run failed ({process.get('classification', 'unknown')}). {advice}")
    if not (result.get("current_native_netlist") and result.get("execution_trust", {}).get("trusted")
            and result.get("group_evidence", {}).get("valid") and result.get("diagnostics", {}).get("ok")):
        raise ValueError("Untrusted netlist, data groups or solver diagnostics. Inspect run.json.")
    state = process["status_values"]
    for token in ("simulation_started", "simulation_returned", "errors_collected",
                  "vector_export_done", "completion_token"):
        if str(state.get(token, "")).casefold() != "true":
            raise ValueError(f"Missing stage {token}; inspect execution/native-status.txt.")
    # 8.40 may return a false/empty GetSimulationInfo result. Require the
    # independent staged netlist + group evidence above; reject explicit conflicts.
    info = result.get("simulation_info_evidence", {})
    raw_path = str(state.get("simulation_info.netlist_path", "")).strip().casefold()
    if raw_path not in {"", "false", "0", "none", "<none>"} and not info.get("matched"):
        raise ValueError("GetSimulationInfo conflicts with this run. Inspect simulation_info_evidence.")

    files: dict[str, Path] = {}
    for group, vectors in _GROUPS.items():
        for name in vectors:
            slug = _vector_slug(name)
            rows = [r for r in result["vectors"] if r["group"] == group and r["vector"] == name]
            if len(rows) != 1 or not all(rows[0].get(k) for k in ("fresh", "finite", "axis_valid", "monotonic")):
                raise ValueError(f"Missing, stale or invalid vector: {group}/{name}")
            key = f"group.{group}.vector.{slug}.length"
            if rows[0]["samples"] < 2 or float(state.get(key, -1)) != rows[0]["samples"]:
                raise ValueError(f"Incomplete export: check {key} against the Show file.")
            file = (run / rows[0]["file"]).resolve()
            expected = run / "execution/vectors" / f"{group}_{slug}.txt"
            if file != expected:
                raise ValueError(f"Wrong vector path for {name}")
            with file.open(encoding="utf-8") as fh:
                if fh.readline().casefold().split()[1:] != [slug]:
                    raise ValueError(f"Wrong Show vector header for {name}")
            files[name] = file
    pop = [measure_t2(files[name]) for name in _POP]
    if any(pop[0][k] != pop[1][k] for k in ("points", "start", "end")):
        raise ValueError("POP voltage and current do not cover the same time window.")
    voltage, current = [next(iter(data["metrics"].values()))["time_mean"] for data in pop]
    if not (1.18 <= voltage <= 1.23 and 4.9 <= current <= 5.1):
        raise ValueError(f"Unexpected time-weighted POP: {voltage:g} V, {current:g} A. Check bias and load.")
    bode = analyze_bode((files[_AC[0]], files[_AC[1]]), negate=True)
    _check_scan(bode, live=True)
    return {
        "bode": bode_summary(bode),
        "pop": {"vout_mean_v": voltage, "inductor_mean_a": current, "points": pop[0]["points"]},
        "vectors": {name: path.relative_to(run.parent).as_posix() for name, path in files.items()},
    }


def run_acot(out: str | Path, *, live: bool, negative_control: bool = False,
             install: str | None = None) -> dict[str, Any]:
    """Run the offline .f2 replay OR isolated 8.40 GUI acceptance with optional failure control."""
    if not live and (negative_control or install):
        raise ValueError("--negative-control and --install require --live")
    target = Path(out).resolve()
    if target.is_relative_to(_SOURCE.parent) or target.is_relative_to(_FIXTURE.parent):
        raise ValueError("Choose a fresh output directory outside the source and fixture directories.")
    root = fresh_directory(target)
    report: dict[str, Any] = {
        "mode": "live_acot_pop_ac" if live else "offline_fixture_replay",
        "ok": False, "native_accepted": False,
        "report": str(root / "acceptance.json"),
        "scope": "L0 precharged POP+AC, not cold start or hardware stability" if live else
                 "Archived .f2 parser regression only; no simulation or schematic validation",
    }
    originals: dict[Path, str] = {}
    try:
        if not live:
            report["fixture"] = _FIXTURE.relative_to(_ROOT).as_posix()
            data = analyze_bode(_FIXTURE, num=f"V({_AC[0]})", den=f"V({_AC[1]})", negate=True)
            report["bode"] = bode_summary(data)
            _check_scan(data, live=False)
        else:
            rt = resolve_runtime(install=install, project_dir=_SOURCE.parent)
            if not rt["watchdog_ready"]:
                issues = rt["errors"] + rt["warnings"]
                raise ValueError("Requires Windows SIMetrix/SIMPLIS 8.40 and SxCommand. "
                                 "Run doctor --format text, then pass --install <root>. "
                                 + "; ".join(i["code"] for i in issues))
            report["runtime_versions"] = rt.get("version_evidence")
            originals = {p: sha256_file(p) for p in [_SOURCE, *sorted(_SOURCE.parent.glob("*.sxcmp"))]}
            report["source_sha256"] = {p.name: digest for p, digest in originals.items()}
            if negative_control:
                report["control_record"] = "trigger-50v/run.json"
                control = run_native(_SOURCE, root / "trigger-50v", runtime=rt, group_vectors=_GROUPS,
                                     param_overrides={"XBUCK.XPOP.VREF": "50"})
                diagnostics = control.get("diagnostics", {})
                ids = diagnostics.get("error_ids", [])
                changes = control.get("patch_result", {}).get("changes", [])
                report["control"] = {"ids": ids, "cause": diagnostics.get("primary_error_code"),
                                     "next_step": diagnostics.get("next_step")}
                if (control["completed"] or not {"5020", "5039"}.issubset(ids)
                        or diagnostics.get("primary_error_code") != "POP_TRIGGER_TIMEOUT"
                        or len(changes) != 1 or changes[0]["old_value"] != "2.5"
                        or changes[0]["new_value"] != "50"):
                    raise ValueError("Expected an isolated 2.5→50 V trigger failure with 5020 and 5039. "
                                     "Inspect trigger-50v/run.json before retrying.")
            report["run_record"] = "baseline/run.json"
            result = run_native(_SOURCE, root / "baseline", runtime=rt, group_vectors=_GROUPS)
            report.update(_live_metrics(root / "baseline", result))
        report["ok"] = True
    except (SimplisError, OSError, ValueError, RuntimeError) as exc:
        report["error"] = str(exc)
    finally:
        if originals:
            report["source_unchanged"] = all(p.is_file() and sha256_file(p) == h for p, h in originals.items())
            if not report["source_unchanged"]:
                report.update(ok=False, error="Source changed during acceptance. Inspect the source hashes.")
        report["native_accepted"] = bool(live and report["ok"])
        write_json(root / "acceptance.json", report)
    return report
