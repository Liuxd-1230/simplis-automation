"""Analytical S-domain, Z-domain, and Three-Track Stability Engine (pure stdlib).

Implements Track 3 of the SIMPLIS Automation v4 stability framework:
- Exact polynomial algebra & Aberth-Ehrlich complex root finding
- Continuous (S) and discrete (Z) rational transfer functions with delay
- Tustin (bilinear with optional prewarping), Backward-Euler, and exact ZOH
  state-space discretization (including fractional/integer transport delay)
- Closed-loop pole stability in S-plane and Z-plane
- Bode frequency response with all 0 dB gain crossings, all -180 deg phase
  crossings, global minimum gain margin, and peak sensitivity Ms
- Digital quantization Limit Cycle Oscillation (LCO) criterion
- Three-track comparison (Theory vs POP+AC vs Time-Domain FRA) with physical
  deviation attribution (unmodeled delay, gain mismatch, HF aliasing/ESR)
"""

from __future__ import annotations

import cmath
from dataclasses import dataclass
import math
from typing import Any, Callable, Mapping, Sequence

from .errors import ValidationError

Number = float | complex
Poly = list[complex]


# ---------------------------------------------------------------------------
# Exact polynomial arithmetic (descending powers: [c_n, c_{n-1}, ..., c_0])
# ---------------------------------------------------------------------------


def _as_complex_list(coeffs: Sequence[Number], *, name: str = "coeffs") -> list[complex]:
    if not coeffs:
        raise ValidationError(f"Polynomial '{name}' cannot be empty")
    out: list[complex] = []
    for item in coeffs:
        val = complex(item)
        if not (math.isfinite(val.real) and math.isfinite(val.imag)):
            raise ValidationError(f"Polynomial '{name}' contains non-finite coefficient", value=repr(item))
        out.append(val)
    return out


def _is_real_poly(coeffs: Sequence[Number], tol: float = 1e-13) -> bool:
    return all(abs(complex(c).imag) <= tol for c in coeffs)


def _clean_coeffs(coeffs: Sequence[complex], tol: float = 1e-13) -> list[float] | list[complex]:
    if _is_real_poly(coeffs, tol=tol):
        return [float(c.real) for c in coeffs]
    return [complex(c) for c in coeffs]


def poly_trim(coeffs: Sequence[Number], tol: float = 1e-14) -> list[float] | list[complex]:
    """Strip leading coefficients whose magnitude is <= tol (preserving [0.0] if all zero)."""
    vals = _as_complex_list(coeffs)
    scale = max((abs(c) for c in vals), default=0.0)
    threshold = tol * max(1.0, scale)
    idx = 0
    while idx < len(vals) - 1 and abs(vals[idx]) <= threshold:
        idx += 1
    trimmed = vals[idx:]
    if len(trimmed) == 1 and abs(trimmed[0]) <= threshold:
        return [0.0]
    return _clean_coeffs(trimmed)


def poly_add(a: Sequence[Number], b: Sequence[Number]) -> list[float] | list[complex]:
    """Add two descending-power polynomials."""
    va = _as_complex_list(a, name="a")
    vb = _as_complex_list(b, name="b")
    n = max(len(va), len(vb))
    pa = [0j] * (n - len(va)) + va
    pb = [0j] * (n - len(vb)) + vb
    return poly_trim([x + y for x, y in zip(pa, pb)])


def poly_sub(a: Sequence[Number], b: Sequence[Number]) -> list[float] | list[complex]:
    """Subtract descending-power polynomial b from a."""
    va = _as_complex_list(a, name="a")
    vb = _as_complex_list(b, name="b")
    n = max(len(va), len(vb))
    pa = [0j] * (n - len(va)) + va
    pb = [0j] * (n - len(vb)) + vb
    return poly_trim([x - y for x, y in zip(pa, pb)])


def poly_scale(a: Sequence[Number], factor: Number) -> list[float] | list[complex]:
    """Multiply a polynomial by a scalar."""
    va = _as_complex_list(a, name="a")
    k = complex(factor)
    return poly_trim([c * k for c in va])


def poly_mul(a: Sequence[Number], b: Sequence[Number]) -> list[float] | list[complex]:
    """Multiply two descending-power polynomials via exact convolution."""
    va = _as_complex_list(a, name="a")
    vb = _as_complex_list(b, name="b")
    out = [0j] * (len(va) + len(vb) - 1)
    for i, ca in enumerate(va):
        if ca == 0j:
            continue
        for j, cb in enumerate(vb):
            out[i + j] += ca * cb
    return poly_trim(out)


def poly_pow(base: Sequence[Number], exponent: int) -> list[float] | list[complex]:
    """Raise a descending-power polynomial to a non-negative integer power."""
    if exponent < 0:
        raise ValidationError("Polynomial exponent must be non-negative", exponent=exponent)
    result: list[float] | list[complex] = [1.0]
    factor = list(base)
    exp = exponent
    while exp > 0:
        if exp & 1:
            result = poly_mul(result, factor)
        exp >>= 1
        if exp:
            factor = poly_mul(factor, factor)
    return result


def poly_deriv(coeffs: Sequence[Number]) -> list[float] | list[complex]:
    """Compute the first derivative of a descending-power polynomial."""
    vals = _as_complex_list(coeffs)
    degree = len(vals) - 1
    if degree <= 0:
        return [0.0]
    deriv = [vals[i] * (degree - i) for i in range(degree)]
    return poly_trim(deriv)


def poly_eval(coeffs: Sequence[Number], x: Number) -> complex:
    """Evaluate a descending-power polynomial at x using Horner's method."""
    vals = _as_complex_list(coeffs)
    z = complex(x)
    acc = 0j
    for c in vals:
        acc = acc * z + c
    return acc


def _horner_val_and_deriv(monic: Sequence[complex], x: complex) -> tuple[complex, complex]:
    """Evaluate P(x) and P'(x) simultaneously via nested Horner's rule."""
    p = monic[0]
    dp = 0j
    for c in monic[1:]:
        dp = dp * x + p
        p = p * x + c
    return p, dp


def _poly_eval_abs(monic: Sequence[complex], x: complex) -> float:
    """Evaluate sum(|c_k| * |x|^{n-k}) for relative residual normalization."""
    ax = abs(x)
    acc = 0.0
    for c in monic:
        acc = acc * ax + abs(c)
    return acc


