"""Local Bode margins shared by measured scans, FRA and analytical transfer functions.

Interpolation uses continuous phase in log frequency. The arbitrary starting
branch is *not* a reference for a phase margin. These are finite-band
observations; none establishes the number of closed-loop unstable poles.
"""

from __future__ import annotations

import cmath
import math
from typing import Any, Callable, Sequence


def _principal(angle: float) -> float:
    """Signed principal angle in (-180, 180], with a deterministic tie."""
    value = angle % 360.0
    return value - 360.0 if value > 180.0 else value


def _snap(value: float, target: float = 0.0) -> float:
    # atan2, complex division and unwrapping introduce roundoff even on the axis.
    return target if abs(value - target) <= 1e-10 else value


def _negative_axis(phase: float) -> float:
    return 180.0 + 360.0 * round((phase - 180.0) / 360.0)


def _root(
    f0: float, f1: float, y0: float, y1: float, p0: float, p1: float,
    *, phase_target: float | None, evaluate: Callable[[float], complex] | None,
) -> tuple[float, float]:
    """Strict bracket only. Return (Hz, phase at unity OR dB on negative axis)."""
    lo, hi = math.log10(f0), math.log10(f1)
    if evaluate is None:
        fraction = -y0 / (y1 - y0)
        return 10 ** (lo + fraction * (hi - lo)), p0 + fraction * (p1 - p0)

    # Analytical tracks can query the response between samples. Keep any
    # refined phase on the same branch as the segment, even across atan2's cut.
    left, right = 0.0, 1.0
    for _ in range(48):
        mid = (left + right) / 2
        f = 10 ** (lo + mid * (hi - lo))
        h = complex(evaluate(f))
        if not cmath.isfinite(h) or h == 0j:
            raise ValueError(f"Undefined Bode response during refinement at {f:g} Hz")
        db = 20 * math.log10(abs(h))
        reference = phase_target if phase_target is not None else p0 + mid * (p1 - p0)
        phase = reference + _principal(math.degrees(cmath.phase(h)) - reference)
        residual = db if phase_target is None else phase - phase_target
        if abs(residual) < 1e-9:
            return f, phase if phase_target is None else db
        if (residual < 0) == (y0 < 0):
            left = mid
        else:
            right = mid
    raise ValueError("Bode root refinement failed; check continuity and refine the frequency grid")


