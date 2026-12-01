"""Fail-closed SIMetrix 8.40 execution evidence, scalar metrics, and sweep script primitives.

The production runner and unit-test doubles share these pure functions. A
SIMPLIS process exit, an existing vector file, or a non-empty schematic is not
treated as completion without the ordered stage tokens and simulator evidence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import re
from typing import Any, Iterable, Mapping, Sequence


JOB_STAGES = (
    "launched",
    "script_started",
    "simulation_started",
    "running",
    "simulation_returned",
    "errors_collected",
    "vectors_exported",
    "validated",
    "complete",
)

FAILED_SIMULATOR_STATES = {"convergencefail", "simerrors", "netlisterrors"}
SUCCESS_SIMULATOR_STATES = {"complete", "warnings"}
COMPLETION_CAPABILITIES = {"actual_task_evidence", "explicit_status", "unavailable"}
NONE_AFTER_RETURN_REQUIREMENTS = (
    "watchdog_progress_observed",
    "stage_tokens_complete",
    "vectors_fresh_complete",
)

_SAFE_CASE_ID = re.compile(r"^[A-Za-z0-9_.-]+$")
_SAFE_METRIC_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
_SAFE_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def _diagnostic(code: str, message: str, **details: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"code": code, "message": message}
    if details:
        item["details"] = details
    return item


def _truthy(value: Any) -> bool:
    return str(value).strip().casefold() in {"1", "true", "yes", "ok", "passed"}


def _as_messages(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text or text.casefold() in {"empty", "none", "[]", "<none>"}:
            return []
        return [line.strip() for line in text.splitlines() if line.strip()]
    if isinstance(value, Iterable):
        return [
            str(item).strip()
            for item in value
            if str(item).strip() and str(item).strip().casefold() not in {"empty", "none", "[]", "<none>"}
        ]
    return [str(value)]


@dataclass
class JobStateMachine:
    job_id: str
    events: list[dict[str, Any]] = field(default_factory=list)

    def advance(self, stage: str, *, at: float, evidence: Mapping[str, Any] | None = None) -> None:
        if stage not in JOB_STAGES:
            raise ValueError(f"Unknown job stage: {stage}")
        expected_index = len(self.events)
        if expected_index >= len(JOB_STAGES) or JOB_STAGES[expected_index] != stage:
            expected = JOB_STAGES[expected_index] if expected_index < len(JOB_STAGES) else None
            raise ValueError(f"Out-of-order stage {stage!r}; expected {expected!r}")
        event: dict[str, Any] = {"job_id": self.job_id, "stage": stage, "at": float(at)}
        if evidence:
            event["evidence"] = dict(evidence)
        self.events.append(event)

    @property
    def complete(self) -> bool:
        return len(self.events) == len(JOB_STAGES) and self.events[-1]["stage"] == "complete"

    def as_dict(self) -> dict[str, Any]:
        return {"job_id": self.job_id, "complete": self.complete, "events": list(self.events)}


def assess_simulation_status(
    status_values: Mapping[str, Any],
    *,
    warning_allowlist: Iterable[str],
    recent_error_files: Iterable[str],
    completion_capability: str = "actual_task_evidence",
    completion_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Decide whether vectors from a run are eligible for scoring."""

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if not _truthy(status_values.get("completion_token")):
        errors.append(_diagnostic("completion_token_missing", "Simulation did not write its completion token"))
    try:
        exit_code = int(str(status_values.get("simplis_exit_code", "-1")).strip())
    except ValueError:
        exit_code = -1
    if exit_code != 0:
        errors.append(_diagnostic("simplis_exit_nonzero", "GetSIMPLISExitCode reported failure", exit_code=exit_code))
    if _truthy(status_values.get("simulation_has_errors")):
        errors.append(_diagnostic("simulation_reported_errors", "SimulationHasErrors reported a failure"))

    simulator_status = str(status_values.get("simulator_status", "None")).strip()
    normalized_status = simulator_status.casefold()
    capability = str(completion_capability).strip().casefold()
    if capability not in COMPLETION_CAPABILITIES:
        errors.append(
            _diagnostic(
                "completion_capability_invalid",
                "Runtime completion capability is not recognized",
                capability=completion_capability,
            )
        )
    if normalized_status in FAILED_SIMULATOR_STATES:
        errors.append(_diagnostic("simulator_status_failed", "GetSimulatorStatus reported failure", status=simulator_status))
    elif normalized_status == "none" and capability == "actual_task_evidence":
        evidence = dict(completion_evidence or {})
        missing_evidence = [name for name in NONE_AFTER_RETURN_REQUIREMENTS if not _truthy(evidence.get(name))]
        if missing_evidence:
            errors.append(
                _diagnostic(
                    "none_after_return_evidence_incomplete",
                    "None-after-return lacks the independent evidence required for trusted completion",
                    missing=missing_evidence,
                )
            )
        else:
            warnings.append(
                _diagnostic(
                    "actual_task_evidence",
                    "The real task permits None only after complete watchdog, provenance and vector evidence",
                )
            )
    elif normalized_status not in SUCCESS_SIMULATOR_STATES:
        errors.append(
            _diagnostic("simulator_status_incomplete", "Simulator status is not a completed state", status=simulator_status)
        )

    simulation_errors = _as_messages(status_values.get("simulation_errors"))
    if simulation_errors and not any(item["code"] == "simulation_reported_errors" for item in errors):
        errors.append(_diagnostic("simulation_reported_errors", "GetSimulationErrors returned messages", messages=simulation_errors))

    error_files = [str(item) for item in recent_error_files]
    if error_files:
        errors.append(_diagnostic("simulator_error_files", "SIMPLIS produced error artifacts", files=error_files))

    allowlist = {str(item).strip() for item in warning_allowlist}
    reported_warnings = _as_messages(status_values.get("simulation_warnings"))
    unknown_warnings = [item for item in reported_warnings if item not in allowlist]
    if normalized_status == "warnings" and not reported_warnings:
        unknown_warnings.append("<warnings status without captured warning text>")
    if unknown_warnings:
        errors.append(
            _diagnostic(
                "unapproved_simulation_warning",
                "Simulation produced warning(s) that are not allowlisted",
                warnings=unknown_warnings,
            )
        )
    elif reported_warnings:
        warnings.append(
            _diagnostic(
                "allowlisted_simulation_warning",
                "Simulation produced approved benign warning(s)",
                warnings=reported_warnings,
            )
        )

    if not _truthy(status_values.get("vector_export_done")):
        errors.append(_diagnostic("vector_export_incomplete", "Vector export did not complete"))
    trusted = not errors
    return {
        "trusted": trusted,
        "classification": "trusted" if trusted else "diagnostic_only",
        "errors": errors,
        "warnings": warnings,
        "simulator_status": simulator_status,
        "completion_capability": capability,
        "completion_evidence": dict(completion_evidence or {}),
        "simulation_errors": simulation_errors,
    }