def poly_roots(
    coeffs: Sequence[Number],
    *,
    max_iter: int = 1000,
    tol: float = 1e-12,
) -> list[complex]:
    """Find all complex roots of a polynomial via Aberth-Ehrlich iteration.

    Handles degree 0/1/2 analytically, strips exact zero roots cleanly, and uses
    asymmetric Cauchy-bound initialization with cubic-order Aberth-Ehrlich
    simultaneous updates (with fallback restart on rare stagnation).
    """
    trimmed = [complex(c) for c in poly_trim(coeffs)]
    if len(trimmed) <= 1:
        return []
    is_real = _is_real_poly(trimmed)
    lead = trimmed[0]
    if abs(lead) == 0.0:
        return []
    monic = [c / lead for c in trimmed]

    # Factor out exact zero roots cleanly (trailing zero coefficients).
    roots: list[complex] = []
    while len(monic) > 1 and abs(monic[-1]) <= 1e-15:
        roots.append(0j)
        monic.pop()

    deg = len(monic) - 1
    if deg == 0:
        return roots
    if deg == 1:
        roots.append(-monic[1])
        return _finalize_roots(roots, is_real, trimmed)
    if deg == 2:
        b = monic[1]
        c = monic[2]
        disc = cmath.sqrt(b * b - 4.0 * c)
        # Avoid catastrophic cancellation in quadratic formula.
        if (b.real * disc.real + b.imag * disc.imag) >= 0.0:
            q = -0.5 * (b + disc)
        else:
            q = -0.5 * (b - disc)
        r1 = q if abs(q) > 0.0 else 0j
        r2 = (c / q) if abs(q) > 0.0 else 0j
        roots.extend([r1, r2])
        return _finalize_roots(roots, is_real, trimmed)

    # Compute root radius estimate: geometric mean of |c_0| clamped within Cauchy bound.
    cauchy = 1.0 + max(abs(c) for c in monic[1:])
    geom = abs(monic[-1]) ** (1.0 / deg) if abs(monic[-1]) > 0.0 else 1.0
    base_radius = min(cauchy, max(0.25, geom))
    # Shift center to centroid (-a_{n-1} / n) for faster convergence on clustered roots.
    centroid = -monic[1] / deg

    converged_roots: list[complex] | None = None
    best_roots: list[complex] | None = None
    best_residual = math.inf

    for attempt in range(3):
        radius = base_radius * (1.0 if attempt == 0 else (0.618 if attempt == 1 else 1.732))
        phase_offset = 0.1234567 + 0.517 * attempt
        z = [
            centroid + radius * cmath.exp(1j * (2.0 * math.pi * k / deg + phase_offset))
            for k in range(deg)
        ]

        converged = False
        for _ in range(max_iter):
            max_step = 0.0
            max_rel_res = 0.0
            for i in range(deg):
                zi = z[i]
                p_val, dp_val = _horner_val_and_deriv(monic, zi)
                denom_scale = max(1.0, _poly_eval_abs(monic, zi))
                rel_res = abs(p_val) / denom_scale
                if rel_res > max_rel_res:
                    max_rel_res = rel_res
                if abs(p_val) <= tol * denom_scale * 1e-2:
                    continue

                if abs(dp_val) < 1e-30:
                    # Near multiple root stationary point: tiny perturbation.
                    w = 1e-7 * cmath.exp(1j * (i + 0.37))
                else:
                    newton = p_val / dp_val
                    sum_inv = 0j
                    for j in range(deg):
                        if j == i:
                            continue
                        diff = zi - z[j]
                        if abs(diff) > 1e-30:
                            sum_inv += 1.0 / diff
                    denom = 1.0 - newton * sum_inv
                    if abs(denom) < 1e-30:
                        w = newton * 0.5
                    else:
                        w = newton / denom
                    # Damp unusually huge steps for numerical stability.
                    limit = max(10.0 * cauchy, 10.0 * abs(zi) + 1.0)
                    if abs(w) > limit:
                        w = w * (limit / abs(w))

                z[i] = zi - w
                step_rel = abs(w) / max(1.0, abs(zi))
                if step_rel > max_step:
                    max_step = step_rel

            if max_step < tol or max_rel_res < tol:
                converged = True
                break

        res = max(
            abs(poly_eval(monic, r)) / max(1.0, _poly_eval_abs(monic, r))
            for r in z
        )
        if res < best_residual:
            best_residual = res
            best_roots = list(z)
        if converged and res < max(1e-7, tol * 1e4):
            converged_roots = list(z)
            break

    chosen = converged_roots if converged_roots is not None else best_roots
    if chosen is None or not all(math.isfinite(r.real) and math.isfinite(r.imag) for r in chosen):
        raise ValidationError("Polynomial root finder failed to converge", coeffs=[repr(c) for c in coeffs])
    if best_residual > 1e-4:
        raise ValidationError(
            "Polynomial root finder did not meet residual tolerance",
            max_relative_residual=best_residual,
            degree=deg,
        )
    roots.extend(chosen)
    return _finalize_roots(roots, is_real, trimmed)


def _finalize_roots(roots: list[complex], is_real_poly: bool, orig_poly: Sequence[complex]) -> list[complex]:
    cleaned: list[complex] = []
    for r in roots:
        if is_real_poly and abs(r.imag) < 1e-9 * max(1.0, abs(r.real)):
            real_cand = complex(r.real, 0.0)
            if abs(poly_eval(orig_poly, real_cand)) <= max(1e-11, 10.0 * abs(poly_eval(orig_poly, r))):
                r = real_cand
        if abs(r.real) < 1e-14:
            r = complex(0.0, r.imag)
        if abs(r.imag) < 1e-14:
            r = complex(r.real, 0.0)
        cleaned.append(r)
    # Deterministic ordering: descending real part, then descending imag part.
    cleaned.sort(key=lambda z: (-round(z.real, 12), -round(z.imag, 12)))
    return cleaned


# ---------------------------------------------------------------------------
# Continuous (S) and Discrete (Z) Rational Transfer Functions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TransferFunctionS:
    """Continuous-time rational transfer function H(s) = (num(s)/den(s)) * exp(-s*delay_s).

    Coefficients are ordered in descending powers of s: [b_m, ..., b_1, b_0].
    """

    num: tuple[float, ...]
    den: tuple[float, ...]
    delay_s: float = 0.0

    def __init__(self, num: Sequence[float], den: Sequence[float], delay_s: float = 0.0) -> None:
        n_trim = poly_trim([float(x) for x in num])
        d_trim = poly_trim([float(x) for x in den])
        if all(abs(c) == 0.0 for c in d_trim):
            raise ValidationError("Denominator polynomial cannot be identically zero")
        if not math.isfinite(delay_s) or delay_s < 0.0:
            raise ValidationError("delay_s must be finite and non-negative", delay_s=delay_s)
        object.__setattr__(self, "num", tuple(float(complex(c).real) for c in n_trim))
        object.__setattr__(self, "den", tuple(float(complex(c).real) for c in d_trim))
        object.__setattr__(self, "delay_s", float(delay_s))

    def eval_s(self, s: complex) -> complex:
        d_val = poly_eval(self.den, s)
        if abs(d_val) == 0.0:
            return complex(math.inf, 0.0)
        val = poly_eval(self.num, s) / d_val
        if self.delay_s != 0.0:
            val *= cmath.exp(-s * self.delay_s)
        return val

    def eval_freq(self, freq_hz: float) -> complex:
        return self.eval_s(1j * 2.0 * math.pi * float(freq_hz))

    def __call__(self, freq_hz: float) -> complex:
        return self.eval_freq(freq_hz)

    def poles(self) -> list[complex]:
        return poly_roots(self.den)

    def zeros(self) -> list[complex]:
        return poly_roots(self.num)

    def dc_gain(self) -> float | None:
        if abs(self.den[-1]) <= 1e-15:
            return None
        return float(self.num[-1] / self.den[-1])

    def series(self, other: "TransferFunctionS") -> "TransferFunctionS":
        num = [float(complex(c).real) for c in poly_mul(self.num, other.num)]
        den = [float(complex(c).real) for c in poly_mul(self.den, other.den)]
        return TransferFunctionS(num, den, delay_s=self.delay_s + other.delay_s)

    def __mul__(self, other: "TransferFunctionS") -> "TransferFunctionS":
        return self.series(other)

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": "s",
            "num": list(self.num),
            "den": list(self.den),
            "delay_s": self.delay_s,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TransferFunctionS":
        return cls(
            num=data["num"],
            den=data["den"],
            delay_s=float(data.get("delay_s", 0.0)),
        )


