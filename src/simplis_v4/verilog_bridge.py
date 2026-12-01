"""L2 Digital Controller Single-Source Generator, Verilog Bridge & FRA Excitation (pure stdlib).

From a single JSON-serializable DigitalControllerSpec, derives strictly aligned
artifacts for all three v4 frequency/time-domain stability tracks:
  1. Track 3 (Analytical): TransferFunctionZ (exact Z-domain mathematical model)
  2. Track 1 (SIMPLIS POP+AC):
     - Native 8.40 DTF subcircuit (.SUBCKT + .ckt snippet) using verified
       simplis_discrete_time_filters.lb V2 primitives
     - Structured 8.40 SIMPLIS_SYSTEMDESIGNER recipe including exact
       SIMPLIS_SD_Bode_Probe_* wiring
  3. Track 2 (RTL Verilog-HDL + Time-Domain FRA):
     - Synthesizable/simulatable fixed-point Q-format Verilog-2001 module + testbench
     - Static syntax/elaboration check via 8.40's discovered iverilog.exe (no GUI)
     - SIMPLIS-compatible FRA excitation cards (multi-sine with Schroeder phases
       or stepped single-sine) + exact Lock-In DFT window metadata
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any, Mapping, Sequence

from .errors import ValidationError
from .io import load_json, write_json
from .runtime import resolve_runtime
from .stability import (
    TransferFunctionS,
    TransferFunctionZ,
    discretize_backward_euler,
    discretize_tustin,
    poly_mul,
    poly_roots,
    poly_trim,
)

_VERILOG_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_IVERILOG_DIAG_RE = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):\s*(?:(?P<severity>error|warning|sorry|note):\s*)?(?P<message>.+)$",
    re.IGNORECASE,
)


def _sanitize_ident(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", name.strip())
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"ctrl_{cleaned}"
    return cleaned


def _fmt_num(value: float) -> str:
    if abs(value) < 1e-15:
        return "0"
    return format(float(value), ".12g")


def _fmt_vlog_signed(value: int, width: int) -> str:
    if value < 0:
        return f"-{width}'sd{abs(value)}"
    return f"{width}'sd{value}"


# ---------------------------------------------------------------------------
# Single-Source Digital Controller Specification
# ---------------------------------------------------------------------------


@dataclass
class DigitalControllerSpec:
    """Single-source specification for a discrete-time / fixed-point digital controller.

    Transfer function in z^-1 form (before extra pipeline delay_samples):
      C(z) = (b0 + b1*z^-1 + b2*z^-2 + ...) / (a0 + a1*z^-1 + a2*z^-2 + ...) * z^(-delay_samples)
    Coefficients are normalized on init so a_coeffs[0] == 1.0.
    """

    name: str
    fs_hz: float
    b_coeffs: list[float]
    a_coeffs: list[float] = field(default_factory=lambda: [1.0])
    adc_bits: int = 12
    adc_vref: float = 3.3
    dpwm_bits: int = 12
    duty_min: float = 0.05
    duty_max: float = 0.90
    delay_samples: int = 0
    frac_bits: int = 12
    vref_target: float = 1.0
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValidationError("DigitalControllerSpec.name cannot be empty")
        self.name = self.name.strip()

        if not math.isfinite(self.fs_hz) or self.fs_hz <= 0.0:
            raise ValidationError("fs_hz must be finite and > 0", fs_hz=self.fs_hz)
        self.fs_hz = float(self.fs_hz)

        if not self.b_coeffs:
            raise ValidationError("b_coeffs cannot be empty")
        if not self.a_coeffs:
            raise ValidationError("a_coeffs cannot be empty")
        a0 = float(self.a_coeffs[0])
        if not math.isfinite(a0) or abs(a0) == 0.0:
            raise ValidationError("a_coeffs[0] must be finite and non-zero", a0=a0)
        b_list = [float(x) / a0 for x in self.b_coeffs]
        a_list = [float(x) / a0 for x in self.a_coeffs]
        if not all(math.isfinite(x) for x in (*b_list, *a_list)):
            raise ValidationError("Controller coefficients must all be finite")
        self.b_coeffs = b_list
        self.a_coeffs = a_list

        if self.adc_bits < 2 or self.dpwm_bits < 2:
            raise ValidationError("adc_bits and dpwm_bits must be >= 2", adc_bits=self.adc_bits, dpwm_bits=self.dpwm_bits)
        if not math.isfinite(self.adc_vref) or self.adc_vref <= 0.0:
            raise ValidationError("adc_vref must be finite and > 0", adc_vref=self.adc_vref)
        if not (0.0 <= self.duty_min < self.duty_max <= 1.0):
            raise ValidationError(
                "Must satisfy 0.0 <= duty_min < duty_max <= 1.0",
                duty_min=self.duty_min,
                duty_max=self.duty_max,
            )
        if self.delay_samples < 0:
            raise ValidationError("delay_samples must be >= 0", delay_samples=self.delay_samples)
        if self.frac_bits < 1:
            raise ValidationError("frac_bits must be >= 1", frac_bits=self.frac_bits)
        if not (0.0 <= self.vref_target <= self.adc_vref):
            raise ValidationError(
                "vref_target must be within [0, adc_vref]",
                vref_target=self.vref_target,
                adc_vref=self.adc_vref,
            )

        self.adc_bits = int(self.adc_bits)
        self.adc_vref = float(self.adc_vref)
        self.dpwm_bits = int(self.dpwm_bits)
        self.duty_min = float(self.duty_min)
        self.duty_max = float(self.duty_max)
        self.delay_samples = int(self.delay_samples)
        self.frac_bits = int(self.frac_bits)
        self.vref_target = float(self.vref_target)

    @property
    def ts_s(self) -> float:
        return 1.0 / self.fs_hz

    @property
    def order(self) -> int:
        return max(len(self.b_coeffs) - 1, len(self.a_coeffs) - 1)

    @property
    def module_name(self) -> str:
        return _sanitize_ident(self.name)

    @property
    def adc_max_code(self) -> int:
        return (1 << self.adc_bits) - 1

    @property
    def dpwm_max_code(self) -> int:
        return (1 << self.dpwm_bits) - 1

    @property
    def ref_code(self) -> int:
        return int(round((self.vref_target / self.adc_vref) * self.adc_max_code))

    @property
    def duty_min_code(self) -> int:
        return int(round(self.duty_min * self.dpwm_max_code))

    @property
    def duty_max_code(self) -> int:
        return int(round(self.duty_max * self.dpwm_max_code))

    @classmethod
    def from_pid(
        cls,
        kp: float,
        ki: float,
        kd: float,
        fs_hz: float,
        *,
        method: str = "tustin",
        name: str = "digital_pid",
        derivative_filter_hz: float | None = None,
        prewarp_hz: float | None = None,
        adc_bits: int = 12,
        adc_vref: float = 3.3,
        dpwm_bits: int = 12,
        duty_min: float = 0.05,
        duty_max: float = 0.90,
        delay_samples: int = 0,
        frac_bits: int = 12,
        vref_target: float = 1.0,
    ) -> "DigitalControllerSpec":
        """Build a DigitalControllerSpec from continuous PID gains (kp, ki, kd).

        Continuous form:
          C(s) = kp + ki/s + kd*s / (1 + tau_d*s)
        where tau_d = 1 / (2*pi*derivative_filter_hz) defaults to fs_hz / 4 when kd != 0.
        """
        if not math.isfinite(fs_hz) or fs_hz <= 0.0:
            raise ValidationError("fs_hz must be finite and > 0", fs_hz=fs_hz)
        ts = 1.0 / float(fs_hz)
        kp_f, ki_f, kd_f = float(kp), float(ki), float(kd)

        tau_d = 0.0
        if kd_f != 0.0:
            f_df = float(derivative_filter_hz) if derivative_filter_hz is not None else (0.25 * fs_hz)
            if not math.isfinite(f_df) or f_df <= 0.0:
                raise ValidationError("derivative_filter_hz must be positive", derivative_filter_hz=f_df)
            tau_d = 1.0 / (2.0 * math.pi * f_df)
            if ki_f != 0.0:
                num_s = [kp_f * tau_d + kd_f, kp_f + ki_f * tau_d, ki_f]
                den_s = [tau_d, 1.0, 0.0]
            else:
                num_s = [kp_f * tau_d + kd_f, kp_f]
                den_s = [tau_d, 1.0]
        elif ki_f != 0.0:
            num_s = [kp_f, ki_f]
            den_s = [1.0, 0.0]
        else:
            num_s = [kp_f]
            den_s = [1.0]

        tf_s = TransferFunctionS(num_s, den_s)
        method_norm = method.strip().lower()
        if method_norm == "tustin":
            tf_z = discretize_tustin(tf_s, ts, prewarp_hz=prewarp_hz)
        elif method_norm in {"backward_euler", "backward-euler", "be"}:
            tf_z = discretize_backward_euler(tf_s, ts)
        else:
            raise ValidationError(
                "Unsupported PID discretization method",
                method=method,
                supported=["tustin", "backward_euler"],
            )

        b_coeffs, a_coeffs = tf_z.to_z_inv()
        return cls(
            name=name,
            fs_hz=fs_hz,
            b_coeffs=b_coeffs,
            a_coeffs=a_coeffs,
            adc_bits=adc_bits,
            adc_vref=adc_vref,
            dpwm_bits=dpwm_bits,
            duty_min=duty_min,
            duty_max=duty_max,
            delay_samples=delay_samples,
            frac_bits=frac_bits,
            vref_target=vref_target,
            metadata={
                "source": "pid",
                "kp": kp_f,
                "ki": ki_f,
                "kd": kd_f,
                "method": method_norm,
                "derivative_filter_hz": (1.0 / (2.0 * math.pi * tau_d)) if tau_d > 0.0 else None,
                "prewarp_hz": prewarp_hz,
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "fs_hz": self.fs_hz,
            "b_coeffs": list(self.b_coeffs),
            "a_coeffs": list(self.a_coeffs),
            "adc_bits": self.adc_bits,
            "adc_vref": self.adc_vref,
            "dpwm_bits": self.dpwm_bits,
            "duty_min": self.duty_min,
            "duty_max": self.duty_max,
            "delay_samples": self.delay_samples,
            "frac_bits": self.frac_bits,
            "vref_target": self.vref_target,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DigitalControllerSpec":
        return cls(
            name=str(data["name"]),
            fs_hz=float(data["fs_hz"]),
            b_coeffs=[float(x) for x in data["b_coeffs"]],
            a_coeffs=[float(x) for x in data.get("a_coeffs", [1.0])],
            adc_bits=int(data.get("adc_bits", 12)),
            adc_vref=float(data.get("adc_vref", 3.3)),
            dpwm_bits=int(data.get("dpwm_bits", 12)),
            duty_min=float(data.get("duty_min", 0.05)),
            duty_max=float(data.get("duty_max", 0.90)),
            delay_samples=int(data.get("delay_samples", 0)),
            frac_bits=int(data.get("frac_bits", 12)),
            vref_target=float(data.get("vref_target", 1.0)),
            metadata=dict(data.get("metadata", {})),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> "DigitalControllerSpec":
        return cls.from_dict(json.loads(text))

    def save(self, path: str | Path) -> Path:
        return write_json(path, self.to_dict())

    @classmethod
    def load(cls, path: str | Path) -> "DigitalControllerSpec":
        return cls.from_dict(load_json(path))


# ---------------------------------------------------------------------------
# Generator 1: Exact Track 3 Z-Domain Mathematical TransferFunctionZ
# ---------------------------------------------------------------------------


def to_transfer_function_z(spec: DigitalControllerSpec) -> TransferFunctionZ:
    """Derive exact Track 3 TransferFunctionZ from DigitalControllerSpec."""
    return TransferFunctionZ.from_z_inv(
        spec.b_coeffs,
        spec.a_coeffs,
        ts=spec.ts_s,
        delay_samples=spec.delay_samples,
    )


# ---------------------------------------------------------------------------
# Generator 2: Fixed-Point Q-Format Verilog-2001 Module + Testbench (Track 2)
# ---------------------------------------------------------------------------


def generate_verilog_module(spec: DigitalControllerSpec) -> str:
    """Generate a clean, synthesizable/simulatable fixed-point Verilog-2001 module.

    Ports:
      clk, rst_n, adc_code, ref_code, duty_code, valid_out
    Implements the Direct Form I difference equation in signed Q-format fixed point
    with anti-windup saturation clamping to [duty_min, duty_max] and optional
    delay_samples output pipeline register.
    """
    mod = spec.module_name
    if not _VERILOG_IDENT_RE.match(mod):
        raise ValidationError("Invalid sanitized Verilog module name", name=mod)

    scale = 1 << spec.frac_bits
    b_fixed = [int(round(c * scale)) for c in spec.b_coeffs]
    a_fixed = [int(round(c * scale)) for c in spec.a_coeffs]  # a_fixed[0] == scale

    max_coeff_mag = max([abs(v) for v in (*b_fixed, *a_fixed)] + [scale])
    coeff_w = max(24, int(math.ceil(math.log2(max_coeff_mag + 2))) + 2)
    err_w = spec.adc_bits + 2  # signed error = ref_code - adc_code
    y_w = max(32, spec.dpwm_bits + spec.frac_bits + 8)
    acc_w = max(64, coeff_w + y_w + 4)

    duty_min_q = int(round(spec.duty_min * spec.dpwm_max_code * scale))
    duty_max_q = int(round(spec.duty_max * spec.dpwm_max_code * scale))
    round_bias = 1 << (spec.frac_bits - 1) if spec.frac_bits > 0 else 0

    n_b = len(b_fixed)
    n_a = len(a_fixed)

    lines: list[str] = [
        "`timescale 1ns/1ps",
        f"// Auto-generated by simplis_v4.verilog_bridge from DigitalControllerSpec '{spec.name}'",
        f"// fs_hz={_fmt_num(spec.fs_hz)} Hz, Ts={_fmt_num(spec.ts_s)} s, Q-format=Q{coeff_w - spec.frac_bits}.{spec.frac_bits}",
        f"// b_coeffs={spec.b_coeffs}",
        f"// a_coeffs={spec.a_coeffs}",
        f"// delay_samples={spec.delay_samples}, duty=[{spec.duty_min}, {spec.duty_max}]",
        f"module {mod} #(",
        f"    parameter ADC_BITS  = {spec.adc_bits},",
        f"    parameter DPWM_BITS = {spec.dpwm_bits},",
        f"    parameter FRAC_BITS = {spec.frac_bits}",
        ") (",
        "    input  wire                 clk,",
        "    input  wire                 rst_n,",
        "    input  wire [ADC_BITS-1:0]  adc_code,",
        "    input  wire [ADC_BITS-1:0]  ref_code,",
        "    output reg  [DPWM_BITS-1:0] duty_code,",
        "    output reg                  valid_out",
        ");",
        "",
        f"    localparam integer COEFF_W = {coeff_w};",
        f"    localparam integer ERR_W   = {err_w};",
        f"    localparam integer Y_W     = {y_w};",
        f"    localparam integer ACC_W   = {acc_w};",
        "",
        "    // Fixed-point Q-format IIR coefficients (scaled by 2^FRAC_BITS)",
    ]

    for k, val in enumerate(b_fixed):
        lines.append(
            f"    localparam signed [COEFF_W-1:0] B{k} = {_fmt_vlog_signed(val, coeff_w)}; // {_fmt_num(spec.b_coeffs[k])}"
        )
    for k in range(1, n_a):
        lines.append(
            f"    localparam signed [COEFF_W-1:0] A{k} = {_fmt_vlog_signed(a_fixed[k], coeff_w)}; // {_fmt_num(spec.a_coeffs[k])}"
        )

    lines.extend(
        [
            "",
            "    // Saturation bounds in Q(Y_W-FRAC_BITS, FRAC_BITS) and integer DPWM code",
            f"    localparam signed [ACC_W-1:0] DUTY_MIN_Q = {_fmt_vlog_signed(duty_min_q, acc_w)};",
            f"    localparam signed [ACC_W-1:0] DUTY_MAX_Q = {_fmt_vlog_signed(duty_max_q, acc_w)};",
            f"    localparam [DPWM_BITS-1:0]    DUTY_MIN_CODE = {spec.dpwm_bits}'d{spec.duty_min_code};",
            f"    localparam [DPWM_BITS-1:0]    DUTY_MAX_CODE = {spec.dpwm_bits}'d{spec.duty_max_code};",
            f"    localparam signed [ACC_W-1:0] ROUND_BIAS = {_fmt_vlog_signed(round_bias, acc_w)};",
            "",
            "    // Signed error: e[n] = ref_code - adc_code",
            "    wire signed [ERR_W-1:0] err_now;",
            "    assign err_now = $signed({2'b00, ref_code}) - $signed({2'b00, adc_code});",
            "",
        ]
    )

    # State delay registers
    if n_b > 1:
        lines.append("    // Error delay line: e[n-1] .. e[n-M]")
        for k in range(1, n_b):
            lines.append(f"    reg signed [ERR_W-1:0] e_d{k};")
        lines.append("")

    if n_a > 1:
        lines.append("    // Output delay line (Q-format): y[n-1] .. y[n-N]")
        for k in range(1, n_a):
            lines.append(f"    reg signed [Y_W-1:0] y_d{k};")
        lines.append("")

    # Explicit signed MAC terms in ACC_W to prevent width/sign pitfalls in Verilog-2001
    lines.append("    // Combinational MAC terms (all aligned to Q_FRAC_BITS)")
    lines.append("    wire signed [ACC_W-1:0] prod_b0;")
    lines.append("    assign prod_b0 = B0 * err_now;")
    for k in range(1, n_b):
        lines.append(f"    wire signed [ACC_W-1:0] prod_b{k};")
        lines.append(f"    assign prod_b{k} = B{k} * e_d{k};")
    for k in range(1, n_a):
        lines.append(f"    wire signed [ACC_W-1:0] prod_a{k};")
        lines.append(f"    assign prod_a{k} = (A{k} * y_d{k}) >>> FRAC_BITS;")

    b_sum = " + ".join(f"prod_b{k}" for k in range(n_b))
    a_sub = "".join(f" - prod_a{k}" for k in range(1, n_a))
    lines.extend(
        [
            "",
            "    wire signed [ACC_W-1:0] acc_raw;",
            f"    assign acc_raw = {b_sum}{a_sub};",
            "",
            "    reg signed [ACC_W-1:0] acc_clamped;",
            "    reg signed [ACC_W-1:0] duty_shifted;",
            "    reg [DPWM_BITS-1:0]    duty_next;",
            "",
            "    always @(*) begin",
            "        if (acc_raw > DUTY_MAX_Q) begin",
            "            acc_clamped = DUTY_MAX_Q;",
            "        end else if (acc_raw < DUTY_MIN_Q) begin",
            "            acc_clamped = DUTY_MIN_Q;",
            "        end else begin",
            "            acc_clamped = acc_raw;",
            "        end",
            "        duty_shifted = (acc_clamped + ROUND_BIAS) >>> FRAC_BITS;",
            "        if (duty_shifted > $signed({1'b0, DUTY_MAX_CODE})) begin",
            "            duty_next = DUTY_MAX_CODE;",
            "        end else if (duty_shifted < $signed({1'b0, DUTY_MIN_CODE})) begin",
            "            duty_next = DUTY_MIN_CODE;",
            "        end else begin",
            "            duty_next = duty_shifted[DPWM_BITS-1:0];",
            "        end",
            "    end",
            "",
        ]
    )

    if spec.delay_samples > 0:
        lines.append(f"    // Pipeline delay registers ({spec.delay_samples} extra cycle(s))")
        for idx in range(spec.delay_samples):
            lines.append(f"    reg [DPWM_BITS-1:0] pipe_duty_{idx};")
            lines.append(f"    reg                 pipe_valid_{idx};")
        lines.append("")

    # Sequential update
    lines.extend(
        [
            "    always @(posedge clk or negedge rst_n) begin",
            "        if (!rst_n) begin",
        ]
    )
    for k in range(1, n_b):
        lines.append(f"            e_d{k} <= {{ERR_W{{1'b0}}}};")
    for k in range(1, n_a):
        lines.append(f"            y_d{k} <= {{Y_W{{1'b0}}}};")
    for idx in range(spec.delay_samples):
        lines.append(f"            pipe_duty_{idx} <= DUTY_MIN_CODE;")
        lines.append(f"            pipe_valid_{idx} <= 1'b0;")
    lines.extend(
        [
            "            duty_code <= DUTY_MIN_CODE;",
            "            valid_out <= 1'b0;",
            "        end else begin",
        ]
    )

    # Shift error delay line
    for k in range(n_b - 1, 1, -1):
        lines.append(f"            e_d{k} <= e_d{k - 1};")
    if n_b > 1:
        lines.append("            e_d1 <= err_now;")

    # Shift output delay line (stores clamped Q-format output for anti-windup)
    for k in range(n_a - 1, 1, -1):
        lines.append(f"            y_d{k} <= y_d{k - 1};")
    if n_a > 1:
        lines.append("            y_d1 <= acc_clamped[Y_W-1:0];")

    if spec.delay_samples == 0:
        lines.append("            duty_code <= duty_next;")
        lines.append("            valid_out <= 1'b1;")
    else:
        lines.append("            pipe_duty_0 <= duty_next;")
        lines.append("            pipe_valid_0 <= 1'b1;")
        for idx in range(1, spec.delay_samples):
            lines.append(f"            pipe_duty_{idx} <= pipe_duty_{idx - 1};")
            lines.append(f"            pipe_valid_{idx} <= pipe_valid_{idx - 1};")
        last_idx = spec.delay_samples - 1
        lines.append(f"            duty_code <= pipe_duty_{last_idx};")
        lines.append(f"            valid_out <= pipe_valid_{last_idx};")

    lines.extend(
        [
            "        end",
            "    end",
            "",
            "endmodule",
            "",
        ]
    )
    return "\n".join(lines)


def generate_verilog_tb(spec: DigitalControllerSpec, *, step_cycles: int = 20) -> str:
    """Generate a self-checking Verilog-2001 testbench for the generated controller module."""
    mod = spec.module_name
    half_period_ns = max(1, int(round(0.5 * spec.ts_s * 1e9)))
    ref_code = spec.ref_code
    adc_low = max(0, ref_code - max(1, spec.adc_max_code // 16))
    adc_high = min(spec.adc_max_code, ref_code + max(1, spec.adc_max_code // 16))

    lines = [
        "`timescale 1ns/1ps",
        f"// Self-checking testbench for {mod}",
        f"module tb_{mod};",
        f"    localparam integer ADC_BITS  = {spec.adc_bits};",
        f"    localparam integer DPWM_BITS = {spec.dpwm_bits};",
        f"    localparam integer FRAC_BITS = {spec.frac_bits};",
        f"    localparam [DPWM_BITS-1:0] DUTY_MIN_CODE = {spec.dpwm_bits}'d{spec.duty_min_code};",
        f"    localparam [DPWM_BITS-1:0] DUTY_MAX_CODE = {spec.dpwm_bits}'d{spec.duty_max_code};",
        "",
        "    reg                  clk;",
        "    reg                  rst_n;",
        "    reg  [ADC_BITS-1:0]  adc_code;",
        "    reg  [ADC_BITS-1:0]  ref_code;",
        "    wire [DPWM_BITS-1:0] duty_code;",
        "    wire                 valid_out;",
        "    integer              cyc;",
        "    integer              errors;",
        "",
        f"    {mod} #(",
        "        .ADC_BITS(ADC_BITS),",
        "        .DPWM_BITS(DPWM_BITS),",
        "        .FRAC_BITS(FRAC_BITS)",
        "    ) dut (",
        "        .clk(clk),",
        "        .rst_n(rst_n),",
        "        .adc_code(adc_code),",
        "        .ref_code(ref_code),",
        "        .duty_code(duty_code),",
        "        .valid_out(valid_out)",
        "    );",
        "",
        f"    always #{half_period_ns} clk = ~clk;",
        "",
        "    initial begin",
        "        clk = 1'b0;",
        "        rst_n = 1'b0;",
        f"        ref_code = {spec.adc_bits}'d{ref_code};",
        f"        adc_code = {spec.adc_bits}'d{ref_code};",
        "        errors = 0;",
        "",
        "        repeat (3) @(posedge clk);",
        "        rst_n = 1'b1;",
        "",
        "        // Apply positive error step (Vout below Vref)",
        f"        adc_code = {spec.adc_bits}'d{adc_low};",
        f"        for (cyc = 0; cyc < {step_cycles}; cyc = cyc + 1) begin",
        "            @(posedge clk);",
        "            #1;",
        "            if (valid_out) begin",
        "                if (duty_code < DUTY_MIN_CODE || duty_code > DUTY_MAX_CODE) begin",
        '                    $display("FAIL: duty_code=%0d out of bounds [%0d, %0d]", duty_code, DUTY_MIN_CODE, DUTY_MAX_CODE);',
        "                    errors = errors + 1;",
        "                end",
        "            end",
        "        end",
        "",
        "        // Apply negative error step (Vout above Vref)",
        f"        adc_code = {spec.adc_bits}'d{adc_high};",
        f"        for (cyc = 0; cyc < {step_cycles}; cyc = cyc + 1) begin",
        "            @(posedge clk);",
        "            #1;",
        "            if (valid_out) begin",
        "                if (duty_code < DUTY_MIN_CODE || duty_code > DUTY_MAX_CODE) begin",
        '                    $display("FAIL: duty_code=%0d out of bounds [%0d, %0d]", duty_code, DUTY_MIN_CODE, DUTY_MAX_CODE);',
        "                    errors = errors + 1;",
        "                end",
        "            end",
        "        end",
        "",
        "        if (errors == 0 && valid_out === 1'b1) begin",
        f'            $display("PASS: tb_{mod} completed with duty_code=%0d", duty_code);',
        "        end else begin",
        f'            $display("FAIL: tb_{mod} errors=%0d valid_out=%b", errors, valid_out);',
        "        end",
        "        $finish;",
        "    end",
        "endmodule",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Generator 3: SIMPLIS 8.40 Native DTF Subcircuit & .ckt Snippet (Track 1)
# ---------------------------------------------------------------------------


def _factor_real_poly_biquads(coeffs: Sequence[float]) -> tuple[float, list[list[float]], list[list[float]]]:
    """Factor a real polynomial in descending powers into (gain, quad_factors, lin_factors).

    Each quadratic factor is [1.0, c1, c0] (z^2 + c1*z + c0).
    Each linear factor is [1.0, c0] (z + c0).
    """
    trimmed = [float(complex(c).real) for c in poly_trim(coeffs)]
    if len(trimmed) <= 1:
        return (trimmed[0] if trimmed else 0.0), [], []
    gain = trimmed[0]
    roots = poly_roots(trimmed)

    quads: list[list[float]] = []
    reals: list[float] = []
    used = [False] * len(roots)
    for i, r in enumerate(roots):
        if used[i]:
            continue
        if abs(r.imag) <= 1e-8:
            used[i] = True
            reals.append(float(r.real))
        else:
            # Find closest conjugate partner
            best_j = -1
            best_dist = math.inf
            conj_r = r.conjugate()
            for j in range(i + 1, len(roots)):
                if used[j]:
                    continue
                d = abs(roots[j] - conj_r)
                if d < best_dist:
                    best_dist = d
                    best_j = j
            used[i] = True
            if best_j >= 0:
                used[best_j] = True
                r2 = roots[best_j]
                c1 = -(r.real + r2.real)
                c0 = (r * r2).real
                quads.append([1.0, float(c1), float(c0)])
            else:
                reals.append(float(r.real))

    reals.sort(reverse=True)
    lins: list[list[float]] = []
    idx = 0
    while idx + 1 < len(reals):
        r1, r2 = reals[idx], reals[idx + 1]
        quads.append([1.0, -(r1 + r2), r1 * r2])
        idx += 2
    if idx < len(reals):
        lins.append([1.0, -reals[idx]])
    return gain, quads, lins


def _build_dtf_sections(spec: DigitalControllerSpec) -> list[dict[str, Any]]:
    """Decompose DigitalControllerSpec into authentic SIMPLIS 8.40 DTF V2 sections.

    Verified from D:\\SIMetrix840\\support\\models\\simplis_discrete_time_filters.lb:
      - SIMPLIS_DTF_1POLE_FILTER_Y__V2 (OUT CLK_OUT IN CLK_IN RTN):
          H(z) = (N1*z + N0) / (z + D0) = (N1 + N0*z^-1) / (1 + D0*z^-1)
      - SIMPLIS_DTF_2POLE_FILTER_Y__V2 (OUT CLK_OUT IN CLK_IN RTN):
          H(z) = (N2*z^2 + N1*z + N0) / (z^2 + D1*z + D0)
               = (N2 + N1*z^-1 + N0*z^-2) / (1 + D1*z^-1 + D0*z^-2)
      - SIMPLIS_DTF_UNIT_DELAY_Y__V2 (OUT CLK_OUT IN CLK_IN RTN):
          H(z) = z^-1
      - SIMPLIS_DTF_SNH_Y__V2 (OUT CLK_OUT IN CLK_IN RTN):
          Sample-and-hold (order 0)
    """
    order = spec.order
    b = list(spec.b_coeffs) + [0.0] * (order + 1 - len(spec.b_coeffs))
    a = list(spec.a_coeffs) + [0.0] * (order + 1 - len(spec.a_coeffs))

    sections: list[dict[str, Any]] = []
    if order == 0:
        sections.append(
            {
                "stage": 0,
                "model": "SIMPLIS_DTF_1POLE_FILTER_Y__V2",
                "vars": {"N1": b[0], "N0": 0.0, "D0": 0.0},
            }
        )
    elif order == 1:
        sections.append(
            {
                "stage": 0,
                "model": "SIMPLIS_DTF_1POLE_FILTER_Y__V2",
                "vars": {"N1": b[0], "N0": b[1], "D0": a[1]},
            }
        )
    elif order == 2:
        sections.append(
            {
                "stage": 0,
                "model": "SIMPLIS_DTF_2POLE_FILTER_Y__V2",
                "vars": {
                    "N2": b[0],
                    "N1": b[1],
                    "N0": b[2],
                    "D1": a[1],
                    "D0": a[2],
                },
            }
        )
    else:
        # Order >= 3: factor numerator and denominator into real biquad + 1-pole sections.
        tf_z = to_transfer_function_z(spec)
        k_num, num_quads, num_lins = _factor_real_poly_biquads(tf_z.num)
        _, den_quads, den_lins = _factor_real_poly_biquads(tf_z.den)

        # Pair numerator factors into denominator slots (quadratic slots first, then linear slot).
        # If there is a linear denominator slot and we have a linear numerator factor, pair them.
        lin_num_for_1pole: list[float] | None = None
        if den_lins:
            if num_lins:
                lin_num_for_1pole = num_lins.pop(0)
            else:
                lin_num_for_1pole = [0.0, 1.0]  # constant 1 -> 0*z + 1

        # Remaining linear numerator factors can be combined or placed in quadratic slots.
        num_slots: list[list[float]] = []
        for q in num_quads:
            num_slots.append(q)
        while len(num_lins) >= 2:
            f1 = num_lins.pop(0)
            f2 = num_lins.pop(0)
            prod = [float(complex(c).real) for c in poly_mul(f1, f2)]
            num_slots.append(prod)
        if num_lins:
            f1 = num_lins.pop(0)
            num_slots.append([0.0, f1[0], f1[1]])
        while len(num_slots) < len(den_quads):
            num_slots.append([0.0, 0.0, 1.0])

        # Apply leading numerator gain k_num to first section.
        gain_applied = False
        stage = 0
        for d_q, n_q in zip(den_quads, num_slots):
            n_scaled = [c * k_num for c in n_q] if not gain_applied else list(n_q)
            gain_applied = True
            sections.append(
                {
                    "stage": stage,
                    "model": "SIMPLIS_DTF_2POLE_FILTER_Y__V2",
                    "vars": {
                        "N2": float(n_scaled[0]),
                        "N1": float(n_scaled[1]),
                        "N0": float(n_scaled[2]),
                        "D1": float(d_q[1]),
                        "D0": float(d_q[2]),
                    },
                }
            )
            stage += 1

        if den_lins and lin_num_for_1pole is not None:
            n_l = [c * k_num for c in lin_num_for_1pole] if not gain_applied else list(lin_num_for_1pole)
            gain_applied = True
            d_l = den_lins[0]
            sections.append(
                {
                    "stage": stage,
                    "model": "SIMPLIS_DTF_1POLE_FILTER_Y__V2",
                    "vars": {
                        "N1": float(n_l[0]),
                        "N0": float(n_l[1]),
                        "D0": float(d_l[1]),
                    },
                }
            )

    for d_idx in range(spec.delay_samples):
        sections.append(
            {
                "stage": len(sections),
                "model": "SIMPLIS_DTF_UNIT_DELAY_Y__V2",
                "vars": {"delay_index": d_idx + 1},
            }
        )
    return sections


def generate_dtf_subcircuit(
    spec: DigitalControllerSpec,
    *,
    t_acq_s: float = 1e-9,
    initial_duty: float | None = None,
) -> dict[str, Any]:
    """Generate authentic SIMPLIS 8.40 DTF .SUBCKT and ready-to-use .ckt instantiation snippet.

    Uses verified 8.40 primitives from simplis_discrete_time_filters.lb:
      SIMPLIS_DTF_1POLE_FILTER_Y__V2, SIMPLIS_DTF_2POLE_FILTER_Y__V2,
      SIMPLIS_DTF_UNIT_DELAY_Y__V2, SIMPLIS_DTF_SCG_Y__V2
    Pin order for all V2 filter/delay subckts: OUT CLK_OUT IN CLK_IN RTN.
    """
    if t_acq_s <= 0.0 or t_acq_s >= 0.1 * spec.ts_s:
        raise ValidationError("t_acq_s must satisfy 0 < t_acq_s < 0.1 * Ts", t_acq_s=t_acq_s, ts_s=spec.ts_s)

    subckt_name = f"{spec.module_name.upper()}_DTF"
    ic_val = float(initial_duty) if initial_duty is not None else 0.5 * (spec.duty_min + spec.duty_max)
    sections = _build_dtf_sections(spec)

    # Build .SUBCKT body chaining signal & clock pins stage-to-stage.
    sub_lines = [
        f"* Auto-generated SIMPLIS 8.40 Discrete-Time Filter subcircuit for '{spec.name}'",
        f"* fs_hz={_fmt_num(spec.fs_hz)} Hz, Ts={_fmt_num(spec.ts_s)} s, delay_samples={spec.delay_samples}",
        "* Requires system library: simplis_discrete_time_filters.lb",
        f".SUBCKT {subckt_name} 1 2 3 4 5 vars: T_ACQ={_fmt_num(t_acq_s)} IC={_fmt_num(ic_val)}",
        ".NODE_MAP OUT 1",
        ".NODE_MAP CLK_OUT 2",
        ".NODE_MAP IN 3",
        ".NODE_MAP CLK_IN 4",
        ".NODE_MAP RTN 5",
    ]

    n_stages = len(sections)
    for idx, sec in enumerate(sections):
        in_node = "3" if idx == 0 else f"SIG_{idx}"
        clk_in = "4" if idx == 0 else f"CLK_{idx}"
        out_node = "1" if idx == n_stages - 1 else f"SIG_{idx + 1}"
        clk_out = "2" if idx == n_stages - 1 else f"CLK_{idx + 1}"
        model = sec["model"]
        v = sec["vars"]
        if model == "SIMPLIS_DTF_2POLE_FILTER_Y__V2":
            sub_lines.append(
                f"X$STG{idx} {out_node} {clk_out} {in_node} {clk_in} 5 {model} "
                f"vars: T_ACQ={{T_ACQ}} IC={{IC}} "
                f"N2={_fmt_num(v['N2'])} N1={_fmt_num(v['N1'])} N0={_fmt_num(v['N0'])} "
                f"D1={_fmt_num(v['D1'])} D0={_fmt_num(v['D0'])}"
            )
        elif model == "SIMPLIS_DTF_1POLE_FILTER_Y__V2":
            sub_lines.append(
                f"X$STG{idx} {out_node} {clk_out} {in_node} {clk_in} 5 {model} "
                f"vars: T_ACQ={{T_ACQ}} IC={{IC}} "
                f"N1={_fmt_num(v['N1'])} N0={_fmt_num(v['N0'])} D0={_fmt_num(v['D0'])}"
            )
        elif model == "SIMPLIS_DTF_UNIT_DELAY_Y__V2":
            sub_lines.append(
                f"X$DLY{idx} {out_node} {clk_out} {in_node} {clk_in} 5 {model} "
                f"vars: T_ACQ={{T_ACQ}} IC={{IC}}"
            )

    sub_lines.append(f".ENDS {subckt_name}")
    subckt_text = "\n".join(sub_lines) + "\n"

    # Ready-to-use .ckt snippet with trigger source + SIMPLIS_DTF_SCG_Y__V2 clock generator
    t_per = spec.ts_s
    t_pw = max(2.0 * t_acq_s, 0.1 * t_per)
    t_edge = max(1e-10, 0.1 * t_acq_s)
    ckt_lines = [
        f"* Instantiation snippet for {subckt_name} (Track 1 Native SIMPLIS POP+AC)",
        f"V_SAMP_TRIG DTF_TRIG 0 PULSE(0 5 0 {_fmt_num(t_edge)} {_fmt_num(t_edge)} {_fmt_num(t_pw)} {_fmt_num(t_per)})",
        f"X$SCG DTF_CLK_IN DTF_TRIG 0 SIMPLIS_DTF_SCG_Y__V2 vars: T_ACQ={_fmt_num(t_acq_s)}",
        f"X$CTRL CTRL_OUT DTF_CLK_OUT CTRL_ERR DTF_CLK_IN 0 {subckt_name} vars: T_ACQ={_fmt_num(t_acq_s)} IC={_fmt_num(ic_val)}",
    ]
    ckt_snippet = "\n".join(ckt_lines) + "\n"

    return {
        "subckt_name": subckt_name,
        "library": "simplis_discrete_time_filters.lb",
        "symbol_library": "simplis_discrete_time_filters.sxslb",
        "pins": ["OUT", "CLK_OUT", "IN", "CLK_IN", "RTN"],
        "t_acq_s": float(t_acq_s),
        "initial_duty": float(ic_val),
        "sections": sections,
        "subckt_text": subckt_text,
        "ckt_snippet": ckt_snippet,
    }


# ---------------------------------------------------------------------------
# Generator 4: SIMPLIS 8.40 SystemDesigner Recipe (Track 1 POP+AC)
# ---------------------------------------------------------------------------


def generate_system_designer_recipe(
    spec: DigitalControllerSpec,
    *,
    epwm_symbol: str = "system_designer_ePWM_display_trailing",
) -> dict[str, Any]:
    """Generate a structured SIMPLIS 8.40 SystemDesigner schematic/wiring recipe.

    Uses exact verified symbol names and pin names from:
      - SIMPLIS_SYSTEMDESIGNER.sxslb
      - SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb
      - SIMPLIS_SYSTEMDESIGNER_PWMs.sxslb
    Configures SAMPLED_DATA_TYPE='FLOAT' for Track 1 native POP+AC small-signal
    penetration and wires all three SystemDesigner Bode probes:
      - SIMPLIS_SD_Bode_Probe_Analog-SD_BUS
      - SIMPLIS_SD_Bode_Probe_SD_BUS-SD_BUS
      - SIMPLIS_SD_Bode_Probe_SD_BUS-Analog
    """
    lsb_weight = spec.adc_vref / (2.0 ** spec.adc_bits)
    blocks: list[dict[str, Any]] = []
    nets: list[dict[str, Any]] = []

    def _add_net(net_name: str, connections: list[str]) -> None:
        nets.append({"net": net_name, "connections": connections})

    # 1. ADC + Reference Constant + Error Subtractor
    blocks.append(
        {
            "ref": "ADC_1",
            "symbol": "SIMPLIS_SD_ADC_32",
            "library": "SIMPLIS_SYSTEMDESIGNER.sxslb",
            "pins": ["OUT", "A", "A_RTN"],
            "properties": {
                "CLOCK_NAME": "'SysClock'",
                "CLOCK_IDX": 0,
                "LSB_BIT_WEIGHT": lsb_weight,
                "OFFSET": 0,
                "OUTPUT_LIMIT": spec.adc_bits,
                "OUTPUT_LIMIT_TYPE": "'Unsigned'",
                "OUTPUT_USE_LIMIT": 1,
                "SAMPLED_DATA_TYPE": "'FLOAT'",
            },
        }
    )
    blocks.append(
        {
            "ref": "CONST_REF",
            "symbol": "SIMPLIS_SD_CONSTANT_32",
            "library": "SIMPLIS_SYSTEMDESIGNER.sxslb",
            "pins": ["OUT"],
            "properties": {
                "VALUE": spec.ref_code,
                "SAMPLED_DATA_TYPE": "'FLOAT'",
            },
        }
    )
    blocks.append(
        {
            "ref": "SUB_ERR",
            "symbol": "SIMPLIS_SD_SUBTRACTOR_32x32_0",
            "library": "SIMPLIS_SYSTEMDESIGNER.sxslb",
            "pins": ["OUT", "A", "B"],
            "properties": {
                "CLOCK_NAME": "'SysClock'",
                "DELAY_TYPE": "'ASYNC'",
                "SAMPLED_DATA_TYPE": "'FLOAT'",
            },
        }
    )
    _add_net("VFB_ANALOG", ["ADC_1.A"])
    _add_net("GND", ["ADC_1.A_RTN"])
    _add_net("ADC_BUS", ["ADC_1.OUT", "SUB_ERR.B"])
    _add_net("REF_BUS", ["CONST_REF.OUT", "SUB_ERR.A"])

    # 2. Direct Form I Delay Lines + Gains + Summing Tree
    err_tap_nets = ["ERR_N0"]
    err_tap_sinks: dict[str, list[str]] = {"ERR_N0": ["SUB_ERR.OUT"]}
    for k in range(1, len(spec.b_coeffs)):
        d_ref = f"UDLY_E{k}"
        blocks.append(
            {
                "ref": d_ref,
                "symbol": "SIMPLIS_SD_UNIT_DELAY_32",
                "library": "SIMPLIS_SYSTEMDESIGNER.sxslb",
                "pins": ["OUT", "A"],
                "properties": {
                    "CLOCK_NAME": "'SysClock'",
                    "DELAY_CYCLES": 1,
                    "IC": 0,
                    "SAMPLED_DATA_TYPE": "'FLOAT'",
                },
            }
        )
        prev_net = err_tap_nets[-1]
        cur_net = f"ERR_N{k}"
        err_tap_sinks[prev_net].append(f"{d_ref}.A")
        err_tap_nets.append(cur_net)
        err_tap_sinks[cur_net] = [f"{d_ref}.OUT"]

    sum_inputs: list[str] = []
    for k, bk in enumerate(spec.b_coeffs):
        g_ref = f"GAIN_B{k}"
        blocks.append(
            {
                "ref": g_ref,
                "symbol": "SIMPLIS_SD_GAIN_32",
                "library": "SIMPLIS_SYSTEMDESIGNER.sxslb",
                "pins": ["OUT", "A"],
                "properties": {
                    "GAIN": bk,
                    "DELAY_TYPE": "'ASYNC'",
                    "SAMPLED_DATA_TYPE": "'FLOAT'",
                },
            }
        )
        err_tap_sinks[err_tap_nets[k]].append(f"{g_ref}.A")
        term_net = f"TERM_B{k}"
        sum_inputs.append(term_net)
        _add_net(term_net, [f"{g_ref}.OUT"])

    for net_name, conns in err_tap_sinks.items():
        _add_net(net_name, conns)

    # Feedback y[n-k] delay taps (with gains -a_k)
    y_tap_nets = ["CTRL_LIM_BUS"]
    y_tap_sinks: dict[str, list[str]] = {"CTRL_LIM_BUS": ["LIM_1.OUT"]}
    for k in range(1, len(spec.a_coeffs)):
        d_ref = f"UDLY_Y{k}"
        blocks.append(
            {
                "ref": d_ref,
                "symbol": "SIMPLIS_SD_UNIT_DELAY_32",
                "library": "SIMPLIS_SYSTEMDESIGNER.sxslb",
                "pins": ["OUT", "A"],
                "properties": {
                    "CLOCK_NAME": "'SysClock'",
                    "DELAY_CYCLES": 1,
                    "IC": spec.duty_min_code,
                    "SAMPLED_DATA_TYPE": "'FLOAT'",
                },
            }
        )
        prev_net = y_tap_nets[-1]
        cur_net = f"Y_N{k}"
        y_tap_sinks[prev_net].append(f"{d_ref}.A")
        y_tap_nets.append(cur_net)
        y_tap_sinks[cur_net] = [f"{d_ref}.OUT"]

        g_ref = f"GAIN_A{k}"
        blocks.append(
            {
                "ref": g_ref,
                "symbol": "SIMPLIS_SD_GAIN_32",
                "library": "SIMPLIS_SYSTEMDESIGNER.sxslb",
                "pins": ["OUT", "A"],
                "properties": {
                    "GAIN": -spec.a_coeffs[k],
                    "DELAY_TYPE": "'ASYNC'",
                    "SAMPLED_DATA_TYPE": "'FLOAT'",
                },
            }
        )
        y_tap_sinks[cur_net].append(f"{g_ref}.A")
        term_net = f"TERM_A{k}"
        sum_inputs.append(term_net)
        _add_net(term_net, [f"{g_ref}.OUT"])

    # Binary adder tree using SIMPLIS_SD_ADDER_32x32_0
    if len(sum_inputs) == 1:
        ctrl_raw_net = sum_inputs[0]
    else:
        cur_net = sum_inputs[0]
        for idx, rhs_net in enumerate(sum_inputs[1:], start=1):
            a_ref = f"ADD_{idx}"
            out_net = "CTRL_RAW_BUS" if idx == len(sum_inputs) - 1 else f"SUM_TMP_{idx}"
            blocks.append(
                {
                    "ref": a_ref,
                    "symbol": "SIMPLIS_SD_ADDER_32x32_0",
                    "library": "SIMPLIS_SYSTEMDESIGNER.sxslb",
                    "pins": ["OUT", "A", "B"],
                    "properties": {
                        "CLOCK_NAME": "'SysClock'",
                        "DELAY_TYPE": "'ASYNC'",
                        "SAMPLED_DATA_TYPE": "'FLOAT'",
                    },
                }
            )
            # Attach adder inputs to existing net entries
            for entry in nets:
                if entry["net"] == cur_net:
                    entry["connections"].append(f"{a_ref}.A")
                if entry["net"] == rhs_net:
                    entry["connections"].append(f"{a_ref}.B")
            _add_net(out_net, [f"{a_ref}.OUT"])
            cur_net = out_net
        ctrl_raw_net = cur_net

    # 3. Limiter + Optional Pipeline Delay + ePWM
    blocks.append(
        {
            "ref": "LIM_1",
            "symbol": "SIMPLIS_SD_LIMITER_32",
            "library": "SIMPLIS_SYSTEMDESIGNER.sxslb",
            "pins": ["OUT", "A"],
            "properties": {
                "MIN_LIMIT": spec.duty_min_code,
                "MAX_LIMIT": spec.duty_max_code,
                "OUTPUT_USE_LIMIT": 1,
                "DELAY_TYPE": "'ASYNC'",
                "SAMPLED_DATA_TYPE": "'FLOAT'",
            },
        }
    )
    for entry in nets:
        if entry["net"] == ctrl_raw_net:
            entry["connections"].append("LIM_1.A")

    duty_out_net = "CTRL_LIM_BUS"
    for p_idx in range(spec.delay_samples):
        p_ref = f"UDLY_PIPE_{p_idx + 1}"
        next_net = f"DUTY_PIPE_{p_idx + 1}"
        blocks.append(
            {
                "ref": p_ref,
                "symbol": "SIMPLIS_SD_UNIT_DELAY_32",
                "library": "SIMPLIS_SYSTEMDESIGNER.sxslb",
                "pins": ["OUT", "A"],
                "properties": {
                    "CLOCK_NAME": "'SysClock'",
                    "DELAY_CYCLES": 1,
                    "IC": spec.duty_min_code,
                    "SAMPLED_DATA_TYPE": "'FLOAT'",
                },
            }
        )
        if duty_out_net in y_tap_sinks:
            y_tap_sinks[duty_out_net].append(f"{p_ref}.A")
        else:
            for entry in nets:
                if entry["net"] == duty_out_net:
                    entry["connections"].append(f"{p_ref}.A")
        _add_net(next_net, [f"{p_ref}.OUT"])
        duty_out_net = next_net

    for net_name, conns in y_tap_sinks.items():
        _add_net(net_name, conns)

    blocks.append(
        {
            "ref": "EPWM_1",
            "symbol": epwm_symbol,
            "library": "SIMPLIS_SYSTEMDESIGNER_PWMs.sxslb",
            "pins": ["EPWMxA", "EPWMxB", "SYNCO", "SYNCI", "CMPA"],
            "properties": {
                "FS_HZ": spec.fs_hz,
                "TBPRD": spec.dpwm_max_code,
                "SAMPLED_DATA_TYPE": "'FLOAT'",
            },
        }
    )
    for entry in nets:
        if entry["net"] == duty_out_net:
            entry["connections"].append("EPWM_1.CMPA")

    # 4. SystemDesigner Native Bode Probes (SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb)
    bode_probes = [
        {
            "ref": "BODE_ANALOG_TO_SD",
            "symbol": "SIMPLIS_SD_Bode_Probe_Analog-SD_BUS",
            "library": "SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb",
            "pins": ["OUT", "IN"],
            "wiring": {"IN": "VFB_ANALOG", "OUT": duty_out_net},
            "measures": "Analog feedback voltage -> Digital duty bus (ADC + Digital Compensator)",
        },
        {
            "ref": "BODE_SD_TO_SD",
            "symbol": "SIMPLIS_SD_Bode_Probe_SD_BUS-SD_BUS",
            "library": "SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb",
            "pins": ["OUT", "IN"],
            "wiring": {"IN": "ERR_N0", "OUT": duty_out_net},
            "measures": "Pure digital compensator C(e^{jwTs}) inside SD_BUS",
        },
        {
            "ref": "BODE_SD_TO_ANALOG",
            "symbol": "SIMPLIS_SD_Bode_Probe_SD_BUS-Analog",
            "library": "SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb",
            "pins": ["OUT", "IN"],
            "wiring": {"IN": duty_out_net, "OUT": "VOUT_ANALOG"},
            "measures": "Digital duty bus -> Analog converter output (ePWM + Power Stage G_vd)",
        },
    ]

    return {
        "schema_version": "4.0",
        "controller_name": spec.name,
        "sampled_data_mode": "FLOAT",
        "clock": {
            "name": "SysClock",
            "index": 0,
            "fs_hz": spec.fs_hz,
            "ts_s": spec.ts_s,
        },
        "libraries": [
            "SIMPLIS_SYSTEMDESIGNER.sxslb",
            "SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb",
            "SIMPLIS_SYSTEMDESIGNER_PWMs.sxslb",
        ],
        "blocks": blocks,
        "bode_probes": bode_probes,
        "nets": nets,
        "ac_analysis_notes": (
            "Set global SystemDesigner SAMPLED_DATA_TYPE='FLOAT' for Track 1 POP+AC so "
            "SIMPLIS linearizes the ADC/compensator/ePWM path and enables all three "
            "SIMPLIS_SD_Bode_Probe_* probes. Switch to 'INTEGER' for bit-accurate LCO transient checks."
        ),
    }


# ---------------------------------------------------------------------------
# Static Verilog Syntax Check via 8.40's Discovered iverilog.exe (No GUI)
# ---------------------------------------------------------------------------


def _parse_iverilog_diagnostics(stderr: str, stdout: str) -> list[dict[str, Any]]:
    diags: list[dict[str, Any]] = []
    for raw in f"{stdout}\n{stderr}".splitlines():
        line = raw.strip()
        if not line:
            continue
        match = _IVERILOG_DIAG_RE.match(line)
        if match:
            sev = (match.group("severity") or "error").lower()
            diags.append(
                {
                    "file": match.group("file").strip(),
                    "line": int(match.group("line")),
                    "severity": sev,
                    "message": match.group("message").strip(),
                }
            )
        else:
            sev = "warning" if "warning" in line.lower() else ("error" if "error" in line.lower() else "info")
            diags.append(
                {
                    "file": None,
                    "line": None,
                    "severity": sev,
                    "message": line,
                }
            )
    return diags


def check_verilog_syntax(
    verilog_path: str | Path,
    *,
    install: str | Path | None = None,
    standard: str = "2001",
    extra_sources: Sequence[str | Path] | None = None,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Compile-check Verilog file(s) using 8.40's discovered iverilog.exe without launching GUI."""
    source = Path(verilog_path).expanduser().resolve()
    if not source.is_file():
        raise ValidationError("Verilog source file not found", path=str(source))

    sources = [source]
    if extra_sources:
        for item in extra_sources:
            p = Path(item).expanduser().resolve()
            if not p.is_file():
                raise ValidationError("Extra Verilog source file not found", path=str(p))
            sources.append(p)

    rt = resolve_runtime(install=install)
    verilog_info = rt.get("verilog", {})
    iverilog_exe = verilog_info.get("iverilog_exe")
    if not iverilog_exe or not Path(iverilog_exe).is_file():
        return {
            "ok": False,
            "available": False,
            "iverilog_exe": iverilog_exe,
            "returncode": None,
            "sources": [str(p) for p in sources],
            "diagnostics": [
                {
                    "file": None,
                    "line": None,
                    "severity": "error",
                    "message": "Icarus Verilog (iverilog.exe) not found in SIMetrix/SIMPLIS 8.40 installation",
                }
            ],
            "stdout": "",
            "stderr": "",
        }

    iverilog_dir = str(Path(iverilog_exe).resolve().parent)
    env = dict(os.environ)
    env["PATH"] = f"{iverilog_dir}{os.pathsep}{env.get('PATH', '')}"

    with tempfile.TemporaryDirectory(prefix="simplis_v4_iverilog_") as tmpdir:
        out_vvp = Path(tmpdir) / "check.vvp"
        cmd = [
            str(iverilog_exe),
            f"-g{standard}",
            "-Wall",
            "-o",
            str(out_vvp),
            *(str(p) for p in sources),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return {
                "ok": False,
                "available": True,
                "iverilog_exe": str(iverilog_exe),
                "returncode": None,
                "command": cmd,
                "sources": [str(p) for p in sources],
                "diagnostics": [
                    {
                        "file": str(source),
                        "line": None,
                        "severity": "error",
                        "message": f"iverilog timed out after {timeout_s} s",
                    }
                ],
                "stdout": exc.stdout or "" if isinstance(exc.stdout, str) else "",
                "stderr": exc.stderr or "" if isinstance(exc.stderr, str) else "",
            }

    diagnostics = _parse_iverilog_diagnostics(proc.stderr, proc.stdout)
    has_errors = proc.returncode != 0 or any(d["severity"] == "error" for d in diagnostics)
    return {
        "ok": not has_errors,
        "available": True,
        "iverilog_exe": str(iverilog_exe),
        "returncode": proc.returncode,
        "command": cmd,
        "sources": [str(p) for p in sources],
        "diagnostics": diagnostics,
        "error_count": sum(1 for d in diagnostics if d["severity"] == "error"),
        "warning_count": sum(1 for d in diagnostics if d["severity"] == "warning"),
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }


# ---------------------------------------------------------------------------
# Track 2 Time-Domain FRA Excitation Generator (Feeds measurements.analyze_fra)
# ---------------------------------------------------------------------------


def build_fra_excitation(
    freqs_hz: Sequence[float],
    amplitude: float,
    *,
    settle_cycles: int = 5,
    measure_cycles: int = 10,
    mode: str = "multi_sine",
    source_name: str = "V_FRA_INJ",
    node_pos: str = "FRA_P",
    node_neg: str = "FRA_N",
    samples_per_cycle: int = 32,
) -> dict[str, Any]:
    """Generate SIMPLIS-compatible FRA perturbation card & exact DFT window metadata.

    Modes:
      - "multi_sine": sums all tones with Schroeder phases (low crest factor) into
        both a compact SIMPLIS PWL card and stacked native SIN source cards, with
        a single settled measurement window [t_start, t_end] covering at least
        measure_cycles of the lowest tone.
      - "single_sine" / "stepped_sine": generates per-frequency native SIN cards
        and per-frequency [t_start, t_end] schedules.

    Output metadata (`freqs_hz`, `t_start`, `t_end`, `per_frequency_windows`) feeds
    directly into `measurements.analyze_fra`.
    """
    if not freqs_hz:
        raise ValidationError("freqs_hz cannot be empty")
    freqs = sorted(float(f) for f in freqs_hz)
    if any(not math.isfinite(f) or f <= 0.0 for f in freqs):
        raise ValidationError("All freqs_hz must be finite and > 0")
    if not math.isfinite(amplitude) or amplitude <= 0.0:
        raise ValidationError("amplitude must be finite and > 0", amplitude=amplitude)
    if settle_cycles < 1 or measure_cycles < 1:
        raise ValidationError("settle_cycles and measure_cycles must be >= 1")
    if samples_per_cycle < 8:
        raise ValidationError("samples_per_cycle must be >= 8", samples_per_cycle=samples_per_cycle)

    mode_norm = mode.strip().lower()
    if mode_norm not in {"multi_sine", "single_sine", "stepped_sine"}:
        raise ValidationError(
            "Unsupported FRA excitation mode",
            mode=mode,
            supported=["multi_sine", "single_sine", "stepped_sine"],
        )

    n_tones = len(freqs)
    f_min = freqs[0]
    f_max = freqs[-1]

    if mode_norm == "multi_sine":
        t_settle = settle_cycles / f_min
        t_meas = measure_cycles / f_min
        t_start = t_settle
        t_end = t_settle + t_meas

        # Choose low-crest phase vector: evaluate Schroeder baseline plus deterministic
        # golden-angle / Newman phase candidates on a coarse grid so even non-harmonic
        # log-spaced tones achieve a low peak-to-RMS crest factor.
        per_tone_amp = float(amplitude) / math.sqrt(n_tones) if n_tones > 1 else float(amplitude)
        tone_amplitudes = [per_tone_amp] * n_tones

        if n_tones == 1:
            phases_rad = [0.0]
        else:
            schroeder = [-math.pi * k * (k - 1) / n_tones for k in range(1, n_tones + 1)]
            newman = [math.pi * ((k - 1) ** 2) / n_tones for k in range(1, n_tones + 1)]
            candidates = [schroeder, newman]
            phi_gold = 2.399963229728653  # golden angle (rad)
            for seed in range(1, 15):
                candidates.append(
                    [((seed * 1.61803398875 * k * k + phi_gold * k) % (2.0 * math.pi)) - math.pi for k in range(1, n_tones + 1)]
                )
            eval_pts = 512
            dt_eval = t_meas / eval_pts
            best_cf = math.inf
            best_ph = schroeder
            for cand_ph in candidates:
                pk = 0.0
                sq = 0.0
                for idx in range(eval_pts):
                    t = t_start + idx * dt_eval
                    v = sum(
                        a_k * math.sin(2.0 * math.pi * f_k * t + ph_k)
                        for f_k, a_k, ph_k in zip(freqs, tone_amplitudes, cand_ph)
                    )
                    av = abs(v)
                    if av > pk:
                        pk = av
                    sq += v * v
                rms_c = math.sqrt(sq / eval_pts)
                cf_c = (pk / rms_c) if rms_c > 1e-15 else math.inf
                if cf_c < best_cf:
                    best_cf = cf_c
                    best_ph = cand_ph
            phases_rad = best_ph

        # Sample PWL waveform over [0, t_end] within SIMPLIS 8.40's NSEG < 254 limit (Error 1050).
        dt = 1.0 / (samples_per_cycle * f_max)
        n_pts = max(samples_per_cycle, int(math.ceil(t_end / dt)))
        max_pwl_pts = 253
        if n_pts > max_pwl_pts:
            n_pts = max_pwl_pts
        dt_actual = t_end / n_pts

        times: list[float] = []
        values: list[float] = []
        sq_sum = 0.0
        peak_val = 0.0
        for idx in range(n_pts + 1):
            t = idx * dt_actual
            val = 0.0
            for f_k, a_k, ph_k in zip(freqs, tone_amplitudes, phases_rad):
                val += a_k * math.sin(2.0 * math.pi * f_k * t + ph_k)
            times.append(t)
            values.append(val)
            sq_sum += val * val
            if abs(val) > peak_val:
                peak_val = abs(val)

        rms_val = math.sqrt(sq_sum / len(values))
        crest_factor = (peak_val / rms_val) if rms_val > 1e-15 else 1.0

        # Format authentic SIMPLIS 8.40 PWL card: Vref n+ n- PWL NSEG=N X0=t0 Y0=v0 ...
        nseg = len(times) - 1
        simplis_pairs = [f"X{idx}={_fmt_num(t)} Y{idx}={_fmt_num(v)}" for idx, (t, v) in enumerate(zip(times, values))]
        simplis_lines = [f"{source_name} {node_pos} {node_neg} PWL NSEG={nseg}"]
        chunk_size = 4
        for i in range(0, len(simplis_pairs), chunk_size):
            simplis_lines.append("+ " + " ".join(simplis_pairs[i : i + chunk_size]))
        pwl_card = "\n".join(simplis_lines)

        # Also provide SPICE-compatible PWL(...) for L3 SIMetrix SPICE benches.
        spice_pairs = [f"{_fmt_num(t)} {_fmt_num(v)}" for t, v in zip(times, values)]
        spice_lines = [f"{source_name} {node_pos} {node_neg} PWL("]
        for i in range(0, len(spice_pairs), chunk_size):
            spice_lines.append("+ " + " ".join(spice_pairs[i : i + chunk_size]))
        spice_lines.append("+ )")
        spice_pwl_card = "\n".join(spice_lines)

        # Emit stacked native SIMPLIS 8.40 SIN sources (exact analytically, zero PWL NSEG limit!).
        numeric_nodes = str(node_pos).isdigit() and str(node_neg).isdigit()
        base_int_node = max(int(node_pos), int(node_neg), 9000) + 1 if numeric_nodes else 0
        sin_lines: list[str] = []
        for k, (f_k, a_k, ph_k) in enumerate(zip(freqs, tone_amplitudes, phases_rad)):
            n_p = node_pos if k == 0 else (str(base_int_node + k - 1) if numeric_nodes else f"{source_name}_INT_{k}")
            n_n = node_neg if k == n_tones - 1 else (str(base_int_node + k) if numeric_nodes else f"{source_name}_INT_{k + 1}")
            phase_mod = ph_k % (2.0 * math.pi)
            td = ((2.0 * math.pi - phase_mod) / (2.0 * math.pi * f_k)) if phase_mod > 1e-12 else 0.0
            sin_lines.append(
                f"{source_name}_{k + 1} {n_p} {n_n} SIN VOFFSET=0 APEAK={_fmt_num(a_k)} "
                f"FREQ={_fmt_num(f_k)} TDELAY={_fmt_num(td)} OFF_UNTIL_DELAY=NO DAMP_COEF=0 IDLE_IN_POP=NO"
            )
        sin_cards = "\n".join(sin_lines)
        tran_card = f".TRAN {_fmt_num(t_end)} {_fmt_num(t_start)}"

        per_freq_windows = [
            {
                "freq_hz": f_k,
                "t_start": float(t_start),
                "t_end": float(t_end),
                "cycles_in_window": float(f_k * t_meas),
                "amplitude": float(a_k),
                "phase_rad": float(ph_k),
            }
            for f_k, a_k, ph_k in zip(freqs, tone_amplitudes, phases_rad)
        ]

        return {
            "mode": "multi_sine",
            "source_name": source_name,
            "node_pos": node_pos,
            "node_neg": node_neg,
            "freqs_hz": freqs,
            "amplitude": float(amplitude),
            "tone_amplitudes": tone_amplitudes,
            "phases_rad": phases_rad,
            "settle_cycles": int(settle_cycles),
            "measure_cycles": int(measure_cycles),
            "t_settle": float(t_settle),
            "t_meas": float(t_meas),
            "t_start": float(t_start),
            "t_end": float(t_end),
            "peak_amplitude": float(peak_val),
            "rms_amplitude": float(rms_val),
            "crest_factor": float(crest_factor),
            "pwl_point_count": len(times),
            "pwl_card": pwl_card,
            "spice_pwl_card": spice_pwl_card,
            "sin_cards": sin_cards,
            "netlist_card": sin_cards,
            "tran_card": tran_card,
            "per_frequency_windows": per_freq_windows,
        }

    # Single-sine / stepped-sine mode: one clean native SIN source + window per frequency.
    schedule: list[dict[str, Any]] = []
    for f_k in freqs:
        ts_k = settle_cycles / f_k
        tm_k = measure_cycles / f_k
        t_st = ts_k
        t_en = ts_k + tm_k
        card = (
            f"{source_name} {node_pos} {node_neg} SIN VOFFSET=0 APEAK={_fmt_num(amplitude)} "
            f"FREQ={_fmt_num(f_k)} TDELAY=0 OFF_UNTIL_DELAY=NO DAMP_COEF=0 IDLE_IN_POP=NO"
        )
        schedule.append(
            {
                "freq_hz": f_k,
                "amplitude": float(amplitude),
                "phase_rad": 0.0,
                "t_settle": float(ts_k),
                "t_meas": float(tm_k),
                "t_start": float(t_st),
                "t_end": float(t_en),
                "cycles_in_window": float(measure_cycles),
                "sin_card": card,
                "tran_card": f".TRAN {_fmt_num(t_en)} {_fmt_num(t_st)}",
            }
        )

    first = schedule[0]
    return {
        "mode": mode_norm,
        "source_name": source_name,
        "node_pos": node_pos,
        "node_neg": node_neg,
        "freqs_hz": freqs,
        "amplitude": float(amplitude),
        "tone_amplitudes": [float(amplitude)] * n_tones,
        "phases_rad": [0.0] * n_tones,
        "settle_cycles": int(settle_cycles),
        "measure_cycles": int(measure_cycles),
        "t_settle": first["t_settle"],
        "t_meas": first["t_meas"],
        "t_start": first["t_start"],
        "t_end": first["t_end"],
        "peak_amplitude": float(amplitude),
        "rms_amplitude": float(amplitude) / math.sqrt(2.0),
        "crest_factor": math.sqrt(2.0),
        "pwl_card": None,
        "sin_cards": "\n".join(item["sin_card"] for item in schedule),
        "netlist_card": first["sin_card"],
        "tran_card": first["tran_card"],
        "per_frequency_windows": schedule,
    }


__all__ = [
    "DigitalControllerSpec",
    "build_fra_excitation",
    "check_verilog_syntax",
    "generate_dtf_subcircuit",
    "generate_system_designer_recipe",
    "generate_verilog_module",
    "generate_verilog_tb",
    "to_transfer_function_z",
]