def validate_group_evidence(
    status_values: Mapping[str, Any],
    contracts: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Reject stale/wrong groups using cross-version, actual-vector evidence."""

    errors: list[dict[str, Any]] = []
    normalized = {str(key).casefold(): value for key, value in status_values.items()}
    groups_text = str(normalized.get("groups", ""))
    for group, contract in contracts.items():
        prefix = f"group.{group}.".casefold()
        vectors_text = str(normalized.get(prefix + "vectors", ""))
        analysis_text = str(normalized.get(prefix + "analysis", ""))
        expected_analysis = str(contract.get("analysis", ""))
        selected = str(normalized.get(prefix + "selected", "")).casefold() in {"1", "true", "yes"}
        if group.casefold() not in groups_text.casefold() or not selected:
            errors.append(_diagnostic("group_selection_missing", "Requested data group was not present and selected", group=group))
        if analysis_text and expected_analysis and expected_analysis.casefold() not in analysis_text.casefold():
            errors.append(
                _diagnostic(
                    "group_analysis_mismatch",
                    "Data group has the wrong analysis type",
                    group=group,
                    expected=expected_analysis,
                    actual=analysis_text,
                )
            )
        for vector in contract.get("vectors", []):
            length_text = str(normalized.get(prefix + f"vector.{_vector_slug(str(vector))}.length", ""))
            try:
                has_vector = int(float(length_text)) > 0
            except (TypeError, ValueError):
                has_vector = str(vector).casefold() in vectors_text.casefold()
            if not has_vector:
                errors.append(
                    _diagnostic(
                        "group_vector_missing",
                        "Required vector is absent from the current data group",
                        group=group,
                        vector=vector,
                    )
                )
    return {"valid": not errors, "errors": errors}


def classify_watchdog(
    *,
    started_at: float,
    now: float,
    last_progress_at: float,
    process_alive: bool,
    simulator_status: str,
    dialog: Mapping[str, Any] | None,
    stall_timeout: float,
    hard_timeout: float,
) -> dict[str, Any]:
    elapsed = max(0.0, float(now) - float(started_at))
    idle = max(0.0, float(now) - float(last_progress_at))
    normalized = str(simulator_status).strip().casefold()
    dialog_text = " ".join(str(dialog.get(key, "")) for key in ("title", "text") if dialog) if dialog else ""
    dialog_title = str(dialog.get("title", "")).strip().casefold() if dialog else ""
    modal_error = bool(
        dialog
        and any(
            token in dialog_text.casefold()
            for token in ("error", "fatal", "convergence fail", "failed to converge", "netlist failed", "simulation failed")
        )
    )
    modal_dialog = bool(
        dialog
        and (
            _truthy(dialog.get("is_modal"))
            or dialog_title in {"save schematic", "save schematic?"}
        )
    )
    if not process_alive:
        classification = "process_dead"
    elif modal_error:
        classification = "modal_error_blocked"
    elif modal_dialog:
        classification = "modal_dialog_blocked"
    elif normalized in FAILED_SIMULATOR_STATES:
        classification = "simulation_error_blocked"
    elif elapsed >= hard_timeout:
        classification = "hard_timeout"
    elif normalized == "inprogress" and idle >= stall_timeout:
        classification = "stalled_in_progress"
    elif normalized in {"unavailable", "none", ""} and idle >= stall_timeout:
        classification = "stalled_unresponsive"
    else:
        classification = "running"
    return {"classification": classification, "elapsed": elapsed, "idle": idle, "terminal": classification != "running"}


def _quote_path(path: Path) -> str:
    text = str(Path(path).resolve())
    if any(char in text for char in ('"', "\n", "\r")):
        raise ValueError("SIMetrix path contains unsupported characters")
    return f'"{text}"'


def _quote_string(path: Path) -> str:
    text = str(Path(path).resolve())
    if any(char in text for char in ("'", "\n", "\r")):
        raise ValueError("SIMetrix string contains unsupported characters")
    return f"'{text}'"


_PLAIN_VECTOR = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def _vector_expr(name: str) -> str:
    if _PLAIN_VECTOR.fullmatch(name):
        return name
    if any(character in name for character in ("'", "\r", "\n")):
        raise ValueError("Vector name contains unsupported characters")
    return f"Vec('{name}')"


def _vector_slug(name: str) -> str:
    label = name[1:] if name.startswith("#") else name
    label = re.sub(r"[^A-Za-z0-9_]+", "_", label).strip("_").lower() or "vector"
    return f"n{label}" if label[0].isdigit() else label


def _group_slug(group: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "_", str(group)).strip("_").lower() or "group"


def _validate_scalar_expression(metric_name: str, expr: str) -> tuple[str, str]:
    name = str(metric_name).strip()
    body = str(expr).strip()
    if not name or not _SAFE_METRIC_NAME.fullmatch(name):
        raise ValueError(f"Invalid scalar metric name: {metric_name!r}")
    if not body or any(c in body for c in ("\r", "\n")):
        raise ValueError(f"Scalar expression for {name!r} must be a non-empty single-line expression")
    return name, body


def _emit_group_export_block(
    *,
    group: str,
    vectors: Iterable[str],
    scalars: Mapping[str, str],
    status_file: Path,
    vector_root: Path,
    metrics_target: Path | None,
    skip_show_export: bool,
    status_prefix: str = "",
) -> list[str]:
    lines: list[str] = [
        f"IF Search(v2_groups, '{group}') >= 0 THEN",
        f"SetGroup {group}",
        f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'a')",
        f"Echo {status_prefix}group.{group}.selected=true",
    ]
    vec_list = list(vectors)
    for vector_index, vector in enumerate(vec_list):
        vname = str(vector)
        vslug = _vector_slug(vname)
        lines.append(f"Echo {status_prefix}group.{group}.required={vname}")
        length_var = f"v2_vector_length_{vector_index}"
        lines.append(f"Let {length_var} = Length({_vector_expr(vname)})")
        lines.append(f"Echo {status_prefix}group.{group}.vector.{vslug}.length={{{length_var}}}")
        if not skip_show_export:
            target = vector_root / f"{_group_slug(group)}_{vslug}.txt"
            # SIMetrix 8.4 can block indefinitely when Show is asked to export
            # a present-but-empty SIMPLIS vector. Record zero length and let
            # provenance validation reject it outside the GUI process.
            lines.append(f"IF {length_var} > 0 THEN")
            lines.append(f'Show /force /names "{vslug}" /file {_quote_path(target)} {_vector_expr(vname)}')
            lines.append("ENDIF")
    if skip_show_export:
        lines.append(f"Echo {status_prefix}group.{group}.show_export_skipped=true")
    lines.append("Let v2_close = CloseEchoFile()")

    if scalars and metrics_target is not None:
        for idx, (m_name, m_expr) in enumerate(scalars.items()):
            safe_name, safe_expr = _validate_scalar_expression(m_name, m_expr)
            var_name = f"v4_scalar_{idx}"
            lines.append(f"Let {var_name} = {safe_expr}")
            lines.append(f"Let v4_metrics = OpenEchoFile({_quote_string(metrics_target)}, 'a')")
            lines.append(f"Echo {group}.{safe_name}={{{var_name}}}")
            lines.append("Let v4_metrics_close = CloseEchoFile()")

    lines.extend(
        [
            "ELSE",
            f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'a')",
            f"Echo {status_prefix}group.{group}.selected=false",
            "Let v2_close = CloseEchoFile()",
            "ENDIF",
        ]
    )
    return lines


def parse_scalar_metrics_file(path: str | Path) -> dict[str, dict[str, float | str]]:
    """Parse scalar metrics emitted by SIMetrix OpenEchoFile into {group: {metric: value}}."""

    target = Path(path)
    if not target.is_file():
        return {}
    results: dict[str, dict[str, float | str]] = {}
    for raw in target.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        lhs, rhs = line.split("=", 1)
        lhs = lhs.strip()
        rhs = rhs.strip()
        if "." in lhs:
            group, metric = lhs.split(".", 1)
        else:
            group, metric = "default", lhs
        value: float | str = rhs
        try:
            parsed = float(rhs)
            if math.isfinite(parsed):
                value = parsed
        except ValueError:
            pass
        results.setdefault(group, {})[metric] = value
    return results


def build_simulation_script(
    *,
    schematic: Path,
    status_file: Path,
    message_log: Path,
    required_vectors: Mapping[str, Iterable[str]],
    vector_dir: Path | None = None,
    scalar_expressions: Mapping[str, Mapping[str, str]] | None = None,
    metrics_file: Path | None = None,
    skip_show_export: bool = False,
) -> str:
    """Build a SIMetrix 8.40 script writing status, optional Show vectors, and in-engine scalars."""

    vector_root = Path(vector_dir or status_file.parent / "vectors").resolve()
    has_scalars = bool(scalar_expressions and any(scalar_expressions.values()))
    metrics_target = Path(metrics_file or status_file.parent / "scalar-metrics.txt").resolve() if has_scalars else None

    def progress(stage: str) -> list[str]:
        return [
            f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'a')",
            f"Echo progress={stage}",
            "Let v2_close = CloseEchoFile()",
        ]

    lines = [
        "Set EchoOn",
        "Set precision = 16",
        "Let v2_startup_settle = Sleep(3)",
        f"RedirectMessages dup {_quote_path(message_log)}",
        f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'w')",
        "Echo script_started=true",
        "Echo simulation_started=true",
        "Echo running=true",
        "Let v2_close = CloseEchoFile()",
    ]
    if metrics_target is not None:
        lines.extend(
            [
                f"Let v4_metrics = OpenEchoFile({_quote_string(metrics_target)}, 'w')",
                "Echo # simplis_v4 scalar metrics",
                "Let v4_metrics_close = CloseEchoFile()",
            ]
        )

    lines.extend(
        [
            f"OpenSchem /cd /readonly {_quote_path(schematic)}",
            *progress("schematic_opened"),
            # 仅在当前脚本期间关闭厂商 HTML 健康报告；保留求解器错误、警告和原始日志
            "Set /temp SimplisSimulationHealthReportGlobalEnable=FALSE",
            *progress("solver_call"),
            "simplis_run",
            f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'a')",
            "Echo simulation_returned=true",
            "Echo progress=solver_returned",
            "Let v2_close = CloseEchoFile()",
            "Let v2_exit = GetSIMPLISExitCode()",
            *progress("exit_code_read"),
            "Let v2_has_errors = SimulationHasErrors()",
            "Let v2_errors = GetSimulationErrors()",
            *progress("solver_errors_read"),
            "Let v2_sim_status = GetSimulatorStatus()",
            *progress("simulator_status_read"),
            "Let v2_sim_info = GetSimulationInfo()",
            *progress("simulation_info_read"),
            "Let v2_sim_info_count = Length(v2_sim_info)",
            "Let v2_groups = Groups()",
            *progress("groups_read"),
            "Let v2_errors_safe = JoinStringArray(['<none>'], v2_errors)",
            "Let v2_sim_info_safe = JoinStringArray(['<none>'], v2_sim_info)",
            "Let v2_groups_safe = JoinStringArray(['<none>'], v2_groups)",
            f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'a')",
            "Echo simulation_returned=true",
            "Echo simplis_exit_code={v2_exit}",
            "Echo simulation_has_errors={v2_has_errors}",
            "Echo simulator_status={v2_sim_status}",
            "Echo simulation_errors={v2_errors_safe}",
            "Echo simulation_info={v2_sim_info_safe}",
            "Echo simulation_info.count={v2_sim_info_count}",
            "Echo simulation_info.netlist_path={v2_sim_info[0]}",
            "Echo simulation_info.list_path={v2_sim_info[1]}",
            "Echo simulation_info.using_data_file={v2_sim_info[2]}",
            "Echo simulation_info.data_file={v2_sim_info[3]}",
            "Echo simulation_info.options={v2_sim_info[5]}",
            "Echo simulation_info.analysis={v2_sim_info[6]}",
            "Echo simulation_info.title={v2_sim_info[8]}",
            "Echo groups={v2_groups_safe}",
            "Echo errors_collected=true",
            "Let v2_close = CloseEchoFile()",
        ]
    )

    ordered_groups: list[str] = list(required_vectors.keys())
    if scalar_expressions:
        for grp in scalar_expressions:
            if grp not in ordered_groups:
                ordered_groups.append(grp)

    for group in ordered_groups:
        lines.extend(progress(f"select_group.{group}"))
        lines.extend(
            _emit_group_export_block(
                group=group,
                vectors=required_vectors.get(group, ()),
                scalars=(scalar_expressions or {}).get(group, {}),
                status_file=status_file,
                vector_root=vector_root,
                metrics_target=metrics_target,
                skip_show_export=skip_show_export,
            )
        )
        lines.extend(progress(f"exported_group.{group}"))

    lines.extend(
        [
            f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'a')",
            *(["Echo scalar_metrics_done=true"] if metrics_target is not None else []),
            "Echo vector_export_done=true",
            "Echo simulation_completion_token=true",
            "Echo completion_token=true",
            "Let v2_close = CloseEchoFile()",
            "RedirectMessages flush",
            "RedirectMessages off",
            "Quit",
            "",
        ]
    )
    return "\n".join(lines)


def _emit_param_override_commands(params: Mapping[str, Any]) -> list[str]:
    """Emit in-session SIMetrix Prop / .VAR override commands for one sweep case."""

    commands: list[str] = []
    for raw_key, raw_val in params.items():
        key = str(raw_key).strip()
        val = str(raw_val).strip()
        if not key or any(c in key for c in ("\r", "\n", "'", '"')):
            raise ValueError(f"Unsupported parameter override key: {raw_key!r}")
        if not val or any(c in val for c in ("\r", "\n", "'", '"')):
            raise ValueError(f"Unsupported parameter override value for {key!r}: {raw_val!r}")
        if "." in key:
            ref, prop = key.split(".", 1)
            if not _SAFE_IDENT.fullmatch(ref) or not _SAFE_IDENT.fullmatch(prop):
                raise ValueError(f"Invalid REF.PROP override target: {key!r}")
            commands.append("Unselect")
            commands.append(f"Select /prop REF {ref}")
            commands.append(f"Prop {prop} {val}")
            commands.append("Unselect")
        else:
            if not _SAFE_IDENT.fullmatch(key):
                raise ValueError(f"Invalid global variable override name: {key!r}")
            commands.append(f"Let global:{key} = {val}")
    return commands


def build_single_session_sweep_script(
    *,
    schematic: Path,
    cases: Sequence[Mapping[str, Any]],
    status_file: Path,
    message_log: Path,
    required_vectors: Mapping[str, Iterable[str]] | None = None,
    scalar_expressions: Mapping[str, Mapping[str, str]] | None = None,
    skip_show_export: bool = False,
    out_root: Path | None = None,
) -> str:
    """Build one SIMetrix 8.40 script that sweeps multiple cases in a single GUI session.

    If cases omit a per-case ``schematic`` path, the base schematic is opened once
    and mutated in-session via SIMetrix ``Prop`` / global variable overrides. If
    cases supply staged per-case ``schematic`` sheets (e.g. DOM-patched copies),
    each sheet is opened and simulated within the same SIMetrix session.
    """

    if not cases:
        raise ValueError("Single-session sweep requires at least one case")
    seen_ids: set[str] = set()
    normalized_cases: list[dict[str, Any]] = []
    for index, raw_case in enumerate(cases):
        case_id = str(raw_case.get("case_id") or f"case_{index:03d}")
        if not _SAFE_CASE_ID.fullmatch(case_id):
            raise ValueError(f"Invalid sweep case_id: {case_id!r}")
        if case_id in seen_ids:
            raise ValueError(f"Duplicate sweep case_id: {case_id!r}")
        seen_ids.add(case_id)
        normalized_cases.append(dict(raw_case, case_id=case_id))

    sweep_root = Path(out_root or status_file.parent / "cases").resolve()
    req_vecs = dict(required_vectors or {})
    has_scalars = bool(scalar_expressions and any(scalar_expressions.values()))
    ordered_groups: list[str] = list(req_vecs.keys())
    if scalar_expressions:
        for grp in scalar_expressions:
            if grp not in ordered_groups:
                ordered_groups.append(grp)

    uses_per_case_sheets = any(case.get("schematic") is not None for case in normalized_cases)

    lines = [
        "Set EchoOn",
        "Set precision = 16",
        "Let v2_startup_settle = Sleep(3)",
        f"RedirectMessages dup {_quote_path(message_log)}",
        f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'w')",
        "Echo script_started=true",
        "Echo simulation_started=true",
        "Echo running=true",
        f"Echo sweep_case_count={len(normalized_cases)}",
        "Let v2_close = CloseEchoFile()",
        "Set /temp SimplisSimulationHealthReportGlobalEnable=FALSE",
    ]

    if not uses_per_case_sheets:
        lines.append(f"OpenSchem /cd /readonly {_quote_path(schematic)}")

    for case in normalized_cases:
        cid = case["case_id"]
        case_dir = sweep_root / cid
        case_vectors = case_dir / "vectors"
        case_metrics = (case_dir / "scalar-metrics.txt") if has_scalars else None

        lines.extend(
            [
                f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'a')",
                f"Echo progress=case.{cid}.start",
                f"Echo case.{cid}.started=true",
                "Let v2_close = CloseEchoFile()",
            ]
        )
        if case_metrics is not None:
            lines.extend(
                [
                    f"Let v4_metrics = OpenEchoFile({_quote_string(case_metrics)}, 'w')",
                    f"Echo # simplis_v4 scalar metrics ({cid})",
                    "Let v4_metrics_close = CloseEchoFile()",
                ]
            )
        if uses_per_case_sheets:
            case_schem = Path(case.get("schematic") or schematic)
            lines.append(f"OpenSchem /cd /readonly {_quote_path(case_schem)}")
        if case.get("params"):
            lines.extend(_emit_param_override_commands(case["params"]))

        lines.extend(
            [
                "simplis_run",
                "Let v2_exit = GetSIMPLISExitCode()",
                "Let v2_has_errors = SimulationHasErrors()",
                "Let v2_errors = GetSimulationErrors()",
                "Let v2_sim_status = GetSimulatorStatus()",
                "Let v2_groups = Groups()",
                "Let v2_errors_safe = JoinStringArray(['<none>'], v2_errors)",
                "Let v2_groups_safe = JoinStringArray(['<none>'], v2_groups)",
                f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'a')",
                f"Echo case.{cid}.simplis_exit_code={{v2_exit}}",
                f"Echo case.{cid}.simulation_has_errors={{v2_has_errors}}",
                f"Echo case.{cid}.simulator_status={{v2_sim_status}}",
                f"Echo case.{cid}.simulation_errors={{v2_errors_safe}}",
                f"Echo case.{cid}.groups={{v2_groups_safe}}",
                "Let v2_close = CloseEchoFile()",
            ]
        )

        for group in ordered_groups:
            lines.extend(
                _emit_group_export_block(
                    group=group,
                    vectors=req_vecs.get(group, ()),
                    scalars=(scalar_expressions or {}).get(group, {}),
                    status_file=status_file,
                    vector_root=case_vectors,
                    metrics_target=case_metrics,
                    skip_show_export=skip_show_export,
                    status_prefix=f"case.{cid}.",
                )
            )

        if uses_per_case_sheets:
            lines.append("CloseSchem /force")

        lines.extend(
            [
                f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'a')",
                f"Echo case.{cid}.done=true",
                f"Echo progress=case.{cid}.done",
                "Let v2_close = CloseEchoFile()",
            ]
        )

    lines.extend(
        [
            f"Let v2_status = OpenEchoFile({_quote_string(status_file)}, 'a')",
            "Echo simulation_returned=true",
            "Echo errors_collected=true",
            "Echo vector_export_done=true",
            "Echo simulation_completion_token=true",
            "Echo completion_token=true",
            "Let v2_close = CloseEchoFile()",
            "RedirectMessages flush",
            "RedirectMessages off",
            "Quit",
            "",
        ]
    )
    return "\n".join(lines)