@dataclass(frozen=True)
class TransferFunctionZ:
    """Discrete-time rational transfer function H(z) = (num(z)/den(z)) * z^(-delay_samples).

    Coefficients are ordered in descending powers of z: [b_m, ..., b_1, b_0].
    """

    num: tuple[float, ...]
    den: tuple[float, ...]
    ts: float
    delay_samples: int = 0

    def __init__(
        self,
        num: Sequence[float],
        den: Sequence[float],
        ts: float,
        delay_samples: int = 0,
    ) -> None:
        if not math.isfinite(ts) or ts <= 0.0:
            raise ValidationError("Sample period ts must be finite and > 0", ts=ts)
        if not isinstance(delay_samples, int) or delay_samples < 0:
            raise ValidationError("delay_samples must be a non-negative integer", delay_samples=delay_samples)
        n_trim = poly_trim([float(x) for x in num])
        d_trim = poly_trim([float(x) for x in den])
        if all(abs(c) == 0.0 for c in d_trim):
            raise ValidationError("Denominator polynomial cannot be identically zero")
        # Normalize so leading denominator coefficient is 1.0.
        lead = float(complex(d_trim[0]).real)
        n_norm = tuple(float(complex(c).real) / lead for c in n_trim)
        d_norm = tuple(float(complex(c).real) / lead for c in d_trim)
        object.__setattr__(self, "num", n_norm)
        object.__setattr__(self, "den", d_norm)
        object.__setattr__(self, "ts", float(ts))
        object.__setattr__(self, "delay_samples", int(delay_samples))

    @property
    def fs_hz(self) -> float:
        return 1.0 / self.ts

    @property
    def nyquist_hz(self) -> float:
        return 0.5 / self.ts

    @classmethod
    def from_z_inv(
        cls,
        b_coeffs: Sequence[float],
        a_coeffs: Sequence[float],
        ts: float,
        delay_samples: int = 0,
    ) -> "TransferFunctionZ":
        """Construct H(z) from negative-power coefficients:
        H(z) = (b0 + b1*z^-1 + ...) / (a0 + a1*z^-1 + ...) * z^(-delay_samples).
        """
        if not b_coeffs or not a_coeffs:
            raise ValidationError("b_coeffs and a_coeffs must be non-empty")
        b = [float(x) for x in b_coeffs]
        a = [float(x) for x in a_coeffs]
        if abs(a[0]) == 0.0:
            raise ValidationError("Leading denominator coefficient a0 cannot be zero")
        order = max(len(b) - 1, len(a) - 1)
        num_z = b + [0.0] * (order - (len(b) - 1))
        den_z = a + [0.0] * (order - (len(a) - 1))
        return cls(num_z, den_z, ts=ts, delay_samples=delay_samples)

    def to_z_inv(self) -> tuple[list[float], list[float]]:
        """Return (b_coeffs, a_coeffs) in ascending powers of z^-1 (normalized so a0=1).

        Note: delay_samples is kept separate (not folded into leading zeros of b_coeffs).
        """
        deg_n = len(self.num) - 1
        deg_d = len(self.den) - 1
        order = max(deg_n, deg_d)
        # Pad on the left so index 0 corresponds to z^order (i.e. z^0 after dividing by z^order).
        b = [0.0] * (order - deg_n) + list(self.num)
        a = [0.0] * (order - deg_d) + list(self.den)
        if abs(a[0]) == 0.0:
            raise ValidationError("Non-causal transfer function cannot be expressed in causal z^-1 form")
        scale = a[0]
        return [x / scale for x in b], [x / scale for x in a]

    def effective_num_den(self) -> tuple[list[float], list[float]]:
        """Return (num, den) in descending powers of z with delay_samples absorbed into den."""
        den_eff = list(self.den) + [0.0] * self.delay_samples
        return list(self.num), den_eff

    def eval_z(self, z: complex) -> complex:
        d_val = poly_eval(self.den, z)
        if abs(d_val) == 0.0:
            return complex(math.inf, 0.0)
        val = poly_eval(self.num, z) / d_val
        if self.delay_samples > 0:
            val *= z ** (-self.delay_samples)
        return val

    def eval_freq(self, freq_hz: float) -> complex:
        z = cmath.exp(1j * 2.0 * math.pi * float(freq_hz) * self.ts)
        return self.eval_z(z)

    def __call__(self, freq_hz: float) -> complex:
        return self.eval_freq(freq_hz)

    def poles(self) -> list[complex]:
        _, den_eff = self.effective_num_den()
        return poly_roots(den_eff)

    def zeros(self) -> list[complex]:
        return poly_roots(self.num)

    def dc_gain(self) -> float | None:
        d1 = poly_eval(self.den, 1.0)
        if abs(d1) <= 1e-14:
            return None
        return float((poly_eval(self.num, 1.0) / d1).real)

    def series(self, other: "TransferFunctionZ") -> "TransferFunctionZ":
        if abs(self.ts - other.ts) > 1e-9 * max(self.ts, other.ts):
            raise ValidationError(
                "Cannot cascade discrete transfer functions with different sample periods",
                ts_a=self.ts,
                ts_b=other.ts,
            )
        num = [float(complex(c).real) for c in poly_mul(self.num, other.num)]
        den = [float(complex(c).real) for c in poly_mul(self.den, other.den)]
        return TransferFunctionZ(
            num,
            den,
            ts=self.ts,
            delay_samples=self.delay_samples + other.delay_samples,
        )

    def __mul__(self, other: "TransferFunctionZ") -> "TransferFunctionZ":
        return self.series(other)

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": "z",
            "num": list(self.num),
            "den": list(self.den),
            "ts": self.ts,
            "fs_hz": self.fs_hz,
            "delay_samples": self.delay_samples,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TransferFunctionZ":
        return cls(
            num=data["num"],
            den=data["den"],
            ts=float(data["ts"]),
            delay_samples=int(data.get("delay_samples", 0)),
        )


# ---------------------------------------------------------------------------
# Continuous-to-Discrete Conversions & Sampled-Data Buck Plant
# ---------------------------------------------------------------------------


def _bilinear_poly_subst(coeffs: Sequence[float], degree_max: int, k: float) -> list[float]:
    """Substitute s = k*(z-1)/(z+1) and multiply by (z+1)^degree_max."""
    m = len(coeffs) - 1
    acc: list[float] | list[complex] = [0.0]
    for idx, c in enumerate(coeffs):
        if c == 0.0:
            continue
        p = m - idx
        term = poly_mul(poly_pow([1.0, -1.0], p), poly_pow([1.0, 1.0], degree_max - p))
        term = poly_scale(term, c * (k ** p))
        acc = poly_add(acc, term)
    return [float(complex(x).real) for x in acc]


def discretize_tustin(
    tf_s: TransferFunctionS,
    ts: float,
    prewarp_hz: float | None = None,
) -> TransferFunctionZ:
    """Discretize H(s) via Tustin (bilinear) transform with optional frequency prewarping."""
    if not math.isfinite(ts) or ts <= 0.0:
        raise ValidationError("Sample period ts must be positive", ts=ts)
    if prewarp_hz is not None:
        if not math.isfinite(prewarp_hz) or prewarp_hz <= 0.0 or prewarp_hz >= 0.5 / ts:
            raise ValidationError(
                "prewarp_hz must be strictly between 0 and Nyquist (fs/2)",
                prewarp_hz=prewarp_hz,
                nyquist_hz=0.5 / ts,
            )
        wp = 2.0 * math.pi * prewarp_hz
        k = wp / math.tan(0.5 * wp * ts)
    else:
        k = 2.0 / ts

    deg_max = max(len(tf_s.num) - 1, len(tf_s.den) - 1)
    num_z = _bilinear_poly_subst(tf_s.num, deg_max, k)
    den_z = _bilinear_poly_subst(tf_s.den, deg_max, k)
    delay_samples = int(round(tf_s.delay_s / ts)) if tf_s.delay_s > 0.0 else 0
    return TransferFunctionZ(num_z, den_z, ts=ts, delay_samples=delay_samples)


def discretize_backward_euler(tf_s: TransferFunctionS, ts: float) -> TransferFunctionZ:
    """Discretize H(s) via Backward Euler substitution s = (z - 1) / (ts * z)."""
    if not math.isfinite(ts) or ts <= 0.0:
        raise ValidationError("Sample period ts must be positive", ts=ts)

    def _subst(coeffs: Sequence[float], deg_max: int) -> list[float]:
        m = len(coeffs) - 1
        acc: list[float] | list[complex] = [0.0]
        for idx, c in enumerate(coeffs):
            if c == 0.0:
                continue
            p = m - idx
            # Multiply by (ts * z)^deg_max -> c * ts^(deg_max - p) * (z - 1)^p * z^(deg_max - p)
            z_pow = [1.0] + [0.0] * (deg_max - p)
            term = poly_mul(poly_pow([1.0, -1.0], p), z_pow)
            term = poly_scale(term, c * (ts ** (deg_max - p)))
            acc = poly_add(acc, term)
        return [float(complex(x).real) for x in acc]

    deg_max = max(len(tf_s.num) - 1, len(tf_s.den) - 1)
    num_z = _subst(tf_s.num, deg_max)
    den_z = _subst(tf_s.den, deg_max)
    delay_samples = int(round(tf_s.delay_s / ts)) if tf_s.delay_s > 0.0 else 0
    return TransferFunctionZ(num_z, den_z, ts=ts, delay_samples=delay_samples)


