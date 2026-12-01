"""Pure-stdlib streaming power-electronics waveform measurements, Bode & Lock-In FRA.

All parsers transparently read plain text and ``.gz`` compressed files in O(1)
memory (or O(K) for K-tone FRA) while preserving SIMPLIS repeated timestamps
(switch discontinuities) and using Kahan compensated integration.
"""

from __future__ import annotations

import cmath
import gzip
import math
from pathlib import Path
import re
from typing import Any, Iterable, Iterator, Mapping, Sequence, TextIO


_COMPLEX_SHOW_RE = re.compile(
    r"^\(?\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*,\s*"
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*\)?$"
)


class _Kahan:
    """Kahan compensated floating-point accumulator."""

    __slots__ = ("total", "comp")

    def __init__(self) -> None:
        self.total = 0.0
        self.comp = 0.0

    def add(self, value: float) -> None:
        y = value - self.comp
        t = self.total + y
        self.comp = (t - self.total) - y
        self.total = t

    def copy_from(self, other: "_Kahan") -> None:
        self.total = other.total
        self.comp = other.comp


def open_waveform_text(path: str | Path, *, encoding: str = "utf-8") -> TextIO:
    """Transparently open a plain text or gzip-compressed waveform file."""

    source = Path(path)
    with source.open("rb") as probe:
        magic = probe.read(2)
    if magic == b"\x1f\x8b" or source.suffix.casefold() == ".gz":
        return gzip.open(source, "rt", encoding=encoding, errors="replace")
    return source.open("r", encoding=encoding, errors="replace")


def estimate_waveform_bytes(points: int, columns: int, bytes_per_number: int = 18) -> dict[str, Any]:
    """Statically estimate ASCII waveform size in bytes and MB before running."""

    pts = int(points)
    cols = int(columns)
    bpn = int(bytes_per_number)
    if pts < 0 or cols < 0 or bpn <= 0:
        raise ValueError("points and columns must be >= 0 and bytes_per_number must be > 0")
    estimated_bytes = pts * cols * bpn
    return {
        "points": pts,
        "columns": cols,
        "bytes_per_number": bpn,
        "estimated_bytes": estimated_bytes,
        "estimated_mb": estimated_bytes / (1024.0 * 1024.0),
    }


def _parse_simplis_table_header(stream: TextIO, *, expected_axis: str | None = None) -> tuple[int, list[str]]:
    first = stream.readline()
    head = first.split()
    if len(head) < 4 or head[0] != "$$$":
        raise ValueError("Expected a SIMPLIS text table (.t2/.f2) beginning with '$$$'")
    count = int(head[2])
    variables = int(head[3])
    if count < 2 or variables < 1:
        raise ValueError("SIMPLIS table requires at least 2 points and 1 variable")
    for _ in range(4):
        if not stream.readline():
            raise ValueError("Truncated SIMPLIS table header")
    names: list[str] = []
    for index in range(variables + 1):
        line = stream.readline()
        if not line:
            raise ValueError("Truncated SIMPLIS table column list")
        fields = line.strip().split(maxsplit=1)
        if len(fields) != 2 or fields[0] != str(index):
            raise ValueError(f"Invalid SIMPLIS table column header at index {index}: {line!r}")
        names.append(fields[1])
    if expected_axis is not None and names[0].upper() != expected_axis.upper():
        raise ValueError(f"Expected axis column {expected_axis!r}; found {names[0]!r}")
    if len(set(names)) != len(names):
        raise ValueError("SIMPLIS table contains duplicate column names")
    return count, names


def _iter_simplis_table_rows(
    stream: TextIO,
    count: int,
    width: int,
    *,
    strict_increasing: bool = False,
    positive_axis: bool = False,
) -> Iterator[list[float]]:
    seen = 0
    first_x: float | None = None
    prev_x: float | None = None
    for raw in stream:
        stripped = raw.strip()
        if not stripped:
            continue
        parts = stripped.split()
        if len(parts) != width:
            raise ValueError(f"Invalid waveform row width: expected {width}, found {len(parts)}")
        row = [float(tok) for tok in parts]
        if not all(math.isfinite(v) for v in row):
            raise ValueError("Waveform contains non-finite value (NaN/Inf)")
        x = row[0]
        if positive_axis and x <= 0.0:
            raise ValueError(f"Expected strictly positive axis value; found {x}")
        if prev_x is not None:
            if strict_increasing and x <= prev_x:
                raise ValueError(f"Waveform axis must strictly increase ({prev_x} -> {x})")
            if not strict_increasing and x < prev_x:
                raise ValueError(f"Waveform axis runs backwards ({prev_x} -> {x})")
        if first_x is None:
            first_x = x
        prev_x = x
        seen += 1
        yield row
    if seen != count:
        raise ValueError(f"Truncated or extra waveform rows: expected {count}, found {seen}")
    if first_x is None or prev_x is None or prev_x <= first_x:
        raise ValueError("Waveform has no positive axis span")


