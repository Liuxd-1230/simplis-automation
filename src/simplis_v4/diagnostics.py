"""Structured SIMPLIS 8.40 & Verilog-HDL run diagnostics (pure stdlib)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any


@dataclass(frozen=True)
class DiagnosticRule:
    code: str
    severity: str
    summary: str
    root_cause: str
    suggested_fixes: tuple[str, ...]
    error_ids: tuple[str, ...] = ()
    patterns: tuple[re.Pattern[str], ...] = ()


_ERROR_ID_HEADER_RE = re.compile(
    r"(?i)(?:<{3,}\s*)?(?P<kind>error|warning)\s+(?:message\s+)?(?:id|number)\s*[:#=]?\s*(?P<id>\d+)(?:\s*>{3,})?"
)

_RULES: tuple[DiagnosticRule, ...] = (
    DiagnosticRule(
        code="POP_TRIGGER_TIMEOUT",
        severity="error",
        summary="POP trigger condition was not registered within MAX_PERIOD",
        root_cause=(
            "The Periodic Operating Point (POP) trigger node did not cross its configured "
            "threshold in the requested direction before MAX_PERIOD elapsed. Common causes "
            "include a non-switching converter, inverted/wrong trigger threshold, unconnected "
            "POP trigger, or insufficient startup transient time."
        ),
        suggested_fixes=(
            "Check TRIG_GATE connectivity, edge and VREF/threshold against the actual swing. "
            "In the ACOT example XBUCK.XPOP.VREF is 2.5 V; 50 V cannot trigger on a 0–5 V gate.",
            "Use a short transient to verify switching, initial conditions and the interval between valid edges.",
            "Only increase MAX_PERIOD if valid edges are farther apart than the configured window.",
        ),
        error_ids=("5020",),
        patterns=(re.compile(r"without registering the\s+triggering condition", re.I | re.S),),
    ),
    DiagnosticRule(
        code="AC_SKIPPED_AFTER_POP",
        severity="error",
        summary="AC skipped because POP did not converge",
        root_cause="AC requires a periodic operating point. This message is a consequence, not the POP cause.",
        suggested_fixes=(
            "Inspect the preceding POP errors and .dbg log. Resolve POP before retrying AC or interpreting margins.",
        ),
        error_ids=("5039",),
    ),
    DiagnosticRule(
        code="MISSING_END_1014",
        severity="error",
        summary="Missing .END statement in deck or include file (Error 1014)",
        root_cause="SIMPLIS 8.40 requires a terminating .END directive at the end of the top-level netlist.",
        suggested_fixes=("Append `.END` on its own line at the end of the `.ckt` deck.",),
        error_ids=("1014",),
    ),
    DiagnosticRule(
        code="NON_INTEGER_NODE_1032",
        severity="error",
        summary="Standalone simplis.exe requires unsigned integer node numbers (Error 1032)",
        root_cause=(
            "Raw standalone simplis.exe decks cannot use symbolic string node names directly unless "
            "preprocessed by SIMetrix (which emits numeric nodes + .NODE_MAP)."
        ),
        suggested_fixes=(
            "Use unsigned integer node numbers (0, 1, 2, ...) in standalone .ckt decks.",
            "Or run via SIMetrix native preprocessing (`simplis native`) which maps symbolic node names.",
        ),
        error_ids=("1032",),
    ),
    DiagnosticRule(
        code="PWL_NSEG_LIMIT_1050",
        severity="error",
        summary="SIMPLIS 8.40 PWL source NSEG exceeds maximum limit of 253 (Error 1050)",
        root_cause="A single SIMPLIS 8.40 PWL source requires NSEG < 254 segments.",
        suggested_fixes=(
            "Reduce PWL segments to <= 253 (`NSEG<=253`).",
            "For multi-sine FRA excitation, use stacked native SIMPLIS `SIN` sources (`sin_cards`) which have no segment cap.",
        ),
        error_ids=("1050",),
    ),
    DiagnosticRule(
        code="NETLIST_SYNTAX_1021",
        severity="error",
        summary="Unrecognized device, model, or unsupported SPICE syntax (Error 1021)",
        root_cause=(
            "SIMPLIS encountered an unknown primitive, SPICE-only syntax (such as behavioral "
            "B-sources or unsupported MOS models), or malformed card parameters in the deck."
        ),
        suggested_fixes=(
            "Replace SPICE-only models/primitives with SIMPLIS 8.40 native piecewise-linear or library equivalents.",
            "Check .SUBCKT pin counts, line continuations ('+'), and parameter spelling around the reported line.",
        ),
        error_ids=("1021",),
    ),
    DiagnosticRule(
        code="SIMPLIS_CARD_1075",
        severity="error",
        summary="Invalid analysis, option, or output directive (Error 1075)",
        root_cause=(
            "An analysis card (.TRAN/.POP/.AC), .OPTIONS setting, or .PRINT directive has invalid "
            "arguments or is incompatible with the current SIMPLIS 8.40 configuration."
        ),
        suggested_fixes=(
            "Verify .TRAN, .POP, .AC, .OPTIONS, and .PRINT card syntax against SIMPLIS 8.40 reference.",
            "Ensure numeric parameters use valid engineering suffixes and no unexpanded template variables remain.",
        ),
        error_ids=("1075",),
    ),
    DiagnosticRule(
        code="TOPOLOGY_ERROR_1077",
        severity="error",
        summary="Invalid circuit topology or branch constraint violation (Error 1077)",
        root_cause=(
            "The circuit contains a forbidden ideal topology such as a voltage-source/capacitor loop, "
            "an inductor/current-source cutset, or a zero-impedance closed switch loop."
        ),
        suggested_fixes=(
            "Insert realistic parasitic series resistance (ESR on capacitors, DCR on inductors, Ron on switches).",
            "Add a high-value shunt resistor (e.g. 1Meg-10Meg) across floating or cutset nodes.",
        ),
        error_ids=("1077",),
    ),
    DiagnosticRule(
        code="DEVICE_DEF_1128",
        severity="error",
        summary="Invalid device/subcircuit reference or PWL table definition (Error 1128)",
        root_cause=(
            "A referenced subcircuit, model, or piecewise-linear (PWL) segment definition is missing, "
            "out of order, or contains non-monotonic breakpoints."
        ),
        suggested_fixes=(
            "Ensure all .INCLUDE / .LIB dependencies are staged into the run directory.",
            "Check PWL X-Y breakpoint tables for strictly increasing X coordinates and valid segment counts.",
        ),
        error_ids=("1128",),
    ),
    DiagnosticRule(
        code="NODE_MAP_HASH_PREFIX",
        severity="error",
        summary="Missing '#' prefix or unresolved node in .NODE_MAP / .PRINT",
        root_cause=(
            "SIMPLIS schematic-generated netlists prefix named hierarchical nodes with '#' (e.g. #VOUT, "
            "XBUCK.#SW). Referencing a named node without '#' in .NODE_MAP, .PRINT, or Show expressions fails."
        ),
        suggested_fixes=(
            "Prefix schematic named nodes with '#' (e.g. V(#VOUT) or Vec('#VOUT')).",
            "Inspect the generated .net / .NODE_MAP table to confirm exact node naming.",
        ),
        patterns=(
            re.compile(r"\.NODE_MAP.*(?:invalid|unknown|not found|syntax|error)", re.I),
            re.compile(r"node\s+['\"]?[A-Za-z_][A-Za-z0-9_.]*['\"]?\s+(?:not found|does not exist).*#", re.I),
            re.compile(r"missing\s+['\"]?#['\"]?\s+prefix", re.I),
        ),
    ),
    DiagnosticRule(
        code="SINGULAR_TOPOLOGY",
        severity="error",
        summary="Singular matrix or illegal ideal loop/cutset/floating node",
        root_cause=(
            "The piecewise-linear state matrix is singular due to an ideal capacitor/voltage-source loop, "
            "an ideal inductor/current-source cutset, or a floating node with no DC path to ground."
        ),
        suggested_fixes=(
            "Add small series resistance (ESR/DCR) to break voltage-source/capacitor loops.",
            "Add a large parallel bleed resistor (e.g. 1Meg) to resolve floating nodes or inductor/current-source cutsets.",
            "Verify every isolated winding or floating island has a ground reference or high-impedance tie.",
        ),
        patterns=(
            re.compile(r"singular\s+matrix", re.I),
            re.compile(r"(?:capacitor|voltage\s+source)[^\n]*(?:loop|parallel)", re.I),
            re.compile(r"(?:inductor|current\s+source)[^\n]*(?:cutset|cut\s*set|series)", re.I),
            re.compile(r"floating\s+node|no\s+dc\s+path\s+to\s+ground", re.I),
        ),
    ),
    DiagnosticRule(
        code="POP_CONVERGENCE_FAIL",
        severity="error",
        summary="Periodic Operating Point (POP) analysis failed to converge",
        root_cause=(
            "SIMPLIS could not find a periodic steady-state solution within the iteration limit, often "
            "due to subharmonic oscillation, chaotic/multi-period switching, open/unstable feedback loop, "
            "or a poor initial operating point."
        ),
        suggested_fixes=(
            "Increase MAX_ITERATIONS or relax POP convergence tolerances slightly to diagnose steady-state drift.",
            "Add initial conditions (.IC) closer to expected steady-state Vout and IL.",
            "Run a transient simulation to verify the circuit reaches a single-period steady state without LCO/subharmonics.",
        ),
        error_ids=("5002", "5010", "5015", "5021", "5022", "5025"),
        patterns=(
            re.compile(r"POP\s+(?:analysis\s+)?(?:failed(?:\s+to)?|did\s+not)\s+converge", re.I),
            re.compile(r"Required\s+POP\s+convergence\s+not\s+achieved", re.I),
            re.compile(r"unable\s+to\s+find.*periodic\s+operating\s+point", re.I),
            re.compile(r"\bConvergenceFail\b", re.I),
        ),
    ),
    DiagnosticRule(
        code="VERILOG_BUILD_OR_VPI_ERROR",
        severity="error",
        summary="Verilog-HDL compilation (iverilog) or SIMPLIS VPI co-simulation error",
        root_cause=(
            "Icarus Verilog failed to parse/elaborate the RTL source, or the SIMPLIS VPI bridge "
            "(simplis_verilog.vpi) encountered a port-width/name mismatch or runtime load failure."
        ),
        suggested_fixes=(
            "Run iverilog syntax/elaboration pre-check on the .v source and fix reported line numbers.",
            "Verify Verilog top-module port names, directions, and bit widths match the SIMPLIS Verilog device interface.",
            "Confirm simplis_verilog.cfg points to valid iverilog.exe, vvp.exe, and simplis_verilog.vpi paths.",
        ),
        patterns=(
            re.compile(r"\b(?:iverilog|vvp|simplis_verilog\.vpi)\b[^\n]*(?:error|fail|cannot|unable)", re.I),
            re.compile(r"\.v:\d+:\s*(?:syntax\s+error|error:)", re.I),
            re.compile(r"(?:unable\s+to\s+(?:bind|elaborate)|port\s+width\s+mismatch|vpi\s+error)", re.I),
        ),
    ),
    DiagnosticRule(
        code="MISSING_PSP_NPT_OR_T2",
        severity="warning",
        summary="Missing PSP_NPT option or no ASCII .t2 waveform output generated",
        root_cause=(
            "SIMPLIS only writes an ASCII .t2 waveform table when '.OPTIONS PSP_NPT=<N>' (or .PRINT) "
            "is specified. Without PSP_NPT, standalone simplis.exe produces binary data only or omits .t2."
        ),
        suggested_fixes=(
            "Add '.OPTIONS PSP_NPT=2000' (or appropriate point budget) and '.PRINT ...' to the deck.",
            "Verify the deck includes a .TRAN or .POP analysis card and that output variables exist.",
        ),
        patterns=(
            re.compile(r"PSP_NPT.*(?:missing|not\s+set|zero|invalid)", re.I),
            re.compile(r"no\s+\.t2\s+(?:file|output|waveform)", re.I),
        ),
    ),
    DiagnosticRule(
        code="SIMETRIX_SCRIPT_ERROR",
        severity="error",
        summary="SIMetrix automation script evaluation error",
        root_cause=(
            "A SIMetrix script command failed during execution (e.g. referencing a missing vector name "
            "or invalid expression)."
        ),
        suggested_fixes=(
            "Verify exported vector names match the active data group and use Vec('#NAME') for '#'-prefixed nodes.",
            "Inspect the reported script line number in the run's .sxscr file.",
        ),
        patterns=(
            re.compile(r"(?im)^error\s*:\s*line\s+\d+\s+of\b"),
            re.compile(r"the\s+expression\s+cannot\s+be\s+evaluated", re.I),
        ),
    ),
)

_BY_ERROR_ID: dict[str, DiagnosticRule] = {
    eid: rule for rule in _RULES for eid in rule.error_ids
}

_LOG_FILENAMES = {
    "solver.log",
    "native.log",
    "iverilog.log",
    "job-message.log",
    "process.stderr.log",
}
_DIAG_SUFFIXES = {".err", ".dbg", ".warn"}


def _collect_diagnostic_files(root: Path) -> list[Path]:
    found: list[Path] = []
    if not root.exists():
        return found
    for path in sorted(root.rglob("*"), key=lambda p: p.as_posix().casefold()):
        if not path.is_file():
            continue
        if path.suffix.casefold() in _DIAG_SUFFIXES or path.name.casefold() in _LOG_FILENAMES:
            found.append(path)
    return found


def _extract_id_blocks(lines: list[str]) -> list[tuple[int, str, str, str]]:
    """Extract (1-based line, kind, error_id, excerpt) for every Error/Warning Message ID block."""

    blocks: list[tuple[int, str, str, str]] = []
    indices: list[tuple[int, str, str]] = []
    for idx, line in enumerate(lines):
        m = _ERROR_ID_HEADER_RE.search(line)
        if m:
            indices.append((idx, m.group("kind").lower(), m.group("id")))
    for pos, (start_idx, kind, eid) in enumerate(indices):
        next_start = indices[pos + 1][0] if pos + 1 < len(indices) else len(lines)
        end_idx = min(next_start, start_idx + 14)
        # Trim trailing separator lines
        chunk_start = max(0, start_idx - 1) if start_idx > 0 and set(lines[start_idx - 1].strip()) <= {"*"} else start_idx
        excerpt_lines = lines[chunk_start:end_idx]
        while excerpt_lines and not excerpt_lines[-1].strip():
            excerpt_lines.pop()
        blocks.append((start_idx + 1, kind, eid, "\n".join(excerpt_lines)))
    return blocks


def _make_finding(
    rule: DiagnosticRule,
    *,
    excerpt: str,
    file_rel: str | None = None,
    line: int | None = None,
    error_id: str | None = None,
    severity_override: str | None = None,
) -> dict[str, Any]:
    return {
        "code": rule.code,
        "error_id": error_id,
        "severity": severity_override or rule.severity,
        "summary": rule.summary,
        "root_cause": rule.root_cause,
        "suggested_fixes": list(rule.suggested_fixes),
        "evidence_excerpt": excerpt.strip(),
        "file": file_rel,
        "line": line,
    }


def _check_missing_psp_npt(root: Path) -> dict[str, Any] | None:
    """Detect when a deck/netlist ran .TRAN/.POP without PSP_NPT and produced no .t2 file."""

    has_t2 = any(
        p.is_file() and (p.suffix.casefold() == ".t2" or p.name.casefold().endswith(".t2.gz"))
        for p in root.rglob("*")
    )
    if has_t2:
        return None
    decks = [
        p for p in sorted(root.rglob("*"), key=lambda x: x.as_posix().casefold())
        if p.is_file() and p.suffix.casefold() in {".ckt", ".deck", ".net"}
    ]
    for deck in decks:
        try:
            text = deck.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        has_time_analysis = bool(re.search(r"(?im)^\s*\.(?:tran|pop)\b", text))
        has_psp_npt = bool(re.search(r"(?i)\bPSP_NPT\s*=", text))
        if has_time_analysis and not has_psp_npt:
            rule = next(r for r in _RULES if r.code == "MISSING_PSP_NPT_OR_T2")
            return _make_finding(
                rule,
                excerpt=f"{deck.relative_to(root).as_posix()}: contains .TRAN/.POP without PSP_NPT and no .t2 file was generated",
                file_rel=deck.relative_to(root).as_posix(),
                line=None,
                error_id=None,
            )
    return None


def diagnose_run(run_dir: str | Path) -> dict[str, Any]:
    """Scan a simulation run directory and produce structured root-cause diagnostics."""

    root = Path(run_dir).resolve()
    if not root.is_dir():
        raise ValueError(f"Expected an existing run directory, not a file or missing path: {root}")
    files = _collect_diagnostic_files(root)
    findings: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str | None, str]] = set()
    error_ids: list[str] = []

    def _add(item: dict[str, Any]) -> None:
        key = (item["code"], item.get("error_id"), item["evidence_excerpt"][:120])
        if key not in seen_keys:
            seen_keys.add(key)
            findings.append(item)

    for path in files:
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not text.strip():
            continue
        lines = text.splitlines()

        # 1. Extract all explicit Error/Warning Message ID blocks
        for line_no, kind, eid, excerpt in _extract_id_blocks(lines):
            if eid not in error_ids:
                error_ids.append(eid)
            rule = _BY_ERROR_ID.get(eid)
            if rule is not None:
                sev = "warning" if kind == "warning" and rule.severity == "error" else rule.severity
                _add(_make_finding(rule, excerpt=excerpt, file_rel=rel, line=line_no, error_id=eid, severity_override=sev))
            else:
                _add(
                    {
                        "code": f"SIMPLIS_{kind.upper()}_{eid}",
                        "error_id": eid,
                        "severity": "warning" if kind == "warning" else "error",
                        "summary": f"SIMPLIS {kind} message ID {eid}",
                        "root_cause": f"SIMPLIS emitted {kind} message ID {eid}; inspect the evidence excerpt for details.",
                        "suggested_fixes": [
                            f"Review the full context around message ID {eid} in {rel}.",
                            "Verify circuit connectivity, device parameters, and analysis settings.",
                        ],
                        "evidence_excerpt": excerpt.strip(),
                        "file": rel,
                        "line": line_no,
                    }
                )

        # 2. Match pattern-based rules across full text / lines
        for rule in _RULES:
            if not rule.patterns:
                continue
            for pat in rule.patterns:
                for m in pat.finditer(text):
                    line_no = text.count("\n", 0, m.start()) + 1
                    start_i = max(0, line_no - 2)
                    end_i = min(len(lines), line_no + 4)
                    excerpt = "\n".join(lines[start_i:end_i]).strip()
                    # Avoid duplicating an already captured error-ID finding of the exact same code
                    if any(f["code"] == rule.code and f["file"] == rel for f in findings):
                        break
                    _add(_make_finding(rule, excerpt=excerpt, file_rel=rel, line=line_no, error_id=None))
                    break

        # 3. Special handling for non-empty iverilog.log even without exact phrasing
        if path.name.casefold() == "iverilog.log" and not any(f["file"] == rel for f in findings):
            if re.search(r"(?i)\berror\b|\bfail|\bsyntax\b|\bunable\b", text):
                rule = next(r for r in _RULES if r.code == "VERILOG_BUILD_OR_VPI_ERROR")
                _add(_make_finding(rule, excerpt="\n".join(lines[:10]), file_rel=rel, line=1))

    # 4. Check for missing PSP_NPT / absent .t2
    missing_psp = _check_missing_psp_npt(root)
    if missing_psp is not None and not any(f["code"] == "MISSING_PSP_NPT_OR_T2" for f in findings):
        _add(missing_psp)

    # A skipped AC analysis is not an independent trigger diagnosis, even
    # if its log happens to sort first. Do not infer 5020 from 5039 alone.
    for finding in findings:
        finding["role"] = "consequence" if finding["code"] == "AC_SKIPPED_AFTER_POP" else "diagnostic"
    primary = next((f for f in findings if f["severity"] == "error" and f["role"] != "consequence"), None)
    error_count = sum(1 for f in findings if f["severity"] == "error")
    warning_count = sum(1 for f in findings if f["severity"] == "warning")
    return {
        "run_dir": str(root),
        "ok": error_count == 0,
        "error_count": error_count,
        "warning_count": warning_count,
        "scanned_files": [p.relative_to(root).as_posix() for p in files],
        "primary_error_code": primary["code"] if primary else None,
        "next_step": primary["suggested_fixes"][0] if primary else (
            findings[0]["suggested_fixes"][0] if findings else None
        ),
        "error_ids": error_ids,
        "findings": findings,
    }