def buck_plant_s(
    vin: float,
    l_h: float,
    c_f: float,
    esr_ohm: float,
    r_load: float,
    delay_s: float = 0.0,
) -> TransferFunctionS:
    """Continuous-time duty-to-output transfer function G_vd(s) of a CCM Buck converter."""
    if vin <= 0.0 or l_h <= 0.0 or c_f <= 0.0 or r_load <= 0.0 or esr_ohm < 0.0:
        raise ValidationError(
            "Invalid Buck plant parameters",
            vin=vin,
            l_h=l_h,
            c_f=c_f,
            esr_ohm=esr_ohm,
            r_load=r_load,
        )
    num = [vin * esr_ohm * c_f, vin]
    den = [l_h * c_f * (1.0 + esr_ohm / r_load), (l_h / r_load) + esr_ohm * c_f, 1.0]
    return TransferFunctionS(num, den, delay_s=delay_s)


def zoh_factor(freq_hz: float, ts: float) -> complex:
    """Exact frequency-domain Zero-Order Hold factor (1 - exp(-s*Ts)) / (s*Ts)."""
    s = 1j * 2.0 * math.pi * float(freq_hz)
    x = s * ts
    if abs(x) < 1e-12:
        return 1.0 - 0.5 * x + (x * x) / 6.0
    return (1.0 - cmath.exp(-x)) / x


def zoh_freq_response(
    tf_s: TransferFunctionS,
    freqs_hz: Sequence[float],
    ts: float,
    delay_s: float = 0.0,
) -> list[complex]:
    """Evaluate continuous-frequency sampled-data approximation:
    H_sd(jw) = H(jw) * ((1 - exp(-jw*Ts)) / (jw*Ts)) * exp(-jw*delay_s).
    """
    out: list[complex] = []
    for f in freqs_hz:
        s = 1j * 2.0 * math.pi * float(f)
        val = tf_s.eval_s(s) * zoh_factor(f, ts)
        if delay_s != 0.0:
            val *= cmath.exp(-s * delay_s)
        out.append(val)
    return out


def _mat_mul_3x3(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [
        [
            a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j]
            for j in range(3)
        ]
        for i in range(3)
    ]


def _mat_exp_3x3(m: list[list[float]]) -> list[list[float]]:
    """High-accuracy 3x3 matrix exponential via scaling-and-squaring Taylor series."""
    norm = max(sum(abs(x) for x in row) for row in m)
    s = max(0, int(math.ceil(math.log2(norm / 0.25)))) if norm > 0.25 else 0
    scale = 2.0 ** (-s)
    ms = [[x * scale for x in row] for row in m]

    res = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    term = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    for k in range(1, 24):
        term = _mat_mul_3x3(term, ms)
        inv_k = 1.0 / k
        term = [[x * inv_k for x in row] for row in term]
        max_entry = 0.0
        for i in range(3):
            for j in range(3):
                res[i][j] += term[i][j]
                if abs(term[i][j]) > max_entry:
                    max_entry = abs(term[i][j])
        if max_entry < 1e-16:
            break

    for _ in range(s):
        res = _mat_mul_3x3(res, res)
    return res


def _zoh_ab_2x2(
    a_mat: tuple[tuple[float, float], tuple[float, float]],
    b_vec: tuple[float, float],
    dt: float,
) -> tuple[tuple[tuple[float, float], tuple[float, float]], tuple[float, float]]:
    """Compute (Ad, Bd) = expm([[A, B], [0, 0]] * dt) for a 2-state linear system."""
    aug = [
        [a_mat[0][0] * dt, a_mat[0][1] * dt, b_vec[0] * dt],
        [a_mat[1][0] * dt, a_mat[1][1] * dt, b_vec[1] * dt],
        [0.0, 0.0, 0.0],
    ]
    exp_aug = _mat_exp_3x3(aug)
    ad = ((exp_aug[0][0], exp_aug[0][1]), (exp_aug[1][0], exp_aug[1][1]))
    bd = (exp_aug[0][2], exp_aug[1][2])
    return ad, bd


def _ss2_num_poly(
    ad: tuple[tuple[float, float], tuple[float, float]],
    bd: tuple[float, float],
    c_out: tuple[float, float],
) -> list[float]:
    """Numerator polynomial C * adj(z*I - Ad) * Bd in descending powers [n1, n0]."""
    a11, a12 = ad[0]
    a21, a22 = ad[1]
    b1, b2 = bd
    c1, c2 = c_out
    n1 = c1 * b1 + c2 * b2
    n0 = c1 * (-a22 * b1 + a12 * b2) + c2 * (a21 * b1 - a11 * b2)
    return [n1, n0]


def zoh_buck_plant_z(
    vin: float,
    l_h: float,
    c_f: float,
    esr_ohm: float,
    r_load: float,
    ts: float,
    delay_s: float = 0.0,
) -> TransferFunctionZ:
    """Exact state-space ZOH discretization of CCM Buck duty-to-output plant G_vd(z).

    Supports arbitrary non-negative computation/DPWM delay_s (both integer and
    fractional multiples of Ts) via exact modified ZOH state-space integration:
      x[n+1] = Ad*x[n] + B0*u[n-k] + B1*u[n-k-1]
    """
    if vin <= 0.0 or l_h <= 0.0 or c_f <= 0.0 or r_load <= 0.0 or esr_ohm < 0.0:
        raise ValidationError(
            "Invalid Buck plant parameters",
            vin=vin,
            l_h=l_h,
            c_f=c_f,
            esr_ohm=esr_ohm,
            r_load=r_load,
        )
    if not math.isfinite(ts) or ts <= 0.0:
        raise ValidationError("Sample period ts must be positive", ts=ts)
    if not math.isfinite(delay_s) or delay_s < 0.0:
        raise ValidationError("delay_s must be finite and non-negative", delay_s=delay_s)

    alpha = r_load / (r_load + esr_ohm)
    a_mat = (
        (-alpha * esr_ohm / l_h, -alpha / l_h),
        (alpha / c_f, -alpha / (r_load * c_f)),
    )
    b_vec = (vin / l_h, 0.0)
    c_out = (alpha * esr_ohm, alpha)

    ad, bd = _zoh_ab_2x2(a_mat, b_vec, ts)
    tr_ad = ad[0][0] + ad[1][1]
    det_ad = ad[0][0] * ad[1][1] - ad[0][1] * ad[1][0]
    den_z = [1.0, -tr_ad, det_ad]

    delay_ratio = delay_s / ts
    k_int = int(math.floor(delay_ratio + 1e-12))
    frac = delay_ratio - k_int
    if frac < 1e-11:
        frac = 0.0
    elif frac > 1.0 - 1e-11:
        k_int += 1
        frac = 0.0

    if frac == 0.0:
        num_z = _ss2_num_poly(ad, bd, c_out)
        return TransferFunctionZ(num_z, den_z, ts=ts, delay_samples=k_int)

    # Fractional delay m = frac in (0, 1):
    # B0 = integral_0^{(1-m)Ts} exp(A*tau)*B dtau; B1 = Bd - B0
    _, b0 = _zoh_ab_2x2(a_mat, b_vec, (1.0 - frac) * ts)
    b1 = (bd[0] - b0[0], bd[1] - b0[1])
    num0 = _ss2_num_poly(ad, b0, c_out)
    num1 = _ss2_num_poly(ad, b1, c_out)
    # G(z) = z^{-(k+1)} * (num0(z)*z + num1(z)) / den_z(z)
    num_total = poly_add(num0 + [0.0], num1)
    return TransferFunctionZ(
        [float(complex(x).real) for x in num_total],
        den_z,
        ts=ts,
        delay_samples=k_int + 1,
    )


# ---------------------------------------------------------------------------
# Closed-Loop Stability Analysis (Z-plane & S-plane)
# ---------------------------------------------------------------------------


def _z_pole_metrics(p: complex, ts: float) -> dict[str, Any]:
    mag = abs(p)
    angle_rad = cmath.phase(p)
    angle_deg = math.degrees(angle_rad)
    if mag <= 1e-15:
        return {
            "real": float(p.real),
            "imag": float(p.imag),
            "mag": 0.0,
            "angle_deg": 0.0,
            "fn_hz": None,
            "zeta": 1.0,
        }
    s_eq = cmath.log(p) / ts
    wn = abs(s_eq)
    fn_hz = wn / (2.0 * math.pi)
    zeta = (-s_eq.real / wn) if wn > 1e-15 else 1.0
    return {
        "real": float(p.real),
        "imag": float(p.imag),
        "mag": float(mag),
        "angle_deg": float(angle_deg),
        "fn_hz": float(fn_hz),
        "zeta": float(zeta),
    }


