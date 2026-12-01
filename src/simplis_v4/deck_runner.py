"""Standalone simplis.exe deck runner with recursive dependency staging, budget check & concurrency."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time
from typing import Any, Iterable, Mapping, Sequence

from .diagnostics import diagnose_run
from .io import write_json
from .measurements import estimate_waveform_bytes, validate_f2, validate_t2
from .run_storage import KINDS, check_budget, finish_run, fresh_directory
from .runtime import resolve_runtime
from .units import parse_quantity


_INCLUDE_RE = re.compile(
    r"(?im)^\s*\.(?P<cmd>include|inc|lib)\s+(?:\"(?P<q1>[^\"]+)\"|'(?P<q2>[^']+)'|(?P<bare>\S+))(?:\s+(?P<rest>.*))?$"
)
_VERILOG_MEM_RE = re.compile(r"\$readmem[hb]\s*\(\s*\"([^\"]+)\"", re.I)
_VERILOG_INC_RE = re.compile(r"(?m)^\s*`include\s+\"([^\"]+)\"")
_VERILOG_CARD_RE = re.compile(
    r"(?i)(?:\b(?:verilog_file|verilog|file)\s*=\s*|\^\s*\.verilog\s+)(?:\"([^\"]+\.v)\"|'([^']+\.v)'|([^\s\"']+\.v))"
)
_PSP_NPT_RE = re.compile(r"(?i)\bPSP_NPT\s*=\s*([0-9eE.+_-]+[A-Za-z]?)")
_PRINT_CARD_RE = re.compile(r"(?im)^\s*\.print\b(?P<body>.*)$")
_PRINT_ANALYSIS_KEYWORDS = {"TRAN", "AC", "POP", "DC", "NOISE", "SENS", "TF"}


def _unfold_spice_lines(text: str) -> list[str]:
    """Join '+' continuation lines and strip full-line '*' comments."""

    unfolded: list[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("*"):
            continue
        if stripped.startswith("+") and unfolded:
            unfolded[-1] = unfolded[-1] + " " + stripped[1:].strip()
        else:
            unfolded.append(stripped)
    return unfolded


def estimate_deck_waveform_bytes(deck_text: str) -> dict[str, Any]:
    """Estimate .t2 ASCII waveform size from .OPTIONS PSP_NPT=... and .PRINT count."""

    lines = _unfold_spice_lines(deck_text)
    psp_npt: int | None = None
    printed_vars: list[str] = []
    all_printed = False

    for line in lines:
        if line.upper().startswith(".OPT"):
            m = _PSP_NPT_RE.search(line)
            if m:
                raw_val = m.group(1)
                try:
                    psp_npt = int(round(parse_quantity(raw_val).value))
                except Exception:
                    psp_npt = int(round(float(raw_val)))
        m_print = _PRINT_CARD_RE.match(line)
        if m_print:
            tokens = m_print.group("body").strip().split()
            if tokens and tokens[0].upper() in _PRINT_ANALYSIS_KEYWORDS:
                tokens = tokens[1:]
            for tok in tokens:
                if tok.upper() == "ALL":
                    all_printed = True
                else:
                    printed_vars.append(tok)

    if psp_npt is None:
        return {
            "psp_npt_present": False,
            "psp_npt": None,
            "printed_columns": len(printed_vars),
            "all_printed": all_printed,
            "columns_with_time": (len(printed_vars) + 1) if printed_vars else (21 if all_printed else 0),
            "estimated_bytes": 0,
            "estimated_mb": 0.0,
        }

    if printed_vars:
        signal_cols = len(printed_vars)
    elif all_printed:
        signal_cols = 20
    else:
        signal_cols = 1
    total_cols = signal_cols + 1  # include TIME column
    est = estimate_waveform_bytes(points=max(0, psp_npt), columns=total_cols)
    return {
        "psp_npt_present": True,
        "psp_npt": psp_npt,
        "printed_columns": signal_cols,
        "all_printed": all_printed,
        "columns_with_time": total_cols,
        "estimated_bytes": est["estimated_bytes"],
        "estimated_mb": est["estimated_mb"],
    }


def _extract_dependency_refs(file_path: Path, text: str) -> list[str]:
    refs: list[str] = []
    suffix = file_path.suffix.casefold()

    if suffix == ".v":
        for pat in (_VERILOG_MEM_RE, _VERILOG_INC_RE):
            for m in pat.finditer(text):
                refs.append(m.group(1))
        return refs

    for line in _unfold_spice_lines(text):
        m = _INCLUDE_RE.match(line)
        if m:
            cmd = m.group("cmd").lower()
            target = m.group("q1") or m.group("q2") or m.group("bare")
            rest = (m.group("rest") or "").strip()
            if cmd == "lib" and suffix == ".lib" and not rest:
                # Inside a .lib file, bare `.lib <section>` starts a section unless it looks like a file
                if "/" not in target and "\\" not in target and "." not in target and not (file_path.parent / target).is_file():
                    continue
            refs.append(target)
        for vm in _VERILOG_CARD_RE.finditer(line):
            vref = vm.group(1) or vm.group(2) or vm.group(3)
            if vref:
                refs.append(vref)
    return refs


def _make_readonly(path: Path) -> None:
    mode = path.stat().st_mode
    readonly_mode = mode & ~(stat.S_IWRITE | stat.S_IWGRP | stat.S_IWOTH)
    path.chmod(readonly_mode)


def stage_deck_dependencies(
    deck: Path,
    out_dir: Path,
    *,
    project_root: Path | None = None,
    extra_files: Iterable[str | Path] = (),
    readonly_deps: bool = True,
) -> dict[str, Any]:
    """Recursively resolve & stage deck and relative .include/.inc/.lib/Verilog deps into out_dir."""

    source_deck = Path(deck).resolve()
    if not source_deck.is_file():
        raise FileNotFoundError(f"Deck file does not exist: {source_deck}")
    root = Path(project_root or source_deck.parent).resolve()
    if not source_deck.is_relative_to(root):
        raise ValueError(f"Deck {source_deck} lies outside declared project_root {root}")
    dest_root = Path(out_dir).resolve()

    queue: list[Path] = [source_deck]
    for extra in extra_files:
        ep = Path(extra)
        resolved = ep.resolve() if ep.is_absolute() else (source_deck.parent / ep).resolve()
        if not resolved.is_relative_to(root):
            raise ValueError(f"Extra dependency escapes project_root: {extra}")
        if not resolved.is_file():
            raise FileNotFoundError(f"Extra dependency not found: {resolved}")
        queue.append(resolved)

    seen: set[Path] = set()
    staged_files: list[str] = []

    while queue:
        current = queue.pop(0)
        if current in seen:
            continue
        seen.add(current)

        rel = current.relative_to(root)
        target = dest_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(current, target)
        if readonly_deps and current != source_deck:
            _make_readonly(target)
        staged_files.append(rel.as_posix())

        text = current.read_text(encoding="utf-8", errors="replace")
        for ref in _extract_dependency_refs(current, text):
            ref_path = Path(ref)
            resolved = ref_path.resolve() if ref_path.is_absolute() else (current.parent / ref_path).resolve()
            if not resolved.is_relative_to(root):
                raise ValueError(
                    f"Dependency {ref!r} (referenced from {current.relative_to(root).as_posix()}) "
                    f"escapes project_root {root}"
                )
            if not resolved.is_file():
                raise FileNotFoundError(
                    f"Referenced dependency {ref!r} not found at {resolved} "
                    f"(from {current.relative_to(root).as_posix()})"
                )
            if resolved not in seen:
                queue.append(resolved)

    staged_deck = dest_root / source_deck.relative_to(root)
    return {
        "project_root": str(root),
        "staged_deck": staged_deck,
        "staged_deck_rel": source_deck.relative_to(root).as_posix(),
        "staged_files": staged_files,
        "dependency_count": len(staged_files) - 1,
    }


def run_deck(
    deck: str | Path,
    out_dir: str | Path,
    *,
    exe: str | Path | None = None,
    project_root: str | Path | None = None,
    timeout: float = 60.0,
    kind: str = "candidate",
    environment: Mapping[str, Any] | None = None,
    max_raw_mb: float | None = None,
    extra_files: Iterable[str | Path] = (),
) -> dict[str, Any]:
    """Stage dependencies, enforce waveform budget, execute simplis.exe, validate & diagnose."""

    if kind not in KINDS:
        raise ValueError(f"Unknown run kind: {kind}")
    if not math.isfinite(timeout) or timeout <= 0.0:
        raise ValueError("timeout must be finite and positive")

    deck_path = Path(deck).resolve()
    if not deck_path.is_file():
        raise FileNotFoundError(f"Deck file does not exist: {deck_path}")
    proj_root = Path(project_root or deck_path.parent).resolve()
    if not deck_path.is_relative_to(proj_root):
        raise ValueError(f"Deck {deck_path} lies outside declared project_root {proj_root}")

    deck_bytes = deck_path.read_bytes()
    deck_text = deck_bytes.decode("utf-8", errors="replace")
    waveform_estimate = estimate_deck_waveform_bytes(deck_text)
    budget = check_budget(waveform_estimate["estimated_bytes"], max_raw_mb)
    if budget["exceeded"]:
        raise ValueError(
            f"Estimated waveform size ({budget['estimated_mb']:.2f} MB) exceeds "
            f"max_raw_mb budget ({budget['max_raw_mb']:.2f} MB); reduce PSP_NPT or .PRINT columns"
        )

    active = resolve_runtime(install=exe, project_dir=proj_root)
    if exe is None:
        if not active.get("simplis_exe"):
            raise ValueError(active.get("errors") or "Standalone simplis.exe not found")
        solver_exe = Path(active["simplis_exe"]).resolve()
    else:
        solver_exe = Path(exe).resolve()
        if solver_exe.is_dir() and active.get("simplis_exe"):
            solver_exe = Path(active["simplis_exe"]).resolve()
    if not solver_exe.is_file():
        raise FileNotFoundError(f"SIMPLIS solver executable not found: {solver_exe}")

    root = fresh_directory(Path(out_dir))
    result: dict[str, Any] = {
        "workflow": "deck",
        "completed": False,
        "behavior_validated": False,
        "input_sha256": hashlib.sha256(deck_bytes).hexdigest(),
        "solver": str(solver_exe),
        "source": {
            "kind": "netlist",
            "authoritative": [str(deck_path)],
            "project_root": str(proj_root),
        },
        "settings": dict(environment or {}),
        "runtime": active,
        "waveform_estimate": waveform_estimate,
        "budget": budget,
        "started_utc": datetime.now(timezone.utc).isoformat(),
    }

    try:
        staged_info = stage_deck_dependencies(
            deck_path,
            root,
            project_root=proj_root,
            extra_files=extra_files,
        )
        staged_deck: Path = staged_info["staged_deck"]
        result["source"]["staged_deck"] = staged_info["staged_deck_rel"]
        result["source"]["staged_files"] = staged_info["staged_files"]
        result["dependency_count"] = staged_info["dependency_count"]

        t0 = time.monotonic()
        log_path = root / "solver.log"
        try:
            with log_path.open("wb") as log_handle:
                proc = subprocess.run(
                    [str(solver_exe), staged_deck.name, "-f"],
                    cwd=str(staged_deck.parent),
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                    check=False,
                )
            result["elapsed_seconds"] = time.monotonic() - t0
            result["exit_code"] = proc.returncode
        except subprocess.TimeoutExpired:
            result["elapsed_seconds"] = time.monotonic() - t0
            result["exit_code"] = None
            result["timed_out"] = True
            result["error"] = f"SIMPLIS solver timed out after {timeout} s"
            result["diagnostics"] = diagnose_run(root)
            return result

        log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        banner = re.search(r"(?im)^simplis VERSION[^\r\n]+", log_text)
        result["solver_version_banner"] = banner.group(0) if banner else None

        # Validate generated .t2 / .f2 tables
        validated_outputs: list[dict[str, Any]] = []
        validation_errors: list[dict[str, Any]] = []
        for out_file in sorted(root.rglob("*"), key=lambda p: p.as_posix().casefold()):
            if not out_file.is_file():
                continue
            suf = out_file.suffix.casefold()
            if suf == ".t2":
                try:
                    info = validate_t2(out_file)
                    info["relative_path"] = out_file.relative_to(root).as_posix()
                    validated_outputs.append(info)
                except ValueError as exc:
                    validation_errors.append({"file": out_file.relative_to(root).as_posix(), "error": str(exc)})
            elif suf == ".f2":
                try:
                    info = validate_f2(out_file)
                    info["relative_path"] = out_file.relative_to(root).as_posix()
                    validated_outputs.append(info)
                except ValueError as exc:
                    validation_errors.append({"file": out_file.relative_to(root).as_posix(), "error": str(exc)})

        result["outputs"] = validated_outputs
        if validation_errors:
            result["validation_errors"] = validation_errors

        err_files = [
            p.relative_to(root).as_posix()
            for p in sorted(root.rglob("*.err"))
            if p.is_file() and p.stat().st_size > 0
        ]
        result["error_files"] = err_files

        diag = diagnose_run(root)
        if result["exit_code"] != 0 or err_files or validation_errors or diag["error_count"] > 0 or diag["warning_count"] > 0:
            result["diagnostics"] = diag

        result["completed"] = (
            result["exit_code"] == 0
            and not err_files
            and not validation_errors
            and diag["error_count"] == 0
        )
        if not result["completed"] and "error" not in result:
            if diag["findings"]:
                result["error"] = diag["findings"][0]["summary"]
            elif validation_errors:
                result["error"] = validation_errors[0]["error"]
            else:
                result["error"] = f"SIMPLIS exited with code {result['exit_code']}"
    except Exception as exc:
        result["error"] = repr(exc)
        raise
    finally:
        if root.exists():
            finish_run(root, result, kind=kind)
    return result


def run_batch(
    decks_or_specs: Sequence[str | Path | Mapping[str, Any]],
    out_root: str | Path,
    *,
    workers: int = 2,
    **kwargs: Any,
) -> dict[str, Any]:
    """Run multiple standalone SIMPLIS decks concurrently in isolated subdirectories."""

    if int(workers) < 1:
        raise ValueError("workers must be >= 1")
    if not decks_or_specs:
        raise ValueError("decks_or_specs must contain at least one deck or spec")

    root = fresh_directory(Path(out_root))
    specs: list[tuple[str, Path, dict[str, Any]]] = []
    seen_ids: set[str] = set()

    for idx, item in enumerate(decks_or_specs):
        if isinstance(item, Mapping):
            deck_path = Path(item["deck"])
            case_id = str(item.get("id") or item.get("case_id") or f"case_{idx:03d}_{deck_path.stem}")
            merged_kwargs = dict(kwargs)
            for k, v in item.items():
                if k not in {"id", "case_id", "deck"}:
                    merged_kwargs[k] = v
        else:
            deck_path = Path(item)
            case_id = f"case_{idx:03d}_{deck_path.stem}"
            merged_kwargs = dict(kwargs)
        case_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", case_id).strip("_") or f"case_{idx:03d}"
        if case_id in seen_ids:
            case_id = f"{case_id}_{idx}"
        seen_ids.add(case_id)
        specs.append((case_id, deck_path, merged_kwargs))

    def _run_one(case_id: str, deck_path: Path, case_kwargs: dict[str, Any]) -> dict[str, Any]:
        case_dir = root / case_id
        try:
            res = run_deck(deck_path, case_dir, **case_kwargs)
            return {
                "case_id": case_id,
                "deck": str(deck_path.resolve()),
                "out_dir": str(case_dir),
                "completed": bool(res.get("completed")),
                "exit_code": res.get("exit_code"),
                "error": res.get("error"),
                "outputs": res.get("outputs", []),
                "diagnostics": res.get("diagnostics"),
            }
        except Exception as exc:
            return {
                "case_id": case_id,
                "deck": str(deck_path),
                "out_dir": str(case_dir),
                "completed": False,
                "exit_code": None,
                "error": str(exc),
                "outputs": [],
                "diagnostics": None,
            }

    results_by_id: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=int(workers)) as pool:
        futures = {
            pool.submit(_run_one, cid, dpath, ckw): cid
            for cid, dpath, ckw in specs
        }
        for fut in as_completed(futures):
            rec = fut.result()
            results_by_id[rec["case_id"]] = rec

    ordered_results = [results_by_id[cid] for cid, _, _ in specs]
    completed_count = sum(1 for r in ordered_results if r["completed"])
    summary = {
        "out_root": str(root),
        "workers": int(workers),
        "total": len(ordered_results),
        "completed": completed_count,
        "failed": len(ordered_results) - completed_count,
        "cases": ordered_results,
    }
    write_json(root / "batch-summary.json", summary)
    return summary