def _iter_show_real_rows(stream: TextIO) -> Iterator[list[float]]:
    seen = 0
    first_x: float | None = None
    prev_x: float | None = None
    for raw in stream:
        stripped = raw.strip()
        if not stripped:
            continue
        parts = stripped.split()
        if len(parts) != 2:
            raise ValueError(f"Expected 2 real numeric columns in Show file; got {len(parts)}")
        x, y = float(parts[0]), float(parts[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("Show file contains non-finite value")
        if prev_x is not None and x < prev_x:
            raise ValueError(f"Show file time runs backwards ({prev_x} -> {x})")
        if first_x is None:
            first_x = x
        prev_x = x
        seen += 1
        yield [x, y]
    if seen < 2 or first_x is None or prev_x is None or prev_x <= first_x:
        raise ValueError("Show file requires at least 2 points with positive time span")


def validate_t2(path: str | Path) -> dict[str, Any]:
    """Validate a SIMPLIS .t2[.gz] file in O(1) memory and return summary metadata."""

    with open_waveform_text(path) as stream:
        count, names = _parse_simplis_table_header(stream, expected_axis="TIME")
        first_t: float | None = None
        last_t: float | None = None
        for row in _iter_simplis_table_rows(stream, count, len(names)):
            if first_t is None:
                first_t = row[0]
            last_t = row[0]
    return {
        "path": str(Path(path).resolve()),
        "analysis": "tran",
        "points": count,
        "columns": names,
        "start": first_t,
        "end": last_t,
    }


def validate_f2(path: str | Path) -> dict[str, Any]:
    """Validate a SIMPLIS .f2[.gz] AC table in O(1) memory and return metadata."""

    with open_waveform_text(path) as stream:
        count, names = _parse_simplis_table_header(stream, expected_axis="FREQUENCY")
        if len(names) < 3 or (len(names) - 1) % 2 != 0:
            raise ValueError("AC .f2 file must contain paired .REAL/.IMAG columns")
        signals: list[str] = []
        for real_name, imag_name in zip(names[1::2], names[2::2]):
            if not real_name.endswith(".REAL") or imag_name != real_name[:-5] + ".IMAG":
                raise ValueError(f"Mismatched AC complex column pair: {real_name!r}, {imag_name!r}")
            signals.append(real_name[:-5])
        first_f: float | None = None
        last_f: float | None = None
        for row in _iter_simplis_table_rows(
            stream, count, len(names), strict_increasing=True, positive_axis=True
        ):
            if first_f is None:
                first_f = row[0]
            last_f = row[0]
    return {
        "path": str(Path(path).resolve()),
        "analysis": "ac",
        "points": count,
        "columns": names,
        "signals": signals,
        "start_hz": first_f,
        "end_hz": last_f,
    }


def _open_time_series(path: str | Path) -> tuple[str, int | None, list[str], TextIO]:
    """Open either a SIMPLIS .t2[.gz] table or a 2-column real Show .txt[.gz] file."""

    stream = open_waveform_text(path)
    pos_line = stream.readline()
    if not pos_line:
        stream.close()
        raise ValueError(f"Empty waveform file: {path}")
    if pos_line.lstrip().startswith("$$$"):
        # Re-open cleanly to parse the full .t2 header
        stream.close()
        stream = open_waveform_text(path)
        try:
            count, names = _parse_simplis_table_header(stream, expected_axis="TIME")
        except Exception:
            stream.close()
            raise
        return "t2", count, names, stream
    header = pos_line.strip().split()
    if len(header) != 2 or header[0].casefold() != "time":
        stream.close()
        raise ValueError(f"Unrecognized time-domain waveform header in {path}: {pos_line.strip()!r}")
    return "show", None, header, stream


def _update_switch_edge(
    state: dict[str, Any],
    t_lo: float,
    t_hi: float,
    y_lo: float,
    y_hi: float,
    high_th: float,
    low_th: float,
) -> None:
    """Process one monotonic time segment (or discontinuity t_lo == t_hi) for switching edges."""

    if state["is_high"] is None:
        state["is_high"] = y_lo >= state["threshold"]

    def _cross_time(target: float) -> float:
        if t_hi <= t_lo or y_hi == y_lo:
            return t_lo
        return t_lo + (target - y_lo) / (y_hi - y_lo) * (t_hi - t_lo)

    if not state["is_high"]:
        if y_hi >= high_th and (y_lo < high_th or (t_hi == t_lo and y_lo <= high_th < y_hi)):
            t_rise = _cross_time(high_th)
            state["is_high"] = True
            state["rising_edges"] += 1
            prev_rise = state["last_rise"]
            if prev_rise is not None and t_rise > prev_rise:
                period = t_rise - prev_rise
                state["cycle_count"] += 1
                state["period_sum"].add(period)
                if state["first_period"] is None:
                    state["first_period"] = period
                state["last_period"] = period
                state["period_min"] = period if state["period_min"] is None else min(state["period_min"], period)
                state["period_max"] = period if state["period_max"] is None else max(state["period_max"], period)
                last_fall = state["last_fall"]
                if last_fall is not None and prev_rise <= last_fall <= t_rise:
                    state["duty_sum"].add((last_fall - prev_rise) / period)
                    state["duty_count"] += 1
            state["last_rise"] = t_rise
    else:
        if y_hi <= low_th and (y_lo > low_th or (t_hi == t_lo and y_lo >= low_th > y_hi)):
            t_fall = _cross_time(low_th)
            state["is_high"] = False
            state["last_fall"] = t_fall


def _update_step_segment(
    step_state: dict[str, Any],
    t_lo: float,
    t_hi: float,
    y_lo: float,
    y_hi: float,
) -> None:
    target = step_state["target"]
    tol = step_state["tol_band"]

    if not step_state["seen"]:
        step_state["seen"] = True
        step_state["max_val"] = y_lo
        step_state["t_at_max"] = t_lo
        step_state["min_val"] = y_lo
        step_state["t_at_min"] = t_lo

    if y_lo > step_state["max_val"]:
        step_state["max_val"] = y_lo
        step_state["t_at_max"] = t_lo
    if y_hi > step_state["max_val"]:
        step_state["max_val"] = y_hi
        step_state["t_at_max"] = t_hi
    if y_lo < step_state["min_val"]:
        step_state["min_val"] = y_lo
        step_state["t_at_min"] = t_lo
    if y_hi < step_state["min_val"]:
        step_state["min_val"] = y_hi
        step_state["t_at_min"] = t_hi

    lo_in = abs(y_lo - target) <= tol
    hi_in = abs(y_hi - target) <= tol
    if not hi_in:
        step_state["last_outside_time"] = t_hi
    elif not lo_in and hi_in:
        if t_hi <= t_lo or y_hi == y_lo:
            step_state["last_outside_time"] = t_hi
        else:
            boundary = (target + tol) if y_lo > target + tol else (target - tol)
            t_enter = t_lo + (boundary - y_lo) / (y_hi - y_lo) * (t_hi - t_lo)
            step_state["last_outside_time"] = t_enter
    step_state["last_y"] = y_hi


def measure_t2(
    path: str | Path,
    columns: Sequence[str] | None = None,
    start: float | None = None,
    end: float | None = None,
    switch_col: str | None = None,
    switch_threshold: float | None = None,
    switch_hysteresis: float = 0.0,
    step_spec: Mapping[str, Any] | None = None,
    efficiency_spec: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Single-pass O(1) memory streaming measurements over a .t2[.gz] (or Show .txt[.gz])."""

    if start is not None and not math.isfinite(start):
        raise ValueError("start bound must be finite")
    if end is not None and not math.isfinite(end):
        raise ValueError("end bound must be finite")
    if start is not None and end is not None and start >= end:
        raise ValueError("start bound must be strictly less than end bound")

    fmt, declared_count, names, stream = _open_time_series(path)
    try:
        available = names[1:]
        selected_cols = list(available) if columns is None else list(columns)
        if not selected_cols:
            raise ValueError("No columns selected for measurement")
        for col in selected_cols:
            if col not in available:
                raise ValueError(f"Column {col!r} not found; available: {available}")

        col_idx = {name: i for i, name in enumerate(names)}

        sw_idx: int | None = None
        sw_state: dict[str, Any] | None = None
        if switch_col is not None:
            if switch_col not in col_idx or col_idx[switch_col] == 0:
                raise ValueError(f"Switch column {switch_col!r} not found; available: {available}")
            sw_idx = col_idx[switch_col]
            thresh = 0.5 if switch_threshold is None else float(switch_threshold)
            hyst = abs(float(switch_hysteresis))
            if not (math.isfinite(thresh) and math.isfinite(hyst)):
                raise ValueError("switch_threshold and switch_hysteresis must be finite")
            sw_state = {
                "column": switch_col,
                "threshold": thresh,
                "hysteresis": hyst,
                "high_th": thresh + hyst / 2.0,
                "low_th": thresh - hyst / 2.0,
                "is_high": None,
                "rising_edges": 0,
                "last_rise": None,
                "last_fall": None,
                "cycle_count": 0,
                "first_period": None,
                "last_period": None,
                "period_min": None,
                "period_max": None,
                "period_sum": _Kahan(),
                "duty_sum": _Kahan(),
                "duty_count": 0,
            }

        step_idx: int | None = None
        step_state: dict[str, Any] | None = None
        if step_spec is not None:
            scol = str(step_spec["column"])
            if scol not in col_idx or col_idx[scol] == 0:
                raise ValueError(f"Step column {scol!r} not found; available: {available}")
            t_step = float(step_spec["t_step"])
            target = float(step_spec["target"])
            tol_band = float(step_spec["tol_band"])
            if not (math.isfinite(t_step) and math.isfinite(target) and math.isfinite(tol_band) and tol_band >= 0.0):
                raise ValueError("step_spec t_step, target, and non-negative tol_band must be finite")
            step_idx = col_idx[scol]
            step_state = {
                "column": scol,
                "t_step": t_step,
                "target": target,
                "tol_band": tol_band,
                "seen": False,
                "max_val": -math.inf,
                "t_at_max": t_step,
                "min_val": math.inf,
                "t_at_min": t_step,
                "last_outside_time": None,
                "last_y": target,
            }

        eff_indices: tuple[int, int, int, int, float, float] | None = None
        pin_sum = _Kahan()
        pout_sum = _Kahan()
        if efficiency_spec is not None:
            for key in ("vin", "iin", "vout", "iout"):
                cname = str(efficiency_spec[key])
                if cname not in col_idx or col_idx[cname] == 0:
                    raise ValueError(f"Efficiency column {cname!r} ({key}) not found; available: {available}")
            eff_indices = (
                col_idx[str(efficiency_spec["vin"])],
                col_idx[str(efficiency_spec["iin"])],
                col_idx[str(efficiency_spec["vout"])],
                col_idx[str(efficiency_spec["iout"])],
                float(efficiency_spec.get("iin_sign", 1.0)),
                float(efficiency_spec.get("iout_sign", 1.0)),
            )

        # Per-column streaming accumulators
        selected_indices = [col_idx[c] for c in selected_cols]
        mean_acc = [_Kahan() for _ in selected_cols]
        sq_acc = [_Kahan() for _ in selected_cols]
        min_vals = [math.inf for _ in selected_cols]
        max_vals = [-math.inf for _ in selected_cols]

        row_iter = (
            _iter_simplis_table_rows(stream, declared_count, len(names))
            if fmt == "t2" and declared_count is not None
            else _iter_show_real_rows(stream)
        )

        first_t: float | None = None
        last_t: float | None = None
        prev_row: list[float] | None = None
        points_seen = 0
        eff_start: float = 0.0
        eff_end_limit = math.inf if end is None else float(end)

        for row in row_iter:
            points_seen += 1
            t = row[0]
            if first_t is None:
                first_t = t
                eff_start = first_t if start is None else float(start)
            last_t = t

            if prev_row is not None:
                t0 = prev_row[0]
                t1 = t
                if t1 == t0:
                    # Repeated timestamp discontinuity: preserves jump limits with 0 integral area
                    if eff_start <= t0 <= eff_end_limit:
                        for k, idx in enumerate(selected_indices):
                            v0 = prev_row[idx]
                            v1 = row[idx]
                            if v0 < min_vals[k]:
                                min_vals[k] = v0
                            if v1 < min_vals[k]:
                                min_vals[k] = v1
                            if v0 > max_vals[k]:
                                max_vals[k] = v0
                            if v1 > max_vals[k]:
                                max_vals[k] = v1
                        if sw_state is not None and sw_idx is not None:
                            _update_switch_edge(
                                sw_state, t0, t1, prev_row[sw_idx], row[sw_idx],
                                sw_state["high_th"], sw_state["low_th"],
                            )
                        if step_state is not None and step_idx is not None and t0 >= step_state["t_step"]:
                            _update_step_segment(step_state, t0, t1, prev_row[step_idx], row[step_idx])
                else:
                    lo = max(eff_start, t0)
                    hi = min(eff_end_limit, t1)
                    if hi > lo:
                        dt_full = t1 - t0
                        dt = hi - lo
                        a_lo = (lo - t0) / dt_full
                        a_hi = (hi - t0) / dt_full
                        for k, idx in enumerate(selected_indices):
                            y0 = prev_row[idx]
                            y1 = row[idx]
                            ylo = y0 + (y1 - y0) * a_lo
                            yhi = y0 + (y1 - y0) * a_hi
                            if ylo < min_vals[k]:
                                min_vals[k] = ylo
                            if yhi < min_vals[k]:
                                min_vals[k] = yhi
                            if ylo > max_vals[k]:
                                max_vals[k] = ylo
                            if yhi > max_vals[k]:
                                max_vals[k] = yhi
                            mean_acc[k].add(0.5 * (ylo + yhi) * dt)
                            sq_acc[k].add((dt / 3.0) * (ylo * ylo + ylo * yhi + yhi * yhi))
                        if sw_state is not None and sw_idx is not None:
                            sy0 = prev_row[sw_idx]
                            sy1 = row[sw_idx]
                            _update_switch_edge(
                                sw_state,
                                lo,
                                hi,
                                sy0 + (sy1 - sy0) * a_lo,
                                sy0 + (sy1 - sy0) * a_hi,
                                sw_state["high_th"],
                                sw_state["low_th"],
                            )
                        if step_state is not None and step_idx is not None:
                            s_lo = max(lo, step_state["t_step"])
                            if hi > s_lo:
                                sa_lo = (s_lo - t0) / dt_full
                                py0 = prev_row[step_idx]
                                py1 = row[step_idx]
                                _update_step_segment(
                                    step_state,
                                    s_lo,
                                    hi,
                                    py0 + (py1 - py0) * sa_lo,
                                    py0 + (py1 - py0) * a_hi,
                                )
                        if eff_indices is not None:
                            vi, ii, vo, io_i, s_in, s_out = eff_indices
                            vin_lo = prev_row[vi] + (row[vi] - prev_row[vi]) * a_lo
                            vin_hi = prev_row[vi] + (row[vi] - prev_row[vi]) * a_hi
                            iin_lo = (prev_row[ii] + (row[ii] - prev_row[ii]) * a_lo) * s_in
                            iin_hi = (prev_row[ii] + (row[ii] - prev_row[ii]) * a_hi) * s_in
                            vout_lo = prev_row[vo] + (row[vo] - prev_row[vo]) * a_lo
                            vout_hi = prev_row[vo] + (row[vo] - prev_row[vo]) * a_hi
                            iout_lo = (prev_row[io_i] + (row[io_i] - prev_row[io_i]) * a_lo) * s_out
                            iout_hi = (prev_row[io_i] + (row[io_i] - prev_row[io_i]) * a_hi) * s_out
                            pin_sum.add(
                                (dt / 6.0)
                                * (2.0 * vin_lo * iin_lo + vin_lo * iin_hi + vin_hi * iin_lo + 2.0 * vin_hi * iin_hi)
                            )
                            pout_sum.add(
                                (dt / 6.0)
                                * (2.0 * vout_lo * iout_lo + vout_lo * iout_hi + vout_hi * iout_lo + 2.0 * vout_hi * iout_hi)
                            )
            prev_row = row
    finally:
        stream.close()

    assert first_t is not None and last_t is not None
    eff_end = last_t if end is None else float(end)
    if not (first_t <= eff_start < eff_end <= last_t):
        raise ValueError(
            f"Measurement window [{eff_start}, {eff_end}] must lie within waveform span [{first_t}, {last_t}]"
        )
    span = eff_end - eff_start

    col_results: dict[str, dict[str, Any]] = {}
    for k, col in enumerate(selected_cols):
        t_mean = mean_acc[k].total / span
        t_rms = math.sqrt(max(0.0, sq_acc[k].total / span))
        cmin = min_vals[k]
        cmax = max_vals[k]
        rpp = cmax - cmin
        rpct = (rpp / abs(t_mean) * 100.0) if abs(t_mean) > 1e-15 else None
        col_results[col] = {
            "time_mean": t_mean,
            "time_rms": t_rms,
            "min": cmin,
            "max": cmax,
            "ripple_pp": rpp,
            "ripple_pct": rpct,
        }

    result: dict[str, Any] = {
        "path": str(Path(path).resolve()),
        "format": fmt,
        "points": points_seen,
        "columns": names,
        "waveform_start": first_t,
        "waveform_end": last_t,
        "start": eff_start,
        "end": eff_end,
        "span": span,
        "metrics": col_results,
    }

    if sw_state is not None:
        cycles = sw_state["cycle_count"]
        p_mean = (sw_state["period_sum"].total / cycles) if cycles > 0 else None
        f_sw = (1.0 / p_mean) if (p_mean is not None and p_mean > 0.0) else None
        d_mean = (sw_state["duty_sum"].total / sw_state["duty_count"]) if sw_state["duty_count"] > 0 else None
        if cycles >= 2 and p_mean is not None and p_mean > 0.0:
            drift_pct = abs(sw_state["last_period"] - sw_state["first_period"]) / p_mean * 100.0
            spread_pct = (sw_state["period_max"] - sw_state["period_min"]) / p_mean * 100.0
        elif cycles == 1:
            drift_pct = 0.0
            spread_pct = 0.0
        else:
            drift_pct = None
            spread_pct = None
        result["switching"] = {
            "column": sw_state["column"],
            "threshold": sw_state["threshold"],
            "hysteresis": sw_state["hysteresis"],
            "rising_edges": sw_state["rising_edges"],
            "cycle_count": cycles,
            "period_mean": p_mean,
            "period_min": sw_state["period_min"],
            "period_max": sw_state["period_max"],
            "f_sw_hz": f_sw,
            "duty_mean": d_mean,
            "period_drift_pct": drift_pct,
            "period_spread_pct": spread_pct,
        }

    if step_state is not None:
        if not step_state["seen"]:
            raise ValueError(f"No samples found at or after t_step={step_state['t_step']}")
        target = step_state["target"]
        overshoot = max(0.0, step_state["max_val"] - target)
        undershoot = max(0.0, target - step_state["min_val"])
        peak_time = step_state["t_at_max"] if overshoot >= undershoot else step_state["t_at_min"]
        settled = abs(step_state["last_y"] - target) <= step_state["tol_band"]
        settled_at = (
            (step_state["last_outside_time"] if step_state["last_outside_time"] is not None else step_state["t_step"])
            if settled
            else None
        )
        settling_time = (settled_at - step_state["t_step"]) if settled_at is not None else None
        result["step"] = {
            "column": step_state["column"],
            "t_step": step_state["t_step"],
            "target": target,
            "tol_band": step_state["tol_band"],
            "overshoot": overshoot,
            "undershoot": undershoot,
            "peak_time": peak_time,
            "peak_delay": peak_time - step_state["t_step"],
            "overshoot_time": step_state["t_at_max"],
            "undershoot_time": step_state["t_at_min"],
            "settled": settled,
            "settled_at": settled_at,
            "settling_time": settling_time,
        }

    if eff_indices is not None:
        pin_w = pin_sum.total / span
        pout_w = pout_sum.total / span
        ploss_w = pin_w - pout_w
        eff_pct = (pout_w / pin_w * 100.0) if abs(pin_w) > 1e-15 else None
        result["efficiency"] = {
            "pin_w": pin_w,
            "pout_w": pout_w,
            "ploss_w": ploss_w,
            "efficiency_pct": eff_pct,
        }

    return result


def _parse_complex_show(path: str | Path) -> tuple[str, list[float], list[complex]]:
    freqs: list[float] = []
    values: list[complex] = []
    with open_waveform_text(path) as stream:
        header = stream.readline().strip().split()
        if len(header) < 2:
            raise ValueError(f"Invalid SIMetrix Show header in {path}")
        y_name = header[1]
        prev_f: float | None = None
        for raw in stream:
            stripped = raw.strip()
            if not stripped:
                continue
            parts = stripped.split(maxsplit=1)
            if len(parts) != 2:
                continue
            freq = float(parts[0])
            m = _COMPLEX_SHOW_RE.fullmatch(parts[1].strip())
            if not m:
                raise ValueError(f"Expected complex '(real,imag)' sample in {path}: {parts[1]!r}")
            re_v = float(m.group(1))
            im_v = float(m.group(2))
            if not (math.isfinite(freq) and freq > 0.0 and math.isfinite(re_v) and math.isfinite(im_v)):
                raise ValueError(f"Non-finite or non-positive frequency/complex sample in {path}")
            if prev_f is not None and freq <= prev_f:
                raise ValueError(f"Frequency axis must strictly increase in {path}")
            prev_f = freq
            freqs.append(freq)
            values.append(complex(re_v, im_v))
    if len(freqs) < 2:
        raise ValueError(f"Complex Show file requires at least 2 frequency points: {path}")
    return y_name, freqs, values


def _compute_bode_from_points(
    freqs: Sequence[float],
    values: Sequence[complex],
    *,
    zout_freq_range: tuple[float, float] | None = None,
) -> dict[str, Any]:
    if len(freqs) != len(values) or len(freqs) < 2:
        raise ValueError("Bode analysis requires at least 2 matching (frequency, complex) points")

    points: list[dict[str, Any]] = []
    mag_dbs: list[float] = []
    phases_unwrapped: list[float] = []
    log_freqs: list[float] = []

    prev_wrapped: float | None = None
    prev_unwrapped: float | None = None

    for f, h in zip(freqs, values):
        if not (math.isfinite(f) and f > 0.0 and math.isfinite(h.real) and math.isfinite(h.imag)):
            raise ValueError("Bode frequency/response contains non-finite or non-positive values")
        mag = abs(h)
        mag_db = 20.0 * math.log10(mag) if mag > 0.0 else -300.0
        wrapped = math.degrees(cmath.phase(h))  # in (-180, 180]
        if prev_wrapped is None or prev_unwrapped is None:
            unwrapped = wrapped
        else:
            delta = ((wrapped - prev_wrapped + 180.0) % 360.0) - 180.0
            unwrapped = prev_unwrapped + delta
        prev_wrapped = wrapped
        prev_unwrapped = unwrapped

        log_freqs.append(math.log10(f))
        mag_dbs.append(mag_db)
        phases_unwrapped.append(unwrapped)
        points.append(
            {
                "freq_hz": float(f),
                "real": h.real,
                "imag": h.imag,
                "mag": mag,
                "mag_db": mag_db,
                "phase_deg": unwrapped,
                "phase_wrapped_deg": wrapped,
            }
        )

    gain_crossings: list[dict[str, Any]] = []
    phase_crossings: list[dict[str, Any]] = []

    for i in range(len(freqs) - 1):
        lf0, lf1 = log_freqs[i], log_freqs[i + 1]
        db0, db1 = mag_dbs[i], mag_dbs[i + 1]
        p0, p1 = phases_unwrapped[i], phases_unwrapped[i + 1]

        # 0 dB gain crossings (log-frequency interpolation)
        if db0 == 0.0 and i == 0:
            gain_crossings.append(
                {
                    "freq_hz": float(freqs[i]),
                    "phase_deg": p0,
                    "pm_deg": 180.0 + p0,
                    "direction": "falling" if db1 < 0.0 else "rising",
                }
            )
        elif (db0 > 0.0 and db1 <= 0.0) or (db0 < 0.0 and db1 >= 0.0):
            alpha = (0.0 - db0) / (db1 - db0)
            fc = 10.0 ** (lf0 + alpha * (lf1 - lf0))
            phi = p0 + alpha * (p1 - p0)
            gain_crossings.append(
                {
                    "freq_hz": fc,
                    "phase_deg": phi,
                    "pm_deg": 180.0 + phi,
                    "direction": "falling" if db1 < db0 else "rising",
                }
            )

        # ALL odd-multiple-of-180° phase crossings: phase == 180*(2*k + 1)
        if p1 != p0:
            lo_p, hi_p = (p0, p1) if p0 < p1 else (p1, p0)
            k_start = math.ceil((lo_p / 180.0 - 1.0) / 2.0)
            k_end = math.floor((hi_p / 180.0 - 1.0) / 2.0)
            for k in range(k_start, k_end + 1):
                target_phase = 180.0 * (2 * k + 1)
                # Avoid double-counting shared interior endpoints
                if target_phase == p0 and i > 0:
                    continue
                alpha = (target_phase - p0) / (p1 - p0)
                if 0.0 <= alpha <= 1.0:
                    f_pc = 10.0 ** (lf0 + alpha * (lf1 - lf0))
                    db_pc = db0 + alpha * (db1 - db0)
                    phase_crossings.append(
                        {
                            "freq_hz": f_pc,
                            "mag_db": db_pc,
                            "gm_db": -db_pc,
                            "phase_deg": target_phase,
                        }
                    )
        elif abs(((p0 + 180.0) % 360.0)) < 1e-12 and i == 0:
            phase_crossings.append(
                {
                    "freq_hz": float(freqs[0]),
                    "mag_db": db0,
                    "gm_db": -db0,
                    "phase_deg": p0,
                }
            )

    # Sort phase crossings by frequency for deterministic reporting
    phase_crossings.sort(key=lambda c: c["freq_hz"])

    # Primary crossover: prefer falling 0 dB crossing (highest freq if multiple), else last crossing
    falling = [c for c in gain_crossings if c["direction"] == "falling"]
    primary_gc = falling[-1] if falling else (gain_crossings[-1] if gain_crossings else None)
    fc_hz = primary_gc["freq_hz"] if primary_gc is not None else None
    pm_deg = primary_gc["pm_deg"] if primary_gc is not None else None

    # Global minimum gain margin across ALL -180° phase crossings
    if phase_crossings:
        min_gm_crossing = min(phase_crossings, key=lambda c: c["gm_db"])
        gm_db: float | None = min_gm_crossing["gm_db"]
        f_gm_hz: float | None = min_gm_crossing["freq_hz"]
    else:
        gm_db = None
        f_gm_hz = None

    result: dict[str, Any] = {
        "point_count": len(points),
        "freq_start_hz": float(freqs[0]),
        "freq_end_hz": float(freqs[-1]),
        "fc_hz": fc_hz,
        "pm_deg": pm_deg,
        "gm_db": gm_db,
        "f_gm_hz": f_gm_hz,
        "gain_crossings": gain_crossings,
        "phase_crossings": phase_crossings,
        "points": points,
    }

    if zout_freq_range is not None:
        f_min, f_max = float(zout_freq_range[0]), float(zout_freq_range[1])
        if not (math.isfinite(f_min) and math.isfinite(f_max) and 0.0 < f_min <= f_max):
            raise ValueError("zout_freq_range must be a finite (f_min, f_max) pair with 0 < f_min <= f_max")
        in_range = [pt for pt in points if f_min <= pt["freq_hz"] <= f_max]
        if in_range:
            peak = max(in_range, key=lambda pt: pt["mag"])
            result["zout_peak"] = {
                "f_min_hz": f_min,
                "f_max_hz": f_max,
                "peak_freq_hz": peak["freq_hz"],
                "peak_mag": peak["mag"],
                "peak_db": peak["mag_db"],
            }
        else:
            result["zout_peak"] = None

    return result


def analyze_bode(
    source: str | Path | tuple[str | Path, str | Path] | Sequence[str | Path],
    *,
    num: str | None = None,
    den: str | None = None,
    negate: bool = True,
    zout_freq_range: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Analyze small-signal AC Bode response from .f2[.gz], Show pair, or single complex Show file."""

    sign = -1.0 if negate else 1.0
    freqs: list[float] = []
    values: list[complex] = []

    if isinstance(source, (tuple, list)):
        if len(source) != 2:
            raise ValueError("Show pair source must be a 2-tuple (num_show_path, den_show_path)")
        num_name, num_f, num_v = _parse_complex_show(source[0])
        den_name, den_f, den_v = _parse_complex_show(source[1])
        if len(num_f) != len(den_f) or any(
            abs(a - b) > max(1e-9 * max(abs(a), abs(b)), 1e-12) for a, b in zip(num_f, den_f)
        ):
            raise ValueError("Numerator and denominator Show files have mismatched frequency grids")
        for f, n_c, d_c in zip(num_f, num_v, den_v):
            if d_c == 0j:
                raise ValueError(f"Zero denominator at frequency {f} Hz")
            freqs.append(f)
            values.append(sign * (n_c / d_c))
        meta = {
            "source_kind": "show_pair",
            "num": num_name,
            "den": den_name,
            "negate": negate,
        }
    else:
        src_path = Path(source)
        with open_waveform_text(src_path) as probe:
            first_line = probe.readline()
        if first_line.lstrip().startswith("$$$"):
            with open_waveform_text(src_path) as stream:
                count, names = _parse_simplis_table_header(stream, expected_axis="FREQUENCY")
                if len(names) < 3 or (len(names) - 1) % 2 != 0:
                    raise ValueError("AC .f2 file must contain paired .REAL/.IMAG columns")
                signal_map: dict[str, tuple[int, int]] = {}
                for idx in range(1, len(names), 2):
                    r_col, i_col = names[idx], names[idx + 1]
                    if not r_col.endswith(".REAL") or i_col != r_col[:-5] + ".IMAG":
                        raise ValueError(f"Mismatched AC column pair: {r_col!r}, {i_col!r}")
                    signal_map[r_col[:-5]] = (idx, idx + 1)

                selected_num = num
                if selected_num is None:
                    if len(signal_map) == 1:
                        selected_num = next(iter(signal_map))
                    else:
                        raise ValueError(
                            f"Specify 'num' column for multi-signal .f2 file; available: {sorted(signal_map)}"
                        )
                if selected_num not in signal_map:
                    raise ValueError(f"Numerator signal {selected_num!r} not found; available: {sorted(signal_map)}")
                if den is not None and den not in signal_map:
                    raise ValueError(f"Denominator signal {den!r} not found; available: {sorted(signal_map)}")

                nr, ni = signal_map[selected_num]
                dr_di = signal_map[den] if den is not None else None
                for row in _iter_simplis_table_rows(
                    stream, count, len(names), strict_increasing=True, positive_axis=True
                ):
                    n_c = complex(row[nr], row[ni])
                    if dr_di is not None:
                        d_c = complex(row[dr_di[0]], row[dr_di[1]])
                        if d_c == 0j:
                            raise ValueError(f"Zero denominator for {den!r} at frequency {row[0]} Hz")
                        h = sign * (n_c / d_c)
                    else:
                        h = sign * n_c
                    freqs.append(row[0])
                    values.append(h)
            meta = {
                "source_kind": "f2",
                "path": str(src_path.resolve()),
                "num": selected_num,
                "den": den,
                "negate": negate,
            }
        else:
            y_name, f_list, c_list = _parse_complex_show(src_path)
            freqs = f_list
            values = [sign * c for c in c_list]
            meta = {
                "source_kind": "show_single",
                "path": str(src_path.resolve()),
                "signal": y_name,
                "negate": negate,
            }

    bode = _compute_bode_from_points(freqs, values, zout_freq_range=zout_freq_range)
    bode.update(meta)
    return bode


class _LockInTone:
    """Single-frequency Lock-In DFT state supporting exact integer-cycle tracking in one pass."""

    __slots__ = (
        "freq_hz",
        "omega",
        "period",
        "commit_period",
        "cycles_per_commit",
        "completed_cycles",
        "commit_count",
        "next_boundary",
        "run_xc",
        "run_xs",
        "run_yc",
        "run_ys",
        "done_xc",
        "done_xs",
        "done_yc",
        "done_ys",
    )

    def __init__(self, freq_hz: float, t_origin: float, *, commit_period: float | None = None) -> None:
        self.freq_hz = freq_hz
        self.omega = 2.0 * math.pi * freq_hz
        self.period = 1.0 / freq_hz
        if commit_period is not None:
            self.commit_period = float(commit_period)
            self.cycles_per_commit = max(1, int(round(self.commit_period * freq_hz)))
        else:
            self.commit_period = self.period
            self.cycles_per_commit = 1
        self.completed_cycles = 0
        self.commit_count = 0
        self.next_boundary = t_origin + self.commit_period
        self.run_xc = _Kahan()
        self.run_xs = _Kahan()
        self.run_yc = _Kahan()
        self.run_ys = _Kahan()
        self.done_xc = _Kahan()
        self.done_xs = _Kahan()
        self.done_yc = _Kahan()
        self.done_ys = _Kahan()

    def _add_subsegment(
        self,
        t_origin: float,
        ta: float,
        tb: float,
        xa: float,
        xb: float,
        ya: float,
        yb: float,
    ) -> None:
        dt = tb - ta
        if dt <= 0.0:
            return
        wa = self.omega * (ta - t_origin)
        wb = self.omega * (tb - t_origin)
        ca, sa = math.cos(wa), math.sin(wa)
        cb, sb = math.cos(wb), math.sin(wb)
        half_dt = 0.5 * dt
        self.run_xc.add(half_dt * (xa * ca + xb * cb))
        self.run_xs.add(half_dt * (xa * sa + xb * sb))
        self.run_yc.add(half_dt * (ya * ca + yb * cb))
        self.run_ys.add(half_dt * (ya * sa + yb * sb))

    def _commit(self) -> None:
        self.done_xc.copy_from(self.run_xc)
        self.done_xs.copy_from(self.run_xs)
        self.done_yc.copy_from(self.run_yc)
        self.done_ys.copy_from(self.run_ys)

    def process_segment(
        self,
        t_origin: float,
        lo: float,
        hi: float,
        x_lo: float,
        x_hi: float,
        y_lo: float,
        y_hi: float,
    ) -> None:
        """Integrate [lo, hi], splitting cleanly at exact integer-cycle boundaries."""

        eps = 1e-12 * self.commit_period
        cur_t = lo
        cur_x = x_lo
        cur_y = y_lo
        total_dt = hi - lo
        if total_dt <= 0.0:
            return
        dx_dt = (x_hi - x_lo) / total_dt
        dy_dt = (y_hi - y_lo) / total_dt

        while self.next_boundary <= hi + eps:
            b_t = min(self.next_boundary, hi)
            b_x = x_lo + dx_dt * (b_t - lo)
            b_y = y_lo + dy_dt * (b_t - lo)
            self._add_subsegment(t_origin, cur_t, b_t, cur_x, b_x, cur_y, b_y)
            self.commit_count += 1
            self.completed_cycles = self.commit_count * self.cycles_per_commit
            self._commit()
            cur_t, cur_x, cur_y = b_t, b_x, b_y
            self.next_boundary = t_origin + (self.commit_count + 1) * self.commit_period

        if hi > cur_t:
            self._add_subsegment(t_origin, cur_t, hi, cur_x, x_hi, cur_y, y_hi)


def _coherent_commit_period(freqs_hz: Sequence[float]) -> float | None:
    """Return fundamental period 1/f_min if all tones are integer harmonics of f_min."""

    if len(freqs_hz) <= 1:
        return None
    f_min = freqs_hz[0]
    for f in freqs_hz[1:]:
        ratio = f / f_min
        if abs(ratio - round(ratio)) > 1e-6:
            return None
    return 1.0 / f_min


def analyze_fra(
    path: str | Path,
    *,
    input_col: str,
    output_col: str,
    freqs_hz: Iterable[float],
    start: float | None = None,
    end: float | None = None,
    negate: bool = True,
    zout_freq_range: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Single-pass time-domain Lock-In DFT FRA extraction over .t2[.gz].

    Integrates x(t)*cos(2*pi*f*t) and x(t)*sin(2*pi*f*t) over an exact integer
    number of cycles inside [start, end] for each requested frequency and returns
    the exact same Bode schema as :func:`analyze_bode`.
    """

    freq_list = sorted({float(f) for f in freqs_hz})
    if len(freq_list) < 1:
        raise ValueError("freqs_hz must contain at least one frequency")
    if any(not math.isfinite(f) or f <= 0.0 for f in freq_list):
        raise ValueError("All FRA frequencies must be finite and positive")
    if start is not None and not math.isfinite(start):
        raise ValueError("start bound must be finite")
    if end is not None and not math.isfinite(end):
        raise ValueError("end bound must be finite")
    if start is not None and end is not None and start >= end:
        raise ValueError("start bound must be strictly less than end bound")

    with open_waveform_text(path) as stream:
        count, names = _parse_simplis_table_header(stream, expected_axis="TIME")
        available = names[1:]
        if input_col not in available:
            raise ValueError(f"input_col {input_col!r} not found; available: {available}")
        if output_col not in available:
            raise ValueError(f"output_col {output_col!r} not found; available: {available}")
        x_idx = names.index(input_col)
        y_idx = names.index(output_col)

        first_t: float | None = None
        last_t: float | None = None
        prev_row: list[float] | None = None
        eff_start: float = 0.0
        eff_end_limit = math.inf if end is None else float(end)
        tones: list[_LockInTone] = []

        common_period = _coherent_commit_period(freq_list)
        for row in _iter_simplis_table_rows(stream, count, len(names)):
            t = row[0]
            if first_t is None:
                first_t = t
                eff_start = first_t if start is None else float(start)
                tones = [_LockInTone(f, eff_start, commit_period=common_period) for f in freq_list]
            last_t = t
            if prev_row is not None and t > prev_row[0]:
                t0, t1 = prev_row[0], t
                lo = max(eff_start, t0)
                hi = min(eff_end_limit, t1)
                if hi > lo:
                    dt_full = t1 - t0
                    a_lo = (lo - t0) / dt_full
                    a_hi = (hi - t0) / dt_full
                    x_lo = prev_row[x_idx] + (row[x_idx] - prev_row[x_idx]) * a_lo
                    x_hi = prev_row[x_idx] + (row[x_idx] - prev_row[x_idx]) * a_hi
                    y_lo = prev_row[y_idx] + (row[y_idx] - prev_row[y_idx]) * a_lo
                    y_hi = prev_row[y_idx] + (row[y_idx] - prev_row[y_idx]) * a_hi
                    for tone in tones:
                        tone.process_segment(eff_start, lo, hi, x_lo, x_hi, y_lo, y_hi)
            prev_row = row

    assert first_t is not None and last_t is not None
    eff_end = last_t if end is None else float(end)
    if not (first_t <= eff_start < eff_end <= last_t):
        raise ValueError(
            f"FRA window [{eff_start}, {eff_end}] must lie within waveform span [{first_t}, {last_t}]"
        )

    sign = -1.0 if negate else 1.0
    h_values: list[complex] = []
    cycles_info: dict[str, int] = {}
    for tone in tones:
        if tone.completed_cycles < 1:
            raise ValueError(
                f"FRA window span ({eff_end - eff_start:.6g} s) contains fewer than 1 complete cycle "
                f"for frequency {tone.freq_hz} Hz"
            )
        t_int = tone.completed_cycles * tone.period
        scale = 2.0 / t_int
        x_phasor = complex(scale * tone.done_xc.total, -scale * tone.done_xs.total)
        y_phasor = complex(scale * tone.done_yc.total, -scale * tone.done_ys.total)
        if abs(x_phasor) <= 1e-18:
            raise ValueError(f"Input excitation phasor is zero at {tone.freq_hz} Hz")
        h_values.append(sign * (y_phasor / x_phasor))
        cycles_info[str(tone.freq_hz)] = tone.completed_cycles

    if len(freq_list) == 1:
        f0 = freq_list[0]
        h0 = h_values[0]
        mag = abs(h0)
        mag_db = 20.0 * math.log10(mag) if mag > 0.0 else -300.0
        phase_deg = math.degrees(cmath.phase(h0))
        bode: dict[str, Any] = {
            "point_count": 1,
            "freq_start_hz": f0,
            "freq_end_hz": f0,
            "fc_hz": None,
            "pm_deg": None,
            "gm_db": None,
            "f_gm_hz": None,
            "gain_crossings": [],
            "phase_crossings": [],
            "points": [
                {
                    "freq_hz": f0,
                    "real": h0.real,
                    "imag": h0.imag,
                    "mag": mag,
                    "mag_db": mag_db,
                    "phase_deg": phase_deg,
                    "phase_wrapped_deg": phase_deg,
                }
            ],
        }
        if zout_freq_range is not None:
            f_min, f_max = float(zout_freq_range[0]), float(zout_freq_range[1])
            bode["zout_peak"] = (
                {"f_min_hz": f_min, "f_max_hz": f_max, "peak_freq_hz": f0, "peak_mag": mag, "peak_db": mag_db}
                if f_min <= f0 <= f_max
                else None
            )
    else:
        bode = _compute_bode_from_points(freq_list, h_values, zout_freq_range=zout_freq_range)

    bode.update(
        {
            "source_kind": "fra",
            "path": str(Path(path).resolve()),
            "input_col": input_col,
            "output_col": output_col,
            "negate": negate,
            "window_start": eff_start,
            "window_end": eff_end,
            "cycles_per_freq": cycles_info,
        }
    )
    return bode