def _s_pole_metrics(p: complex) -> dict[str, Any]:
    wn = abs(p)
    fn_hz = wn / (2.0 * math.pi)
    zeta = (-p.real / wn) if wn > 1e-15 else (1.0 if p.real <= 0.0 else -1.0)
    return {
        "real": float(p.real),
        "imag": float(p.imag),
        "wn_rad_s": float(wn),
        "fn_hz": float(fn_hz),
        "zeta": float(zeta),
    }


def closed_loop_z(plant_z: TransferFunctionZ, ctrl_z: TransferFunctionZ) -> dict[str, Any]:
    """Compute closed-loop Z-plane characteristic polynomial, all poles, and stability.

    Assumes unity negative feedback: T_cl(z) = L(z) / (1 + L(z)), L(z) = plant_z * ctrl_z.
    """
    loop_z = plant_z.series(ctrl_z)
    num_ol, den_ol = loop_z.effective_num_den()
    char_poly = [float(complex(c).real) for c in poly_add(den_ol, num_ol)]
    poles = poly_roots(char_poly)
    details = [_z_pole_metrics(p, loop_z.ts) for p in poles]
    max_pole_mag = max((abs(p) for p in poles), default=0.0)
    is_stable = bool(poles) and max_pole_mag < (1.0 - 1e-12)
    closed_tf = TransferFunctionZ(num_ol, char_poly, ts=loop_z.ts, delay_samples=0)
    return {
        "domain": "z",
        "ts": loop_z.ts,
        "fs_hz": loop_z.fs_hz,
        "char_poly": char_poly,
        "closed_loop_tf": closed_tf,
        "open_loop_tf": loop_z,
        "poles": poles,
        "pole_details": details,
        "max_pole_mag": float(max_pole_mag),
        "stability_margin": float(1.0 - max_pole_mag),
        "is_stable": is_stable,
        "damping_ratios": [d["zeta"] for d in details],
        "natural_freqs_hz": [d["fn_hz"] for d in details],
    }


def closed_loop_s(plant_s: TransferFunctionS, ctrl_s: TransferFunctionS) -> dict[str, Any]:
    """Compute closed-loop S-plane characteristic polynomial, all poles, and stability.

    Assumes unity negative feedback: T_cl(s) = L(s) / (1 + L(s)), L(s) = plant_s * ctrl_s.
    """
    loop_s = plant_s.series(ctrl_s)
    char_poly = [float(complex(c).real) for c in poly_add(loop_s.den, loop_s.num)]
    poles = poly_roots(char_poly)
    details = [_s_pole_metrics(p) for p in poles]
    max_real_part = max((p.real for p in poles), default=-math.inf)
    is_stable = bool(poles) and max_real_part < -1e-12
    closed_tf = TransferFunctionS(loop_s.num, char_poly, delay_s=loop_s.delay_s)
    return {
        "domain": "s",
        "char_poly": char_poly,
        "closed_loop_tf": closed_tf,
        "open_loop_tf": loop_s,
        "poles": poles,
        "pole_details": details,
        "max_real_part": float(max_real_part),
        "is_stable": is_stable,
        "delay_s": loop_s.delay_s,
        "damping_ratios": [d["zeta"] for d in details],
        "natural_freqs_hz": [d["fn_hz"] for d in details],
    }


# ---------------------------------------------------------------------------
# Frequency-Domain Bode Evaluation & Stability Margins
# ---------------------------------------------------------------------------


def _as_freq_callable(
    tf_or_callable: TransferFunctionS | TransferFunctionZ | Callable[[float], complex],
) -> Callable[[float], complex]:
    if isinstance(tf_or_callable, (TransferFunctionS, TransferFunctionZ)):
        return tf_or_callable.eval_freq
    if callable(tf_or_callable):
        return tf_or_callable
    raise ValidationError("Expected TransferFunctionS, TransferFunctionZ, or callable(freq_hz)")


def _unwrap_phases_deg(wrapped_deg: Sequence[float]) -> list[float]:
    if not wrapped_deg:
        return []
    out = [float(wrapped_deg[0])]
    for raw in wrapped_deg[1:]:
        prev = out[-1]
        # Shift raw by multiples of 360 to minimize step from prev.
        delta = ((float(raw) - prev + 180.0) % 360.0) - 180.0
        out.append(prev + delta)
    return out


def _wrap_deg(angle_deg: float) -> float:
    val = ((angle_deg + 180.0) % 360.0) - 180.0
    if val <= -180.0:
        val += 360.0
    return val


def _refine_bisect_log(
    fn: Callable[[float], float],
    f_lo: float,
    f_hi: float,
    v_lo: float,
    v_hi: float,
    iterations: int = 24,
) -> float:
    """Refine a bracketed sign change in log-frequency space."""
    lo_l = math.log10(f_lo)
    hi_l = math.log10(f_hi)
    a, b = lo_l, hi_l
    fa, fb = v_lo, v_hi
    if abs(fa) <= 1e-12:
        return f_lo
    if abs(fb) <= 1e-12:
        return f_hi
    for _ in range(iterations):
        mid = 0.5 * (a + b)
        fm = fn(10.0 ** mid)
        if not math.isfinite(fm):
            break
        if abs(fm) < 1e-9 or abs(b - a) < 1e-9:
            return 10.0 ** mid
        if (fa > 0.0 and fm > 0.0) or (fa < 0.0 and fm < 0.0):
            a, fa = mid, fm
        else:
            b, fb = mid, fm
    return 10.0 ** (0.5 * (a + b))