def crossing_metrics(
    freqs: Sequence[float],
    mag_db: Sequence[float],
    phase_deg: Sequence[float],
    *,
    evaluate: Callable[[float], complex] | None = None,
) -> dict[str, Any]:
    """Find every resolved crossing without double-counting shared endpoints."""
    gain: list[dict[str, Any]] = []
    phase: list[dict[str, Any]] = []
    warnings: set[str] = set()
    db = [_snap(m) for m in mag_db]
    ph = [_snap(p, _negative_axis(p)) for p in phase_deg]
    n = len(freqs)

    def add_gain(freq: float, angle: float, direction: str) -> None:
        gain.append({
            "freq_hz": freq,
            "phase_deg": angle,
            "phase_unwrapped_deg": angle,
            "phase_wrapped_deg": _principal(angle),
            "pm_deg": _snap(_principal(angle + 180.0)),
            "direction": direction,
        })

    def add_phase(freq: float, target: float, magnitude: float, direction: str) -> None:
        phase.append({
            "freq_hz": freq, "phase_deg": target, "target_phase_deg": target, "direction": direction,
            "mag_db": _snap(magnitude), "gm_db": -_snap(magnitude),
        })

    for i, f in enumerate(freqs):
        # Handle exact hits on the sample first. A plateau has no unique
        # crossover. For a flat negative-axis interval retain its worst GM.
        if db[i] == 0 and (not i or db[i - 1] != 0):
            if i + 1 < n and db[i + 1] == 0:
                warnings.add("unity_plateau")
            else:
                before = db[i - 1] if i else 0
                after = db[i + 1] if i + 1 < n else 0
                if before * after > 0 or before == after:
                    direction = "touch"
                    warnings.add("unity_touch")
                else:
                    direction = "falling" if after < before else "rising"
                if i in (0, n - 1):
                    direction = "edge"
                    warnings.add("unity_at_band_edge")
                add_gain(f, ph[i], direction)
        if ph[i] == _negative_axis(ph[i]) and (not i or ph[i - 1] != ph[i]):
            j = i
            while j + 1 < n and ph[j + 1] == ph[i]:
                j += 1
            worst = max(range(i, j + 1), key=db.__getitem__)
            if j > i:
                direction = "plateau"
            elif not i or j == n - 1:
                direction = "edge"
            elif (ph[i - 1] - ph[i]) * (ph[i + 1] - ph[i]) > 0:
                direction = "touch"
                warnings.add("negative_axis_touch")
            else:
                direction = "falling" if ph[i - 1] > ph[i + 1] else "rising"
            add_phase(freqs[worst], ph[i], db[worst], direction)
            if j > i:
                warnings.add("negative_axis_plateau")
                phase[-1]["interval_hz"] = [f, freqs[j]]
            if not i or j == n - 1:
                warnings.add("negative_axis_at_band_edge")

        if i + 1 == n:
            break
        f1 = freqs[i + 1]
        if f1 <= f:
            raise ValueError("Bode frequencies must strictly increase")
        step = abs(ph[i + 1] - ph[i])
        if step >= 180.0 - 1e-10:
            raise ValueError(f"Ambiguous 180 degree phase step at {f:g}–{f1:g} Hz; refine the grid")
        if step >= 120.0:
            warnings.add("large_phase_step")
        if db[i] * db[i + 1] < 0:
            fc, angle = _root(f, f1, db[i], db[i + 1], ph[i], ph[i + 1],
                              phase_target=None, evaluate=evaluate)
            add_gain(fc, angle, "falling" if db[i] > 0 else "rising")
        # Adjacent unwrapped samples are less than 180 degrees apart. At
        # most one odd multiple of 180 can be strictly inside this segment.
        target = _negative_axis((ph[i] + ph[i + 1]) / 2)
        a, b = ph[i] - target, ph[i + 1] - target
        if a * b < 0:
            fp, magnitude = _root(f, f1, a, b, db[i], db[i + 1],
                                  phase_target=target, evaluate=evaluate)
            add_phase(fp, target, magnitude, "falling" if a > 0 else "rising")

    candidates = [c for c in gain if c["direction"] in {"falling", "rising"}]
    falling = [c for c in candidates if c["direction"] == "falling"]
    primary = (falling or candidates or [None])[-1]
    worst_falling = min(falling, key=lambda c: c["pm_deg"], default=None)
    # A single frequency is not a sweep. Preserve any contact for inspection
    # but never report it as a validated margin.
    worst_gm = min(phase, key=lambda c: c["gm_db"], default=None) if n > 1 else None
    if n == 1:
        warnings.add("single_tone")
    if not primary:
        warnings.add("no_unity_crossing")
    elif not falling:
        warnings.add("rising_only")
    if len(candidates) > 1:
        warnings.add("multiple_unity_crossings")
    if any(c["pm_deg"] <= 0 for c in gain):
        warnings.add("nonpositive_pm")
    if not worst_gm:
        warnings.add("no_phase_crossing")
    elif worst_gm["gm_db"] <= 0:
        warnings.add("nonpositive_gm")
    return {
        "fc_hz": primary["freq_hz"] if primary else None,
        "pm_deg": primary["pm_deg"] if primary else None,
        "gm_db": worst_gm["gm_db"] if worst_gm else None,
        "f_gm_hz": worst_gm["freq_hz"] if worst_gm else None,
        "worst_falling_pm_deg": worst_falling["pm_deg"] if worst_falling else None,
        "worst_falling_fc_hz": worst_falling["freq_hz"] if worst_falling else None,
        "unity_crossing_count": len(candidates),
        "gain_crossings": gain,
        "phase_crossings": phase,
        "margin_warnings": sorted(warnings),
        "pm_convention": "signed_local_v1",
        "margin_basis": "Signed local PM at highest falling unity crossing (else last rising); "
                        "minimum GM at any negative-axis contact in band. Verify injection sign for 1+T.",
        "stability_assessed": False,
    }