def bode_eval(
    tf_or_callable: TransferFunctionS | TransferFunctionZ | Callable[[float], complex],
    freqs_hz: Sequence[float],
) -> dict[str, Any]:
    """Evaluate exact Bode magnitude/phase, all 0 dB gain crossings, all -180 deg
    phase crossings, global minimum GM, and peak sensitivity Ms = max|1/(1+T)|.
    """
    if not freqs_hz:
        raise ValidationError("freqs_hz cannot be empty")
    freqs = sorted(float(f) for f in freqs_hz)
    if any(not math.isfinite(f) or f <= 0.0 for f in freqs):
        raise ValidationError("All frequencies in freqs_hz must be finite and > 0")

    fn = _as_freq_callable(tf_or_callable)
    responses: list[complex] = []
    mag_lin: list[float] = []
    mag_db: list[float] = []
    phase_wrapped: list[float] = []
    sens_mag: list[float] = []

    for f in freqs:
        h = complex(fn(f))
        responses.append(h)
        m = abs(h)
        mag_lin.append(m)
        mag_db.append(20.0 * math.log10(max(m, 1e-300)))
        phase_wrapped.append(math.degrees(cmath.phase(h)))
        denom = abs(1.0 + h)
        sens_mag.append((1.0 / denom) if denom > 1e-15 else math.inf)

    phase_unwrapped = _unwrap_phases_deg(phase_wrapped)

    # Peak sensitivity Ms = max |1 / (1 + T(jw))|
    ms_idx = max(range(len(sens_mag)), key=lambda i: sens_mag[i])
    ms_val = float(sens_mag[ms_idx])
    ms_db = 20.0 * math.log10(ms_val) if math.isfinite(ms_val) and ms_val > 0.0 else math.inf
    ms_freq_hz = freqs[ms_idx]

    # 1) All 0 dB gain crossings (log-freq interpolation + exact bisection refinement)
    gain_crossings: list[dict[str, Any]] = []
    seen_fc: list[float] = []
    for i in range(len(freqs) - 1):
        m0, m1 = mag_db[i], mag_db[i + 1]
        if (m0 >= 0.0 > m1) or (m0 <= 0.0 < m1) or (m0 == 0.0):
            f0, f1 = freqs[i], freqs[i + 1]
            if m0 == 0.0:
                fc = f0
                ph_u = phase_unwrapped[i]
            else:
                fc = _refine_bisect_log(
                    lambda f: 20.0 * math.log10(max(abs(complex(fn(f))), 1e-300)),
                    f0,
                    f1,
                    m0,
                    m1,
                )
                # Keep unwrapped branch continuous with segment endpoints.
                h_fc = complex(fn(fc))
                ph_raw = math.degrees(cmath.phase(h_fc))
                frac = (math.log10(fc) - math.log10(f0)) / max(1e-15, math.log10(f1) - math.log10(f0))
                ph_interp = phase_unwrapped[i] + frac * (phase_unwrapped[i + 1] - phase_unwrapped[i])
                ph_u = ph_interp + (((ph_raw - ph_interp + 180.0) % 360.0) - 180.0)
            if any(abs(fc - prev) <= 1e-6 * max(fc, prev) for prev in seen_fc):
                continue
            seen_fc.append(fc)
            slope_sign = "falling" if m1 < m0 else "rising"
            pm_deg = 180.0 + ph_u
            gain_crossings.append(
                {
                    "freq_hz": float(fc),
                    "phase_unwrapped_deg": float(ph_u),
                    "phase_wrapped_deg": float(_wrap_deg(ph_u)),
                    "pm_deg": float(pm_deg),
                    "direction": slope_sign,
                }
            )
    # Check exact 0 dB on last point if not already recorded.
    if mag_db[-1] == 0.0 and not any(abs(freqs[-1] - prev) <= 1e-6 * freqs[-1] for prev in seen_fc):
        ph_u = phase_unwrapped[-1]
        gain_crossings.append(
            {
                "freq_hz": float(freqs[-1]),
                "phase_unwrapped_deg": float(ph_u),
                "phase_wrapped_deg": float(_wrap_deg(ph_u)),
                "pm_deg": float(180.0 + ph_u),
                "direction": "falling" if len(mag_db) > 1 and mag_db[-1] < mag_db[-2] else "flat",
            }
        )

    # Primary crossover: highest-frequency falling 0 dB crossing (or last crossing if none falling).
    falling = [c for c in gain_crossings if c["direction"] == "falling"]
    primary_gc = falling[-1] if falling else (gain_crossings[-1] if gain_crossings else None)
    fc_hz = primary_gc["freq_hz"] if primary_gc else None
    pm_deg = primary_gc["pm_deg"] if primary_gc else None

    # 2) All odd-180 deg phase crossings (-180, -540, +180, ...) & global minimum GM
    phase_crossings: list[dict[str, Any]] = []
    seen_pc: list[float] = []
    for i in range(len(freqs) - 1):
        p0, p1 = phase_unwrapped[i], phase_unwrapped[i + 1]
        if p0 == p1:
            continue
        p_lo, p_hi = (p0, p1) if p0 < p1 else (p1, p0)
        # Find all integers k such that (2k + 1) * 180 lies in [p_lo, p_hi].
        k_start = math.ceil((p_lo / 180.0 - 1.0) / 2.0)
        k_end = math.floor((p_hi / 180.0 - 1.0) / 2.0)
        f0, f1 = freqs[i], freqs[i + 1]
        l0, l1 = math.log10(f0), math.log10(f1)
        for k in range(k_start, k_end + 1):
            target_deg = (2 * k + 1) * 180.0
            frac = (target_deg - p0) / (p1 - p0)
            if not (0.0 <= frac <= 1.0):
                continue

            def _phase_err(freq: float, _p0: float = p0, _p1: float = p1, _t: float = target_deg) -> float:
                h_val = complex(fn(freq))
                ph_raw = math.degrees(cmath.phase(h_val))
                fr = (math.log10(freq) - l0) / max(1e-15, l1 - l0)
                est = _p0 + fr * (_p1 - _p0)
                unwrapped = est + (((ph_raw - est + 180.0) % 360.0) - 180.0)
                return unwrapped - _t

            f_pc = _refine_bisect_log(_phase_err, f0, f1, p0 - target_deg, p1 - target_deg)
            if any(abs(f_pc - prev) <= 1e-6 * max(f_pc, prev) for prev in seen_pc):
                continue
            seen_pc.append(f_pc)
            m_pc = 20.0 * math.log10(max(abs(complex(fn(f_pc))), 1e-300))
            gm_val = -m_pc
            phase_crossings.append(
                {
                    "freq_hz": float(f_pc),
                    "target_phase_deg": float(target_deg),
                    "mag_db": float(m_pc),
                    "gm_db": float(gm_val),
                }
            )

    phase_crossings.sort(key=lambda item: item["freq_hz"])
    if phase_crossings:
        min_gm_entry = min(phase_crossings, key=lambda item: item["gm_db"])
        gm_db: float | None = min_gm_entry["gm_db"]
        gm_freq_hz: float | None = min_gm_entry["freq_hz"]
    else:
        gm_db = None
        gm_freq_hz = None

    return {
        "freqs_hz": freqs,
        "mag_lin": mag_lin,
        "mag_db": mag_db,
        "phase_wrapped_deg": phase_wrapped,
        "phase_unwrapped_deg": phase_unwrapped,
        "phase_deg": phase_unwrapped,
        "gain_crossings": gain_crossings,
        "fc_hz": fc_hz,
        "pm_deg": pm_deg,
        "phase_crossings": phase_crossings,
        "gm_db": gm_db,
        "gm_freq_hz": gm_freq_hz,
        "Ms": ms_val,
        "Ms_db": float(ms_db),
        "Ms_freq_hz": float(ms_freq_hz),
        "sensitivity_peak": ms_val,
    }


# ---------------------------------------------------------------------------
# Limit Cycle Oscillation (LCO) Quantization Criterion
# ---------------------------------------------------------------------------


def lco_criterion(
    vout: float,
    vin: float,
    adc_bits: int,
    adc_vref: float,
    dpwm_bits: int,
    *,
    integrator_gain: float | None = None,
    eff_gain: float = 1.0,
) -> dict[str, Any]:
    """Evaluate Peterchev & Sanders Limit Cycle Oscillation (LCO) necessary conditions.

    Static no-LCO resolution condition (Buck):
      q_dpwm = Vin / 2^dpwm_bits  <  q_adc = Vref_adc / (2^adc_bits * eff_gain)
    """
    if vin <= 0.0 or vout <= 0.0 or adc_vref <= 0.0 or eff_gain <= 0.0:
        raise ValidationError(
            "vin, vout, adc_vref, and eff_gain must be strictly positive",
            vin=vin,
            vout=vout,
            adc_vref=adc_vref,
            eff_gain=eff_gain,
        )
    if adc_bits < 1 or dpwm_bits < 1:
        raise ValidationError("adc_bits and dpwm_bits must be >= 1", adc_bits=adc_bits, dpwm_bits=dpwm_bits)

    q_dpwm = vin / (2.0 ** dpwm_bits)
    q_adc = adc_vref / ((2.0 ** adc_bits) * eff_gain)
    lco_free_necessary = q_dpwm < q_adc
    margin_ratio = q_adc / q_dpwm
    margin_bits = math.log2(margin_ratio) if margin_ratio > 0.0 else -math.inf

    min_dpwm_bits = int(math.floor(math.log2(vin / q_adc))) + 1
    recommended_dpwm_bits = min_dpwm_bits + 1  # >= 2x (1 extra bit) safety margin

    recommendations: list[str] = []
    if not lco_free_necessary:
        recommendations.append(
            f"DPWM resolution ({q_dpwm * 1e3:.3f} mV/LSB) is coarser than or equal to ADC resolution "
            f"({q_adc * 1e3:.3f} mV/LSB); LCO is expected. Increase dpwm_bits from {dpwm_bits} to at least "
            f"{min_dpwm_bits} (recommended >= {recommended_dpwm_bits} for >=2x margin) or enable HRPWM/dithering."
        )
    elif margin_ratio < 2.0:
        recommendations.append(
            f"Static no-LCO condition holds (q_adc/q_dpwm = {margin_ratio:.2f}x), but margin is tight (<2x). "
            f"Consider dpwm_bits >= {recommended_dpwm_bits} or 1-2 bit sigma-delta dithering."
        )
    else:
        recommendations.append(
            f"Static no-LCO resolution condition satisfied with {margin_ratio:.2f}x ({margin_bits:.2f} bits) margin."
        )

    integrator_ok: bool | None = None
    if integrator_gain is not None:
        if integrator_gain <= 0.0:
            integrator_ok = False
            recommendations.append(
                "Integral gain must be strictly positive (0 < Ki) to eliminate steady-state quantization error "
                "and settle inside the zero-error ADC bin."
            )
        else:
            integrator_ok = True
            # Practical check: single-LSB error step into integrator should move DPWM by < 1 LSB
            # to avoid dynamic multi-bin oscillation.
            if integrator_gain >= 1.0:
                recommendations.append(
                    f"Integrator gain ({integrator_gain:.4g}) is high (>=1 LSB/LSB/cycle); verify dynamic "
                    "no-LCO condition in transient simulation with quantization enabled."
                )

    duty_nominal = vout / vin
    return {
        "vout": float(vout),
        "vin": float(vin),
        "duty_nominal": float(duty_nominal),
        "adc_bits": int(adc_bits),
        "adc_vref": float(adc_vref),
        "dpwm_bits": int(dpwm_bits),
        "eff_gain": float(eff_gain),
        "q_dpwm_v": float(q_dpwm),
        "q_adc_v": float(q_adc),
        "lco_free_necessary": bool(lco_free_necessary),
        "margin_ratio": float(margin_ratio),
        "margin_bits": float(margin_bits),
        "min_dpwm_bits": int(min_dpwm_bits),
        "recommended_dpwm_bits": int(recommended_dpwm_bits),
        "integrator_gain": integrator_gain,
        "integrator_ok": integrator_ok,
        "recommendations": recommendations,
    }


# ---------------------------------------------------------------------------
# Three-Track Comparison & Physical Deviation Attribution
# ---------------------------------------------------------------------------


def _normalize_bode_track(track: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if isinstance(track, Mapping):
        if "points" in track and "freqs_hz" not in track:
            rows = sorted(track["points"], key=lambda r: float(r["freq_hz"]))
            freqs = [float(r["freq_hz"]) for r in rows]
            mags = [float(r["mag_db"]) for r in rows]
            phases = _unwrap_phases_deg([float(r["phase_deg"]) for r in rows])
        else:
            freqs = [float(x) for x in track["freqs_hz"]]
            mags = [float(x) for x in track["mag_db"]]
            if "phase_unwrapped_deg" in track:
                phases = [float(x) for x in track["phase_unwrapped_deg"]]
            elif "phase_deg" in track:
                phases = _unwrap_phases_deg([float(x) for x in track["phase_deg"]])
            else:
                phases = _unwrap_phases_deg([float(x) for x in track["phase_wrapped_deg"]])
        fc_hz = track.get("fc_hz")
        pm_deg = track.get("pm_deg")
        gm_db = track.get("gm_db")
    else:
        rows = sorted(track, key=lambda r: float(r["freq_hz"]))
        freqs = [float(r["freq_hz"]) for r in rows]
        mags = [float(r["mag_db"]) for r in rows]
        phases = _unwrap_phases_deg([float(r["phase_deg"]) for r in rows])
        fc_hz = None
        pm_deg = None
        gm_db = None

    if len(freqs) != len(mags) or len(freqs) != len(phases) or len(freqs) < 2:
        raise ValidationError("Each Bode track must have matching arrays with at least 2 frequency points")

    order = sorted(range(len(freqs)), key=lambda i: freqs[i])
    return {
        "freqs_hz": [freqs[i] for i in order],
        "mag_db": [mags[i] for i in order],
        "phase_deg": [phases[i] for i in order],
        "fc_hz": fc_hz,
        "pm_deg": pm_deg,
        "gm_db": gm_db,
    }


def _interp_log_x(xs: Sequence[float], ys: Sequence[float], x_query: float) -> float:
    """Linearly interpolate y(x) in log10(x) space."""
    if x_query <= xs[0]:
        return ys[0]
    if x_query >= xs[-1]:
        return ys[-1]
    # Binary search
    lo, hi = 0, len(xs) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if xs[mid] <= x_query:
            lo = mid
        else:
            hi = mid
    l0 = math.log10(xs[lo])
    l1 = math.log10(xs[hi])
    lq = math.log10(x_query)
    frac = (lq - l0) / max(1e-15, l1 - l0)
    return ys[lo] + frac * (ys[hi] - ys[lo])


def _compare_pair(
    ref_name: str,
    ref: dict[str, Any],
    meas_name: str,
    meas: dict[str, Any],
    *,
    fmin_hz: float | None = None,
    fmax_hz: float | None = None,
) -> dict[str, Any]:
    lo = max(ref["freqs_hz"][0], meas["freqs_hz"][0])
    hi = min(ref["freqs_hz"][-1], meas["freqs_hz"][-1])
    if fmin_hz is not None:
        lo = max(lo, float(fmin_hz))
    if fmax_hz is not None:
        hi = min(hi, float(fmax_hz))
    if hi <= lo:
        raise ValidationError(
            "Tracks have no overlapping frequency range",
            ref=ref_name,
            meas=meas_name,
            overlap_lo=lo,
            overlap_hi=hi,
        )

    # Align on the measured track's frequencies inside overlap (or union if sparse).
    cand = [f for f in meas["freqs_hz"] if lo * (1.0 - 1e-12) <= f <= hi * (1.0 + 1e-12)]
    if len(cand) < 2:
        cand = sorted(
            {
                f
                for f in (*ref["freqs_hz"], *meas["freqs_hz"])
                if lo * (1.0 - 1e-12) <= f <= hi * (1.0 + 1e-12)
            }
        )
    if len(cand) < 2:
        cand = [lo, hi]

    mag_ref = [_interp_log_x(ref["freqs_hz"], ref["mag_db"], f) for f in cand]
    mag_meas = [_interp_log_x(meas["freqs_hz"], meas["mag_db"], f) for f in cand]
    ph_ref = [_interp_log_x(ref["freqs_hz"], ref["phase_deg"], f) for f in cand]
    ph_meas = [_interp_log_x(meas["freqs_hz"], meas["phase_deg"], f) for f in cand]

    # Remove any global 360-deg branch offset between unwrapped phases at low frequency.
    low_diff = ph_meas[0] - ph_ref[0]
    branch_shift = round(low_diff / 360.0) * 360.0
    if branch_shift != 0.0:
        ph_meas = [p - branch_shift for p in ph_meas]

    d_mag = [m - r for m, r in zip(mag_meas, mag_ref)]
    d_ph = [m - r for m, r in zip(ph_meas, ph_ref)]

    n = len(cand)
    rms_mag = math.sqrt(sum(d * d for d in d_mag) / n)
    max_mag = max(abs(d) for d in d_mag)
    mean_mag = sum(d_mag) / n
    std_mag = math.sqrt(sum((d - mean_mag) ** 2 for d in d_mag) / n)

    rms_ph = math.sqrt(sum(d * d for d in d_ph) / n)
    max_ph = max(abs(d) for d in d_ph)
    mean_ph = sum(d_ph) / n

    # Physical attribution 1: Unmodeled transport/computation delay (d_ph(f) ~= -360 * f * delta_td)
    sum_ff = sum(f * f for f in cand)
    sum_fdp = sum(f * dp for f, dp in zip(cand, d_ph))
    slope_zero = sum_fdp / sum_ff if sum_ff > 0.0 else 0.0
    delta_td_s = -slope_zero / 360.0
    delta_td_ns = delta_td_s * 1e9

    pred_ph = [slope_zero * f for f in cand]
    ss_res = sum((dp - pr) ** 2 for dp, pr in zip(d_ph, pred_ph))
    ss_tot = sum(dp * dp for dp in d_ph)
    delay_r2 = (1.0 - ss_res / ss_tot) if ss_tot > 1e-12 else 0.0
    residual_ph_rms = math.sqrt(ss_res / n)

    # Physical attribution 2: Constant gain mismatch
    gain_ratio = 10.0 ** (mean_mag / 20.0)

    # Physical attribution 3: High-frequency discrepancy (upper third vs lower half)
    split_lo = max(1, n // 2)
    split_hi = max(split_lo, (2 * n) // 3)
    lf_mag_rms = math.sqrt(sum((d - mean_mag) ** 2 for d in d_mag[:split_lo]) / split_lo)
    hf_mag_rms = math.sqrt(sum((d - mean_mag) ** 2 for d in d_mag[split_hi:]) / max(1, n - split_hi))
    lf_ph_resid = math.sqrt(sum((d_ph[i] - pred_ph[i]) ** 2 for i in range(split_lo)) / split_lo)
    hf_ph_resid = math.sqrt(
        sum((d_ph[i] - pred_ph[i]) ** 2 for i in range(split_hi, n)) / max(1, n - split_hi)
    )

    attributions: list[dict[str, Any]] = []
    if (rms_ph > 0.5 or max_ph > 1.5) and delay_r2 >= 0.75 and abs(delta_td_ns) >= 1.0:
        direction = "more" if delta_td_ns > 0.0 else "less"
        attributions.append(
            {
                "category": "unmodeled_delay",
                "severity": "high" if max_ph > 10.0 else "medium",
                "summary": (
                    f"Linear phase slope (R^2={delay_r2:.3f}) indicates {meas_name} has "
                    f"{abs(delta_td_ns):.1f} ns {direction} delay than {ref_name} "
                    f"(e.g., ADC/computation pipeline, DPWM shadow update, or driver dead-time)."
                ),
                "metrics": {
                    "delta_td_ns": float(delta_td_ns),
                    "delay_r2": float(delay_r2),
                    "residual_phase_rms_deg": float(residual_ph_rms),
                },
            }
        )

    if abs(mean_mag) > 0.5 and std_mag <= max(0.5, 0.5 * abs(mean_mag)):
        attributions.append(
            {
                "category": "gain_mismatch",
                "severity": "high" if abs(mean_mag) > 2.0 else "medium",
                "summary": (
                    f"Flat magnitude offset of {mean_mag:+.2f} dB (factor {gain_ratio:.3f}x, std={std_mag:.2f} dB) "
                    "points to feedback divider, ADC/DPWM scaling, or modulator gain mismatch."
                ),
                "metrics": {
                    "gain_offset_db": float(mean_mag),
                    "gain_ratio": float(gain_ratio),
                    "mag_std_db": float(std_mag),
                },
            }
        )

    if (hf_mag_rms > max(1.0, 2.0 * lf_mag_rms)) or (hf_ph_resid > max(5.0, 2.0 * lf_ph_resid)):
        attributions.append(
            {
                "category": "high_freq_effects",
                "severity": "medium",
                "summary": (
                    f"Upper-band discrepancy (HF mag RMS={hf_mag_rms:.2f} dB vs LF={lf_mag_rms:.2f} dB; "
                    f"HF phase residual={hf_ph_resid:.2f} deg vs LF={lf_ph_resid:.2f} deg) suggests "
                    "ESR zero shift, sampling aliasing, ZOH roll-off, or quantization effects."
                ),
                "metrics": {
                    "lf_mag_rms_db": float(lf_mag_rms),
                    "hf_mag_rms_db": float(hf_mag_rms),
                    "lf_phase_resid_deg": float(lf_ph_resid),
                    "hf_phase_resid_deg": float(hf_ph_resid),
                },
            }
        )

    if not attributions:
        attributions.append(
            {
                "category": "aligned",
                "severity": "info",
                "summary": (
                    f"{meas_name} closely matches {ref_name} across {lo:.1f} Hz - {hi:.1f} Hz "
                    f"(RMS mag {rms_mag:.2f} dB, RMS phase {rms_ph:.2f} deg)."
                ),
                "metrics": {"rms_mag_db": float(rms_mag), "rms_phase_deg": float(rms_ph)},
            }
        )

    delta_fc = (
        (meas["fc_hz"] - ref["fc_hz"])
        if (meas.get("fc_hz") is not None and ref.get("fc_hz") is not None)
        else None
    )
    delta_pm = (
        (meas["pm_deg"] - ref["pm_deg"])
        if (meas.get("pm_deg") is not None and ref.get("pm_deg") is not None)
        else None
    )
    delta_gm = (
        (meas["gm_db"] - ref["gm_db"])
        if (meas.get("gm_db") is not None and ref.get("gm_db") is not None)
        else None
    )

    return {
        "ref_track": ref_name,
        "meas_track": meas_name,
        "overlap_hz": [float(lo), float(hi)],
        "num_points": n,
        "rms_mag_db": float(rms_mag),
        "max_mag_db": float(max_mag),
        "mean_mag_db": float(mean_mag),
        "gain_offset_db": float(mean_mag),
        "gain_ratio": float(gain_ratio),
        "rms_phase_deg": float(rms_ph),
        "max_phase_deg": float(max_ph),
        "mean_phase_deg": float(mean_ph),
        "delta_td_ns": float(delta_td_ns),
        "delay_r2": float(delay_r2),
        "residual_phase_rms_deg": float(residual_ph_rms),
        "delta_fc_hz": float(delta_fc) if delta_fc is not None else None,
        "delta_pm_deg": float(delta_pm) if delta_pm is not None else None,
        "delta_gm_db": float(delta_gm) if delta_gm is not None else None,
        "attributions": attributions,
        "aligned_points": [
            {
                "freq_hz": float(cand[i]),
                "ref_mag_db": float(mag_ref[i]),
                "meas_mag_db": float(mag_meas[i]),
                "delta_mag_db": float(d_mag[i]),
                "ref_phase_deg": float(ph_ref[i]),
                "meas_phase_deg": float(ph_meas[i]),
                "delta_phase_deg": float(d_ph[i]),
            }
            for i in range(n)
        ],
    }


def compare_stability_tracks(
    theory: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    pop_ac: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    fra: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    *,
    fmin_hz: float | None = None,
    fmax_hz: float | None = None,
) -> dict[str, Any]:
    """Align and compare Track 3 (Theory), Track 1 (POP+AC), and Track 2 (FRA) Bode curves.

    Performs log-frequency interpolation on overlapping bands, quantifies RMS/max
    magnitude and phase discrepancies, and produces physical deviation attributions
    (including linear-phase delay estimation delta_td_ns, flat gain mismatch, and
    upper-band ESR/aliasing/quantization divergence).
    """
    t_norm = _normalize_bode_track(theory)
    comparisons: dict[str, Any] = {}
    tracks_present = ["theory"]

    p_norm = _normalize_bode_track(pop_ac) if pop_ac is not None else None
    f_norm = _normalize_bode_track(fra) if fra is not None else None

    if p_norm is not None:
        tracks_present.append("pop_ac")
        comparisons["theory_vs_pop_ac"] = _compare_pair(
            "theory", t_norm, "pop_ac", p_norm, fmin_hz=fmin_hz, fmax_hz=fmax_hz
        )
    if f_norm is not None:
        tracks_present.append("fra")
        comparisons["theory_vs_fra"] = _compare_pair(
            "theory", t_norm, "fra", f_norm, fmin_hz=fmin_hz, fmax_hz=fmax_hz
        )
    if p_norm is not None and f_norm is not None:
        comparisons["pop_ac_vs_fra"] = _compare_pair(
            "pop_ac", p_norm, "fra", f_norm, fmin_hz=fmin_hz, fmax_hz=fmax_hz
        )

    all_attributions: list[dict[str, Any]] = []
    for pair_key, result in comparisons.items():
        for attr in result["attributions"]:
            all_attributions.append({"pair": pair_key, **attr})

    summary = {
        pair_key: {
            "rms_mag_db": res["rms_mag_db"],
            "max_mag_db": res["max_mag_db"],
            "rms_phase_deg": res["rms_phase_deg"],
            "max_phase_deg": res["max_phase_deg"],
            "delta_td_ns": res["delta_td_ns"],
            "gain_offset_db": res["gain_offset_db"],
        }
        for pair_key, res in comparisons.items()
    }

    return {
        "tracks_present": tracks_present,
        "comparisons": comparisons,
        "summary": summary,
        "attributions": all_attributions,
    }


__all__ = [
    "TransferFunctionS",
    "TransferFunctionZ",
    "bode_eval",
    "buck_plant_s",
    "closed_loop_s",
    "closed_loop_z",
    "compare_stability_tracks",
    "discretize_backward_euler",
    "discretize_tustin",
    "lco_criterion",
    "poly_add",
    "poly_deriv",
    "poly_eval",
    "poly_mul",
    "poly_pow",
    "poly_roots",
    "poly_scale",
    "poly_sub",
    "poly_trim",
    "zoh_buck_plant_z",
    "zoh_factor",
    "zoh_freq_response",
]
