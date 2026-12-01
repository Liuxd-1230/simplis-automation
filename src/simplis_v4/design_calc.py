"""General first-principles power-electronics sizing, S/Z-domain synthesis & stability engine (pure stdlib)."""

from __future__ import annotations

import cmath
import math
from typing import Any, Mapping, Sequence

from .errors import ValidationError


def _require_pos(name: str, value: float) -> float:
    if not math.isfinite(value) or value <= 0.0:
        raise ValidationError(f"{name} must be finite and positive", parameter=name, value=value)
    return float(value)


def _require_nonneg(name: str, value: float) -> float:
    if not math.isfinite(value) or value < 0.0:
        raise ValidationError(f"{name} must be finite and non-negative", parameter=name, value=value)
    return float(value)


def ripple_cancellation_factor(duty: float, n_phases: int = 1) -> float:
    """Exact N-phase interleaved Buck output current ripple cancellation factor K_c(D, N).

    For m = floor(N * D):
        K_c(D, N) = (N * D - m) * (m + 1 - N * D) / (N * D * (1 - D))

    Properties:
        - K_c(D, 1) == 1.0
        - K_c(k / N, N) == 0.0 for any integer 1 <= k < N (exact cancellation, e.g. D=0.25, N=4)
    """
    if n_phases < 1 or int(n_phases) != n_phases:
        raise ValidationError("n_phases must be a positive integer", n_phases=n_phases)
    if not (0.0 < duty < 1.0):
        raise ValidationError("duty must satisfy 0 < duty < 1", duty=duty)
    if n_phases == 1:
        return 1.0
    nd = n_phases * duty
    # Snap tiny floating-point error near exact integer multiples (e.g. 4 * 0.25)
    m = math.floor(nd + 1e-12)
    if abs(nd - m) <= 1e-12:
        return 0.0
    kc = (nd - m) * (m + 1.0 - nd) / (n_phases * duty * (1.0 - duty))
    return max(0.0, min(1.0, kc))


def size_buck(
    vin: float,
    vout: float,
    iout: float,
    fsw: float,
    *,
    ripple_i_ratio: float = 0.3,
    dv_ripple_max: float | None = None,
    di_step: float | None = None,
    dv_step_max: float | None = None,
    n_phases: int = 1,
    rds_hs: float = 0.01,
    rds_ls: float = 0.005,
    dcr: float = 0.005,
    t_sw: float = 15e-9,
    qg_total: float = 20e-9,
    vdrv: float = 5.0,
    esr_ohm: float | None = None,
) -> dict[str, Any]:
    """First-principles synchronous Buck (1-phase or N-phase interleaved) power-stage sizing."""
    vin = _require_pos("vin", vin)
    vout = _require_pos("vout", vout)
    iout = _require_pos("iout", iout)
    fsw = _require_pos("fsw", fsw)
    ripple_i_ratio = _require_pos("ripple_i_ratio", ripple_i_ratio)
    if vout >= vin:
        raise ValidationError("Buck requires vout < vin", vin=vin, vout=vout)
    if n_phases < 1:
        raise ValidationError("n_phases must be >= 1", n_phases=n_phases)

    duty = vout / vin
    kc = ripple_cancellation_factor(duty, n_phases)
    i_ph = iout / n_phases
    di_l_ph = ripple_i_ratio * i_ph
    l_ph = (vin - vout) * duty / (fsw * di_l_ph)
    l_eff = l_ph / n_phases

    # Exact net output current ripple pk-pk: dI_out_pp = dI_L_ph * K_c(D, N) at frequency N * fsw
    di_out_pp = di_l_ph * kc
    i_pk_ph = i_ph + 0.5 * di_l_ph
    i_val_ph = i_ph - 0.5 * di_l_ph
    i_rms_ph = math.sqrt(i_ph * i_ph + (di_l_ph * di_l_ph) / 12.0)

    dv_rip = _require_pos("dv_ripple_max", dv_ripple_max) if dv_ripple_max is not None else 0.01 * vout
    f_rip_eff = n_phases * fsw
    c_min_ripple = di_out_pp / (8.0 * f_rip_eff * dv_rip) if di_out_pp > 0.0 else 0.0
    esr_max = (dv_rip / di_out_pp) if di_out_pp > 0.0 else math.inf

    c_min_step = 0.0
    if di_step is not None and dv_step_max is not None:
        di_s = _require_pos("di_step", di_step)
        dv_s = _require_pos("dv_step_max", dv_step_max)
        c_min_step = (l_eff * di_s * di_s) / (2.0 * vout * dv_s)

    # Binding output capacitance
    c_out = max(c_min_ripple, c_min_step)
    if c_min_step >= c_min_ripple and c_min_step > 0.0:
        binding = "load_step_energy"
    elif c_min_ripple > 0.0:
        binding = "steady_state_ripple"
    else:
        # Exact N-phase cancellation point (K_c == 0) with no load-step spec: size conservatively on 25% of single-phase ripple
        c_out = (0.25 * di_l_ph) / (8.0 * f_rip_eff * dv_rip)
        binding = "exact_cancellation_floor"

    esr_used = _require_nonneg("esr_ohm", esr_ohm) if esr_ohm is not None else (
        min(0.4 * esr_max, 5e-3) if math.isfinite(esr_max) else 5e-3
    )
    esr_ok = esr_used <= esr_max
    dv_esr_pp = di_out_pp * esr_used
    dv_cap_pp = di_out_pp / (8.0 * f_rip_eff * c_out) if c_out > 0 else 0.0

    r_load = vout / iout
    f_lc = 1.0 / (2.0 * math.pi * math.sqrt(l_eff * c_out))
    f_esr = (1.0 / (2.0 * math.pi * esr_used * c_out)) if esr_used > 0 else math.inf
    z0 = math.sqrt(l_eff / c_out)
    r_damp = dcr / n_phases + esr_used
    q_lc = 1.0 / ((r_damp / z0) + (z0 / r_load)) if z0 > 0 else 1.0

    # First-order loss & efficiency breakdown
    p_cond_hs = n_phases * duty * (i_rms_ph ** 2) * _require_nonneg("rds_hs", rds_hs)
    p_cond_ls = n_phases * (1.0 - duty) * (i_rms_ph ** 2) * _require_nonneg("rds_ls", rds_ls)
    p_dcr = n_phases * (i_rms_ph ** 2) * _require_nonneg("dcr", dcr)
    # Turn-on + turn-off overlap: 0.5 * Vin * Iph * t_sw * fsw each -> Vin * Iph * t_sw * fsw per phase
    p_sw = n_phases * vin * i_ph * _require_nonneg("t_sw", t_sw) * fsw
    p_gate = n_phases * _require_nonneg("qg_total", qg_total) * _require_nonneg("vdrv", vdrv) * fsw
    p_loss = p_cond_hs + p_cond_ls + p_dcr + p_sw + p_gate
    p_out = vout * iout
    efficiency = p_out / (p_out + p_loss) if (p_out + p_loss) > 0 else 0.0

    return {
        "topology": "buck" if n_phases == 1 else f"{n_phases}_phase_buck",
        "inputs": {"vin": vin, "vout": vout, "iout": iout, "fsw": fsw, "n_phases": n_phases},
        "duty": duty,
        "ripple_cancellation_kc": kc,
        "inductor": {
            "l_phase_h": l_ph,
            "l_eff_h": l_eff,
            "i_avg_phase_a": i_ph,
            "di_phase_pp_a": di_l_ph,
            "di_out_pp_a": di_out_pp,
            "i_pk_phase_a": i_pk_ph,
            "i_valley_phase_a": i_val_ph,
            "i_rms_phase_a": i_rms_ph,
            "ccm": i_val_ph > 0.0,
        },
        "capacitor": {
            "c_min_ripple_f": c_min_ripple,
            "c_min_step_f": c_min_step,
            "c_out_f": c_out,
            "binding_constraint": binding,
            "esr_max_ohm": esr_max,
            "esr_assumed_ohm": esr_used,
            "esr_constraint_ok": esr_ok,
            "dv_cap_pp_v": dv_cap_pp,
            "dv_esr_pp_v": dv_esr_pp,
        },
        "dynamics": {
            "f_lc_hz": f_lc,
            "f_esr_hz": f_esr,
            "q_lc": q_lc,
            "r_load_ohm": r_load,
        },
        "losses": {
            "p_cond_hs_w": p_cond_hs,
            "p_cond_ls_w": p_cond_ls,
            "p_dcr_w": p_dcr,
            "p_sw_w": p_sw,
            "p_gate_w": p_gate,
            "p_loss_total_w": p_loss,
            "p_out_w": p_out,
            "efficiency": efficiency,
        },
        "plant_spec": {
            "dc_gain": vin,
            "f_lc_hz": f_lc,
            "q_lc": q_lc,
            "f_esr_hz": f_esr if math.isfinite(f_esr) else None,
            "f_rhpz_hz": None,
        },
    }


def size_boost(
    vin: float,
    vout: float,
    iout: float,
    fsw: float,
    *,
    ripple_i_ratio: float = 0.3,
    dv_ripple_max: float | None = None,
    n_phases: int = 1,
    rds_main: float = 0.01,
    rds_sync: float = 0.01,
    dcr: float = 0.005,
    t_sw: float = 15e-9,
    qg_total: float = 20e-9,
    vdrv: float = 5.0,
    esr_ohm: float | None = None,
) -> dict[str, Any]:
    """First-principles Boost converter sizing with exact RHPZ frequency & fc <= f_rhpz/4 guardrail."""
    vin = _require_pos("vin", vin)
    vout = _require_pos("vout", vout)
    iout = _require_pos("iout", iout)
    fsw = _require_pos("fsw", fsw)
    ripple_i_ratio = _require_pos("ripple_i_ratio", ripple_i_ratio)
    if vout <= vin:
        raise ValidationError("Boost requires vout > vin", vin=vin, vout=vout)
    if n_phases < 1:
        raise ValidationError("n_phases must be >= 1", n_phases=n_phases)

    duty = 1.0 - (vin / vout)
    d_prime = 1.0 - duty
    r_load = vout / iout
    i_in_avg = iout / d_prime
    i_ph = i_in_avg / n_phases
    di_l_ph = ripple_i_ratio * i_ph
    l_ph = (vin * duty) / (fsw * di_l_ph)
    l_eff = l_ph / n_phases
    kc = ripple_cancellation_factor(duty, n_phases)

    i_pk_ph = i_ph + 0.5 * di_l_ph
    i_rms_ph = math.sqrt(i_ph * i_ph + (di_l_ph * di_l_ph) / 12.0)

    # Exact Boost CCM RHPZ: f_rhpz = R_load * (1 - D)^2 / (2 * pi * L_eff)
    f_rhpz = (r_load * (d_prime ** 2)) / (2.0 * math.pi * l_eff)
    fc_max = f_rhpz / 4.0

    dv_rip = _require_pos("dv_ripple_max", dv_ripple_max) if dv_ripple_max is not None else 0.01 * vout
    c_min_ripple = (iout * duty) / (n_phases * fsw * dv_rip)
    esr_max = dv_rip / max(i_pk_ph, 1e-12)
    esr_used = _require_nonneg("esr_ohm", esr_ohm) if esr_ohm is not None else min(0.5 * esr_max, 10e-3)

    f_lc = d_prime / (2.0 * math.pi * math.sqrt(l_eff * c_min_ripple))
    f_esr = (1.0 / (2.0 * math.pi * esr_used * c_min_ripple)) if esr_used > 0 else math.inf

    # First-order losses
    p_cond_main = n_phases * duty * (i_rms_ph ** 2) * rds_main
    p_cond_sync = n_phases * d_prime * (i_rms_ph ** 2) * rds_sync
    p_dcr = n_phases * (i_rms_ph ** 2) * dcr
    p_sw = n_phases * vout * i_ph * t_sw * fsw
    p_gate = n_phases * qg_total * vdrv * fsw
    p_loss = p_cond_main + p_cond_sync + p_dcr + p_sw + p_gate
    p_out = vout * iout
    efficiency = p_out / (p_out + p_loss)

    return {
        "topology": "boost" if n_phases == 1 else f"{n_phases}_phase_boost",
        "inputs": {"vin": vin, "vout": vout, "iout": iout, "fsw": fsw, "n_phases": n_phases},
        "duty": duty,
        "ripple_cancellation_kc": kc,
        "inductor": {
            "l_phase_h": l_ph,
            "l_eff_h": l_eff,
            "i_avg_phase_a": i_ph,
            "di_phase_pp_a": di_l_ph,
            "i_pk_phase_a": i_pk_ph,
            "i_rms_phase_a": i_rms_ph,
        },
        "capacitor": {
            "c_min_ripple_f": c_min_ripple,
            "c_out_f": c_min_ripple,
            "esr_max_ohm": esr_max,
            "esr_assumed_ohm": esr_used,
        },
        "dynamics": {
            "f_lc_hz": f_lc,
            "f_esr_hz": f_esr,
            "f_rhpz_hz": f_rhpz,
            "fc_max_hz": fc_max,
            "r_load_ohm": r_load,
        },
        "losses": {
            "p_cond_main_w": p_cond_main,
            "p_cond_sync_w": p_cond_sync,
            "p_dcr_w": p_dcr,
            "p_sw_w": p_sw,
            "p_gate_w": p_gate,
            "p_loss_total_w": p_loss,
            "p_out_w": p_out,
            "efficiency": efficiency,
        },
        "plant_spec": {
            "dc_gain": vout / d_prime,
            "f_lc_hz": f_lc,
            "q_lc": 3.0,
            "f_esr_hz": f_esr if math.isfinite(f_esr) else None,
            "f_rhpz_hz": f_rhpz,
        },
    }


def size_buck_boost(
    vin: float,
    vout: float,
    iout: float,
    fsw: float,
    *,
    ripple_i_ratio: float = 0.3,
    dv_ripple_max: float | None = None,
    mode: str = "four_switch",
    rds_on: float = 0.01,
    dcr: float = 0.005,
    t_sw: float = 15e-9,
    qg_total: float = 20e-9,
    vdrv: float = 5.0,
    esr_ohm: float | None = None,
) -> dict[str, Any]:
    """First-principles inverting / 4-switch Buck-Boost sizing with exact RHPZ & fc <= f_rhpz/4 guardrail."""
    vin = _require_pos("vin", vin)
    vout = _require_pos("vout", vout)
    iout = _require_pos("iout", iout)
    fsw = _require_pos("fsw", fsw)
    ripple_i_ratio = _require_pos("ripple_i_ratio", ripple_i_ratio)

    duty = vout / (vin + vout)
    d_prime = 1.0 - duty
    r_load = vout / iout
    i_l_avg = iout / d_prime
    di_l = ripple_i_ratio * i_l_avg
    l_h = (vin * duty) / (fsw * di_l)
    i_pk = i_l_avg + 0.5 * di_l
    i_rms = math.sqrt(i_l_avg * i_l_avg + (di_l * di_l) / 12.0)

    # Exact Buck-Boost CCM RHPZ: f_rhpz = R_load * (1 - D)^2 / (2 * pi * L * D)
    f_rhpz = (r_load * (d_prime ** 2)) / (2.0 * math.pi * l_h * duty)
    fc_max = f_rhpz / 4.0

    dv_rip = _require_pos("dv_ripple_max", dv_ripple_max) if dv_ripple_max is not None else 0.01 * vout
    c_min_ripple = (iout * duty) / (fsw * dv_rip)
    esr_max = dv_rip / max(i_pk, 1e-12)
    esr_used = _require_nonneg("esr_ohm", esr_ohm) if esr_ohm is not None else min(0.5 * esr_max, 10e-3)

    f_lc = d_prime / (2.0 * math.pi * math.sqrt(l_h * c_min_ripple))
    f_esr = (1.0 / (2.0 * math.pi * esr_used * c_min_ripple)) if esr_used > 0 else math.inf

    # 4-switch conducts 2 switches in series at all times; inverting conducts 1
    sw_series = 2 if mode == "four_switch" else 1
    v_stress = max(vin, vout) if mode == "four_switch" else (vin + vout)
    p_cond = sw_series * (i_rms ** 2) * rds_on
    p_dcr = (i_rms ** 2) * dcr
    p_sw = sw_series * v_stress * i_l_avg * t_sw * fsw
    p_gate = (4 if mode == "four_switch" else 2) * qg_total * vdrv * fsw
    p_loss = p_cond + p_dcr + p_sw + p_gate
    p_out = vout * iout
    efficiency = p_out / (p_out + p_loss)

    return {
        "topology": f"buck_boost_{mode}",
        "inputs": {"vin": vin, "vout": vout, "iout": iout, "fsw": fsw, "mode": mode},
        "duty": duty,
        "operating_region_hint": "buck" if vin > 1.15 * vout else ("boost" if vin < 0.85 * vout else "buck_boost_transition"),
        "inductor": {
            "l_h": l_h,
            "i_avg_a": i_l_avg,
            "di_pp_a": di_l,
            "i_pk_a": i_pk,
            "i_rms_a": i_rms,
        },
        "capacitor": {
            "c_min_ripple_f": c_min_ripple,
            "c_out_f": c_min_ripple,
            "esr_max_ohm": esr_max,
            "esr_assumed_ohm": esr_used,
        },
        "dynamics": {
            "f_lc_hz": f_lc,
            "f_esr_hz": f_esr,
            "f_rhpz_hz": f_rhpz,
            "fc_max_hz": fc_max,
            "r_load_ohm": r_load,
        },
        "losses": {
            "p_cond_w": p_cond,
            "p_dcr_w": p_dcr,
            "p_sw_w": p_sw,
            "p_gate_w": p_gate,
            "p_loss_total_w": p_loss,
            "p_out_w": p_out,
            "efficiency": efficiency,
        },
        "plant_spec": {
            "dc_gain": (vin + vout) / d_prime,
            "f_lc_hz": f_lc,
            "q_lc": 2.5,
            "f_esr_hz": f_esr if math.isfinite(f_esr) else None,
            "f_rhpz_hz": f_rhpz,
        },
    }


def size_flyback(
    vin_min: float,
    vin_max: float,
    vout: float,
    iout: float,
    fsw: float,
    *,
    n_ratio: float | None = None,
    d_max: float = 0.45,
    ripple_ratio: float = 0.4,
    vf_diode: float = 0.5,
    eta_est: float = 0.88,
    dv_ripple_max: float | None = None,
) -> dict[str, Any]:
    """First-principles CCM Flyback converter sizing (turns ratio, Lm, primary/secondary stresses, RHPZ)."""
    vin_min = _require_pos("vin_min", vin_min)
    vin_max = _require_pos("vin_max", vin_max)
    vout = _require_pos("vout", vout)
    iout = _require_pos("iout", iout)
    fsw = _require_pos("fsw", fsw)
    ripple_ratio = _require_pos("ripple_ratio", ripple_ratio)
    if vin_max < vin_min:
        raise ValidationError("vin_max must be >= vin_min", vin_min=vin_min, vin_max=vin_max)
    if not (0.05 < d_max < 0.85):
        raise ValidationError("d_max must be in (0.05, 0.85)", d_max=d_max)

    vout_eff = vout + _require_nonneg("vf_diode", vf_diode)
    if n_ratio is None:
        n = (vin_min * d_max) / (vout_eff * (1.0 - d_max))
    else:
        n = _require_pos("n_ratio", n_ratio)

    v_refl = n * vout_eff
    d_at_vin_min = v_refl / (vin_min + v_refl)
    d_at_vin_max = v_refl / (vin_max + v_refl)

    p_out = vout * iout
    p_in = p_out / _require_pos("eta_est", eta_est)
    i_in_avg_max = p_in / vin_min
    i_lm_avg = i_in_avg_max / d_at_vin_min
    di_lm = ripple_ratio * i_lm_avg
    l_m = (vin_min * d_at_vin_min) / (fsw * di_lm)

    i_pri_pk = i_lm_avg + 0.5 * di_lm
    i_pri_val = i_lm_avg - 0.5 * di_lm
    i_pri_rms = math.sqrt(d_at_vin_min * (i_lm_avg ** 2 + (di_lm ** 2) / 12.0))

    i_sec_avg_on = n * i_lm_avg
    di_sec = n * di_lm
    i_sec_pk = n * i_pri_pk
    i_sec_rms = math.sqrt((1.0 - d_at_vin_min) * (i_sec_avg_on ** 2 + (di_sec ** 2) / 12.0))

    v_ds_max = vin_max + v_refl
    v_diode_rev_max = vout + (vin_max / n)

    r_load = vout / iout
    l_sec = l_m / (n * n)
    # Exact CCM Flyback RHPZ at worst case (Vin_min, max load)
    f_rhpz = (r_load * ((1.0 - d_at_vin_min) ** 2)) / (2.0 * math.pi * l_sec * d_at_vin_min)
    fc_max = f_rhpz / 4.0

    dv_rip = _require_pos("dv_ripple_max", dv_ripple_max) if dv_ripple_max is not None else 0.01 * vout
    c_min_ripple = (iout * d_at_vin_min) / (fsw * dv_rip)

    return {
        "topology": "flyback",
        "inputs": {"vin_min": vin_min, "vin_max": vin_max, "vout": vout, "iout": iout, "fsw": fsw},
        "turns_ratio_np_over_ns": n,
        "v_reflected_v": v_refl,
        "duty_at_vin_min": d_at_vin_min,
        "duty_at_vin_max": d_at_vin_max,
        "magnetics": {
            "lm_h": l_m,
            "l_sec_reflected_h": l_sec,
            "i_lm_avg_a": i_lm_avg,
            "di_lm_pp_a": di_lm,
            "ccm_at_full_load": i_pri_val > 0.0,
        },
        "stresses": {
            "i_pri_pk_a": i_pri_pk,
            "i_pri_rms_a": i_pri_rms,
            "v_ds_steady_max_v": v_ds_max,
            "v_ds_recommended_rating_v": 1.3 * v_ds_max,
            "i_sec_pk_a": i_sec_pk,
            "i_sec_rms_a": i_sec_rms,
            "v_diode_rev_max_v": v_diode_rev_max,
        },
        "capacitor": {
            "c_min_ripple_f": c_min_ripple,
        },
        "dynamics": {
            "f_rhpz_hz": f_rhpz,
            "fc_max_hz": fc_max,
        },
    }


def llc_fha_gain(fn: float, qe: float, ln_ratio: float) -> float:
    """First-Harmonic Approximation (FHA) LLC resonant tank voltage gain |M(f_n, Q_e, L_n)|."""
    real_term = 1.0 + (1.0 / ln_ratio) - (1.0 / (ln_ratio * fn * fn))
    imag_term = qe * (fn - (1.0 / fn))
    return 1.0 / math.hypot(real_term, imag_term)


def size_llc(
    vin_nom: float,
    vin_min: float,
    vin_max: float,
    vout: float,
    iout: float,
    fr_hz: float,
    *,
    ln_ratio: float = 5.0,
    qe: float = 0.4,
    half_bridge: bool = True,
) -> dict[str, Any]:
    """First-Harmonic Approximation (FHA) LLC resonant converter tank sizing & peak gain verification."""
    vin_nom = _require_pos("vin_nom", vin_nom)
    vin_min = _require_pos("vin_min", vin_min)
    vin_max = _require_pos("vin_max", vin_max)
    vout = _require_pos("vout", vout)
    iout = _require_pos("iout", iout)
    fr_hz = _require_pos("fr_hz", fr_hz)
    ln_ratio = _require_pos("ln_ratio", ln_ratio)
    qe = _require_pos("qe", qe)
    if not (vin_min <= vin_nom <= vin_max):
        raise ValidationError("Must satisfy vin_min <= vin_nom <= vin_max", vin_min=vin_min, vin_nom=vin_nom, vin_max=vin_max)

    k_bridge = 0.5 if half_bridge else 1.0
    n = (k_bridge * vin_nom) / vout
    r_load = vout / iout
    r_ac = (8.0 * (n ** 2) / (math.pi ** 2)) * r_load
    z_r = qe * r_ac
    c_r = 1.0 / (2.0 * math.pi * fr_hz * z_r)
    l_r = z_r / (2.0 * math.pi * fr_hz)
    l_m = ln_ratio * l_r
    f_m = 1.0 / (2.0 * math.pi * math.sqrt((l_r + l_m) * c_r))

    m_min_req = vin_nom / vin_max
    m_max_req = vin_nom / vin_min

    # Fine logarithmic/linear scan over normalized frequency fn in [0.25, 1.05] to locate peak gain in inductive region
    best_m = 0.0
    best_fn = 1.0
    steps = 1000
    for i in range(steps + 1):
        fn = 0.25 + (0.80 * i / steps)
        m_val = llc_fha_gain(fn, qe, ln_ratio)
        if m_val > best_m:
            best_m = m_val
            best_fn = fn

    gain_margin = best_m / m_max_req if m_max_req > 0 else math.inf
    peak_gain_ok = best_m >= m_max_req

    return {
        "topology": "llc_half_bridge" if half_bridge else "llc_full_bridge",
        "inputs": {
            "vin_nom": vin_nom,
            "vin_min": vin_min,
            "vin_max": vin_max,
            "vout": vout,
            "iout": iout,
            "fr_hz": fr_hz,
            "ln_ratio": ln_ratio,
            "qe": qe,
        },
        "turns_ratio_n": n,
        "r_ac_ohm": r_ac,
        "z_r_ohm": z_r,
        "tank": {
            "cr_f": c_r,
            "lr_h": l_r,
            "lm_h": l_m,
            "fr_hz": fr_hz,
            "fm_hz": f_m,
        },
        "gain_check": {
            "m_min_required": m_min_req,
            "m_max_required": m_max_req,
            "m_peak_available": best_m,
            "fn_at_peak": best_fn,
            "f_at_peak_hz": best_fn * fr_hz,
            "peak_gain_margin": gain_margin,
            "peak_gain_ok": peak_gain_ok,
        },
    }


# ---------------------------------------------------------------------------
# General S-Domain & Z-Domain Transfer Function Evaluation & Root Finding
# ---------------------------------------------------------------------------


def _eval_poly(coeffs: Sequence[float | complex], z: complex) -> complex:
    """Evaluate polynomial `c[0]*z^n + c[1]*z^(n-1) + ... + c[n]` via Horner's method."""
    acc = 0j
    for c in coeffs:
        acc = acc * z + c
    return acc


def eval_tf_s(
    num: Sequence[float],
    den: Sequence[float],
    freqs_hz: Sequence[float],
    *,
    delay_s: float = 0.0,
) -> list[dict[str, float]]:
    """Evaluate continuous-time transfer function `G(s) * exp(-s * delay_s)` over `freqs_hz`."""
    out: list[dict[str, float]] = []
    for f in freqs_hz:
        w = 2.0 * math.pi * f
        s = 1j * w
        val = _eval_poly(num, s) / _eval_poly(den, s)
        if delay_s:
            val *= cmath.exp(-s * delay_s)
        mag = abs(val)
        out.append(
            {
                "freq_hz": float(f),
                "real": val.real,
                "imag": val.imag,
                "mag": mag,
                "mag_db": 20.0 * math.log10(max(mag, 1e-30)),
                "phase_deg": math.degrees(cmath.phase(val)),
            }
        )
    return out


def eval_tf_z(
    b: Sequence[float],
    a: Sequence[float],
    freqs_hz: Sequence[float],
    fs_hz: float,
) -> list[dict[str, float]]:
    """Evaluate discrete-time transfer function `sum(b[k] z^-k) / sum(a[k] z^-k)` at `z = exp(j*2*pi*f/fs)`."""
    fs_hz = _require_pos("fs_hz", fs_hz)
    out: list[dict[str, float]] = []
    for f in freqs_hz:
        z_inv = cmath.exp(-1j * 2.0 * math.pi * f / fs_hz)
        num_v = sum(bk * (z_inv ** k) for k, bk in enumerate(b))
        den_v = sum(ak * (z_inv ** k) for k, ak in enumerate(a))
        val = num_v / den_v
        mag = abs(val)
        out.append(
            {
                "freq_hz": float(f),
                "real": val.real,
                "imag": val.imag,
                "mag": mag,
                "mag_db": 20.0 * math.log10(max(mag, 1e-30)),
                "phase_deg": math.degrees(cmath.phase(val)),
            }
        )
    return out


def poly_roots_durand_kerner(coeffs: Sequence[float | complex], *, max_iter: int = 300, tol: float = 1e-12) -> list[complex]:
    """Pure-stdlib Durand-Kerner complex polynomial root finder (descending powers of z)."""
    # Strip leading zeros
    trimmed = list(coeffs)
    while len(trimmed) > 1 and abs(trimmed[0]) == 0:
        trimmed.pop(0)
    deg = len(trimmed) - 1
    if deg <= 0:
        return []
    lead = complex(trimmed[0])
    monic = [complex(c) / lead for c in trimmed]
    if deg == 1:
        return [-monic[1]]
    if deg == 2:
        b, c = monic[1], monic[2]
        disc = cmath.sqrt(b * b - 4.0 * c)
        return [(-b + disc) / 2.0, (-b - disc) / 2.0]

    # Cauchy radius bound + asymmetric circle initialization
    radius = 1.0 + max(abs(c) for c in monic[1:])
    roots = [
        radius * cmath.exp(1j * (2.0 * math.pi * k / deg + 0.123456))
        for k in range(deg)
    ]
    for _ in range(max_iter):
        max_delta = 0.0
        for i in range(deg):
            ri = roots[i]
            denom = 1.0 + 0j
            for j in range(deg):
                if i != j:
                    diff = ri - roots[j]
                    denom *= diff if abs(diff) > 1e-18 else (1e-18 + 0j)
            delta = _eval_poly(monic, ri) / denom
            roots[i] = ri - delta
            max_delta = max(max_delta, abs(delta))
        if max_delta < tol:
            break
    return roots


def _eval_plant_at_fc(plant_spec: Mapping[str, Any], fc_hz: float) -> tuple[float, float, float | None]:
    """Return `(gain_db, phase_deg, f_rhpz_hz)` of `plant_spec` at `fc_hz`."""
    if "plant_spec" in plant_spec and isinstance(plant_spec["plant_spec"], Mapping):
        plant_spec = plant_spec["plant_spec"]
    if "gain_db" in plant_spec and "phase_deg" in plant_spec:
        return float(plant_spec["gain_db"]), float(plant_spec["phase_deg"]), plant_spec.get("f_rhpz_hz")

    if "num_s" in plant_spec and "den_s" in plant_spec:
        pt = eval_tf_s(plant_spec["num_s"], plant_spec["den_s"], [fc_hz])[0]
        return pt["mag_db"], pt["phase_deg"], plant_spec.get("f_rhpz_hz")

    dc_gain = float(plant_spec.get("dc_gain", 1.0))
    f_lc = plant_spec.get("f_lc_hz")
    q_lc = float(plant_spec.get("q_lc", 2.0))
    f_esr = plant_spec.get("f_esr_hz")
    f_rhpz = plant_spec.get("f_rhpz_hz")

    s = 1j * 2.0 * math.pi * fc_hz
    h = complex(dc_gain, 0.0)
    if f_lc:
        w0 = 2.0 * math.pi * float(f_lc)
        h /= 1.0 + s / (q_lc * w0) + (s / w0) ** 2
    if f_esr:
        w_esr = 2.0 * math.pi * float(f_esr)
        h *= 1.0 + s / w_esr
    if f_rhpz:
        w_rhpz = 2.0 * math.pi * float(f_rhpz)
        h *= 1.0 - s / w_rhpz

    # Unwrap phase smoothly for standard 2nd-order + ESR + RHPZ plant (continuous in (-360, 0])
    phase_deg = 0.0
    if f_lc:
        r = fc_hz / float(f_lc)
        phase_deg -= math.degrees(math.atan2(r / q_lc, 1.0 - r * r))
    if f_esr:
        phase_deg += math.degrees(math.atan2(fc_hz, float(f_esr)))
    if f_rhpz:
        phase_deg -= math.degrees(math.atan2(fc_hz, float(f_rhpz)))
    gain_db = 20.0 * math.log10(max(abs(h), 1e-30))
    return gain_db, phase_deg, (float(f_rhpz) if f_rhpz else None)


def synthesize_compensator(
    plant_spec: Mapping[str, Any],
    *,
    fc_hz: float,
    pm_target_deg: float = 60.0,
    comp_type: str = "type3",
    r_top: float = 10e3,
    fs_hz: float | None = None,
    delay_s: float = 0.0,
    gm_ota: float = 1e-3,
) -> dict[str, Any]:
    """K-factor / pole-zero compensator synthesis for `type2`, `type3`, `ota_type2`, and `digital_pid`."""
    fc_hz = _require_pos("fc_hz", fc_hz)
    r_top = _require_pos("r_top", r_top)
    delay_s = _require_nonneg("delay_s", delay_s)

    plant_gain_db, plant_phase_deg, f_rhpz = _eval_plant_at_fc(plant_spec, fc_hz)
    delay_phase_loss_deg = -360.0 * fc_hz * delay_s
    zoh_phase_loss_deg = 0.0
    if comp_type == "digital_pid":
        fs = _require_pos("fs_hz", fs_hz) if fs_hz is not None else 10.0 * fc_hz
        zoh_phase_loss_deg = -180.0 * (fc_hz / fs)
    else:
        fs = fs_hz

    eff_plant_phase = plant_phase_deg + delay_phase_loss_deg + zoh_phase_loss_deg
    # Target open-loop phase at fc: (-180 + pm_target_deg)
    # Integrator contributes -90 deg, so boost needed from lead/lag poles & zeros:
    # phase_comp = -90 + boost -> eff_plant_phase - 90 + boost = -180 + pm_target_deg
    raw_boost_deg = pm_target_deg - 90.0 - eff_plant_phase
    req_gain_db = -plant_gain_db
    req_gain = 10.0 ** (req_gain_db / 20.0)

    warnings: list[str] = []
    if f_rhpz is not None and fc_hz > f_rhpz / 4.0:
        warnings.append(f"Crossover fc={fc_hz:.1f} Hz exceeds RHPZ guardrail f_rhpz/4={f_rhpz / 4.0:.1f} Hz")

    wc = 2.0 * math.pi * fc_hz
    ctype = comp_type.lower()

    if ctype in {"type2", "ota_type2"}:
        max_boost = 82.0
        boost_deg = max(5.0, min(max_boost, raw_boost_deg))
        if raw_boost_deg > max_boost:
            warnings.append(f"Required boost {raw_boost_deg:.1f} deg exceeds Type-II practical limit ({max_boost} deg); clamped.")
        k_val = math.tan(math.pi / 4.0 + math.radians(boost_deg) / 2.0)
        fz = fc_hz / k_val
        fp = fc_hz * k_val

        if ctype == "type2":
            c2 = 1.0 / (wc * req_gain * k_val * r_top)
            c1 = c2 * (k_val * k_val - 1.0)
            r2 = k_val / (wc * c1)
            components = {"r1_ohm": r_top, "r2_ohm": r2, "c1_f": c1, "c2_f": c2}
            # Analytical check at s = j*wc
            s = 1j * wc
            zf = (r2 + 1.0 / (s * c1)) * (1.0 / (s * c2)) / ((r2 + 1.0 / (s * c1)) + 1.0 / (s * c2))
            h_fc = zf / r_top
        else:
            gm = _require_pos("gm_ota", gm_ota)
            chf = gm / (wc * req_gain * k_val)
            cc = chf * (k_val * k_val - 1.0)
            rc = k_val / (wc * cc)
            components = {"gm_s": gm, "rc_ohm": rc, "cc_f": cc, "chf_f": chf}
            s = 1j * wc
            z_comp = (rc + 1.0 / (s * cc)) * (1.0 / (s * chf)) / ((rc + 1.0 / (s * cc)) + 1.0 / (s * chf))
            h_fc = gm * z_comp

        achieved_gain_db = 20.0 * math.log10(abs(h_fc))
        achieved_phase_deg = math.degrees(cmath.phase(h_fc))
        return {
            "comp_type": ctype,
            "fc_hz": fc_hz,
            "pm_target_deg": pm_target_deg,
            "plant_gain_db": plant_gain_db,
            "plant_phase_deg": plant_phase_deg,
            "delay_s": delay_s,
            "delay_phase_loss_deg": delay_phase_loss_deg,
            "required_boost_deg": raw_boost_deg,
            "applied_boost_deg": boost_deg,
            "k_factor": k_val,
            "zeros_hz": [fz],
            "poles_hz": [0.0, fp],
            "components": components,
            "achieved_comp_gain_db": achieved_gain_db,
            "achieved_comp_phase_deg": achieved_phase_deg,
            "achieved_pm_deg": 180.0 + eff_plant_phase + achieved_phase_deg,
            "warnings": warnings,
        }

    if ctype == "type3":
        max_boost = 160.0
        boost_deg = max(10.0, min(max_boost, raw_boost_deg))
        if raw_boost_deg > max_boost:
            warnings.append(f"Required boost {raw_boost_deg:.1f} deg exceeds Type-III limit ({max_boost} deg); clamped.")
        sqrt_k = math.tan(math.pi / 4.0 + math.radians(boost_deg) / 4.0)
        k_val = sqrt_k * sqrt_k
        fz = fc_hz / sqrt_k
        fp = fc_hz * sqrt_k

        c2 = 1.0 / (wc * req_gain * r_top)
        c1 = c2 * (k_val - 1.0)
        r2 = sqrt_k / (wc * c1)
        r3 = r_top / (k_val - 1.0)
        c3 = 1.0 / (wc * sqrt_k * r3)

        # Analytical verification of Type-III transfer function H(j*wc) = Zf(j*wc) * Y1(j*wc)
        s = 1j * wc
        zf = (r2 + 1.0 / (s * c1)) * (1.0 / (s * c2)) / ((r2 + 1.0 / (s * c1)) + 1.0 / (s * c2))
        y1 = (1.0 / r_top) + 1.0 / (r3 + 1.0 / (s * c3))
        h_fc = zf * y1
        achieved_gain_db = 20.0 * math.log10(abs(h_fc))
        achieved_phase_deg = math.degrees(cmath.phase(h_fc))

        return {
            "comp_type": "type3",
            "fc_hz": fc_hz,
            "pm_target_deg": pm_target_deg,
            "plant_gain_db": plant_gain_db,
            "plant_phase_deg": plant_phase_deg,
            "delay_s": delay_s,
            "delay_phase_loss_deg": delay_phase_loss_deg,
            "required_boost_deg": raw_boost_deg,
            "applied_boost_deg": boost_deg,
            "k_factor": k_val,
            "zeros_hz": [fz, fz],
            "poles_hz": [0.0, fp, fp],
            "components": {
                "r1_ohm": r_top,
                "r2_ohm": r2,
                "r3_ohm": r3,
                "c1_f": c1,
                "c2_f": c2,
                "c3_f": c3,
            },
            "achieved_comp_gain_db": achieved_gain_db,
            "achieved_comp_phase_deg": achieved_phase_deg,
            "achieved_pm_deg": 180.0 + eff_plant_phase + achieved_phase_deg,
            "warnings": warnings,
        }

    if ctype == "digital_pid":
        assert fs is not None
        ts = 1.0 / fs
        if fc_hz >= 0.25 * fs:
            warnings.append(f"Crossover fc={fc_hz:.1f} Hz is high relative to sampling fs={fs:.1f} Hz (recommend fs >= 8*fc)")
        max_boost = 150.0
        boost_deg = max(10.0, min(max_boost, raw_boost_deg))
        if raw_boost_deg > max_boost:
            warnings.append(f"Required boost {raw_boost_deg:.1f} deg exceeds 2P2Z digital PID limit; clamped.")
        # Build continuous-time 2P2Z filtered PID:
        # C(s) = G0 * (1 + s/wz1)*(1 + s/wz2) / (s * (1 + s/wp1))
        # Using K-factor placement with double zero at wz = wc / alpha and hf pole at wp = wc * alpha
        # Phase of (1+j*alpha)^2 / (j*(1+j/alpha)) = -90 + 2*atan(alpha) - atan(1/alpha)
        # Solve numerically via bisection for alpha > 1 to hit exact desired boost
        lo, hi = 1.05, 50.0
        for _ in range(60):
            mid = 0.5 * (lo + hi)
            ph = 2.0 * math.degrees(math.atan(mid)) - math.degrees(math.atan(1.0 / mid))
            if ph < boost_deg:
                lo = mid
            else:
                hi = mid
        alpha = 0.5 * (lo + hi)
        wz = wc / alpha
        wp = wc * alpha

        # Pre-warp frequency for Tustin exact match at fc_hz
        wa = (2.0 / ts) * math.tan(wc * ts / 2.0)
        scale_warp = wa / wc
        wz_w = wz * scale_warp
        wp_w = wp * scale_warp

        # Continuous prototype C(s) = g0 * (n2*s^2 + n1*s + n0) / (d2*s^2 + d1*s)
        n2_raw = 1.0 / (wz_w * wz_w)
        n1_raw = 2.0 / wz_w
        n0_raw = 1.0
        d2_raw = 1.0 / wp_w
        d1_raw = 1.0

        # Tustin substitution s = c_t * (1 - z^-1) / (1 + z^-1), c_t = 2 / Ts
        ct = 2.0 / ts
        # Multiply num & den by (1 + z^-1)^2:
        # N(z) = n2*ct^2*(1 - 2z^-1 + z^-2) + n1*ct*(1 - z^-2) + n0*(1 + 2z^-1 + z^-2)
        b0_u = n2_raw * ct * ct + n1_raw * ct + n0_raw
        b1_u = -2.0 * n2_raw * ct * ct + 2.0 * n0_raw
        b2_u = n2_raw * ct * ct - n1_raw * ct + n0_raw

        # D(z) = d2*ct^2*(1 - 2z^-1 + z^-2) + d1*ct*(1 - z^-2)
        a0_u = d2_raw * ct * ct + d1_raw * ct
        a1_u = -2.0 * d2_raw * ct * ct
        a2_u = d2_raw * ct * ct - d1_raw * ct

        a = [1.0, a1_u / a0_u, a2_u / a0_u]
        b_unit = [b0_u / a0_u, b1_u / a0_u, b2_u / a0_u]

        # Scale b to hit exact required gain at fc_hz in Z-domain
        pt_unit = eval_tf_z(b_unit, a, [fc_hz], fs)[0]
        g_scale = req_gain / max(pt_unit["mag"], 1e-30)
        b = [coef * g_scale for coef in b_unit]

        pt_final = eval_tf_z(b, a, [fc_hz], fs)[0]
        poles_z = poly_roots_durand_kerner(a)
        zeros_z = poly_roots_durand_kerner(b)

        # Equivalent parallel continuous PID gains (approximate before high-freq filter pole)
        g0 = g_scale * (a0_u / (d1_raw * ct)) / (1.0 / (d1_raw * ct))  # simplified below directly from prototype
        # Prototype at low freq: C(s) ~ g_s / s -> evaluate g_s = g_scale
        ki = g_scale
        kp = g_scale * (2.0 / wz)
        kd = g_scale / (wz * wz)

        return {
            "comp_type": "digital_pid",
            "fc_hz": fc_hz,
            "fs_hz": fs,
            "ts_s": ts,
            "pm_target_deg": pm_target_deg,
            "plant_gain_db": plant_gain_db,
            "plant_phase_deg": plant_phase_deg,
            "delay_s": delay_s,
            "delay_phase_loss_deg": delay_phase_loss_deg,
            "zoh_phase_loss_deg": zoh_phase_loss_deg,
            "total_digital_phase_loss_deg": delay_phase_loss_deg + zoh_phase_loss_deg,
            "required_boost_deg": raw_boost_deg,
            "applied_boost_deg": boost_deg,
            "b": b,
            "a": a,
            "pid_gains": {"kp": kp, "ki": ki, "kd": kd},
            "poles_z": [{"real": p.real, "imag": p.imag, "mag": abs(p)} for p in poles_z],
            "zeros_z": [{"real": z.real, "imag": z.imag, "mag": abs(z)} for z in zeros_z],
            "poles_stable": all(abs(p) <= 1.0 + 1e-9 for p in poles_z),
            "achieved_comp_gain_db": pt_final["mag_db"],
            "achieved_comp_phase_deg": pt_final["phase_deg"],
            "achieved_pm_deg": 180.0 + eff_plant_phase + pt_final["phase_deg"],
            "warnings": warnings,
        }

    raise ValidationError(
        "Unsupported comp_type",
        comp_type=comp_type,
        supported=["type2", "type3", "ota_type2", "digital_pid"],
    )


def check_pcm_slope(
    vin: float,
    vout: float,
    l_h: float,
    fsw: float,
    se_slope: float,
    *,
    topology: str = "buck",
) -> dict[str, Any]:
    """Check Peak Current-Mode (PCM) slope compensation stability (S_e >= 0.5 * S_f criterion & Ridley Q_p)."""
    vin = _require_pos("vin", vin)
    vout = _require_pos("vout", vout)
    l_h = _require_pos("l_h", l_h)
    fsw = _require_pos("fsw", fsw)
    se_slope = _require_nonneg("se_slope", se_slope)

    topo = topology.lower()
    if topo == "buck":
        if vout >= vin:
            raise ValidationError("Buck requires vout < vin", vin=vin, vout=vout)
        duty = vout / vin
        sn = (vin - vout) / l_h
        sf = vout / l_h
    elif topo == "boost":
        if vout <= vin:
            raise ValidationError("Boost requires vout > vin", vin=vin, vout=vout)
        duty = 1.0 - vin / vout
        sn = vin / l_h
        sf = (vout - vin) / l_h
    elif topo in {"buck_boost", "flyback"}:
        duty = vout / (vin + vout)
        sn = vin / l_h
        sf = vout / l_h
    else:
        raise ValidationError("Unsupported topology for PCM slope check", topology=topology)

    se_min_universal = 0.5 * sf
    se_critical_duty = sf * max(0.0, (2.0 * duty - 1.0) / (2.0 * (1.0 - duty))) if duty < 1.0 else math.inf
    mc = 1.0 + (se_slope / sn)
    denom = math.pi * (mc * (1.0 - duty) - 0.5)
    qp = (1.0 / denom) if denom > 0 else math.inf
    # Perturbation decay factor alpha = (S_f - S_e) / (S_n + S_e)
    perturbation_gain = abs((sf - se_slope) / (sn + se_slope))

    meets_universal = se_slope >= se_min_universal
    subharmonic_stable = perturbation_gain < 1.0 and denom > 0.0

    return {
        "topology": topo,
        "duty": duty,
        "sn_a_per_s": sn,
        "sf_a_per_s": sf,
        "se_a_per_s": se_slope,
        "se_over_sf": se_slope / sf,
        "se_min_universal_a_per_s": se_min_universal,
        "se_critical_duty_a_per_s": se_critical_duty,
        "deadbeat_se_a_per_s": sf,
        "mc_factor": mc,
        "ridley_qp": qp,
        "perturbation_decay_factor": perturbation_gain,
        "meets_half_sf_rule": meets_universal,
        "stable": subharmonic_stable,
        "recommendation": (
            "OK (meets S_e >= 0.5*S_f universal damping criterion)"
            if meets_universal
            else (
                "Conditionally stable for current D, but increase S_e >= 0.5*S_f for all-duty margin"
                if subharmonic_stable
                else f"UNSTABLE (subharmonic oscillation): increase S_e to at least {se_min_universal:.3g} A/s"
            )
        ),
    }


def check_acot_stability(
    ton_s: float,
    c_out: float,
    esr_ohm: float,
    *,
    r_inj: float | None = None,
    c_inj: float | None = None,
    vin: float | None = None,
    vout: float | None = None,
    l_h: float | None = None,
) -> dict[str, Any]:
    """Check COT/ACOT ripple stability criterion: R_esr * C_out > T_on / 2 (+ optional external ripple injection)."""
    ton_s = _require_pos("ton_s", ton_s)
    c_out = _require_pos("c_out", c_out)
    esr_ohm = _require_nonneg("esr_ohm", esr_ohm)

    tau_esr = esr_ohm * c_out
    tau_min = 0.5 * ton_s
    esr_min_no_inj = tau_min / c_out
    esr_margin_ratio = tau_esr / tau_min

    inj_info: dict[str, Any] | None = None
    effective_ratio = esr_margin_ratio

    if r_inj is not None and c_inj is not None:
        r_i = _require_pos("r_inj", r_inj)
        c_i = _require_pos("c_inj", c_inj)
        tau_inj = r_i * c_i
        # With external RC ripple injection across L (or SW->FB), the injected in-phase ramp
        # provides an effective equivalent ESR proportional to L / (R_inj * C_inj) when L is known,
        # or stabilizes low-ESR ceramic Cout when tau_inj is well-matched to T_on.
        r_esr_eq_inj = (l_h / tau_inj) if (l_h is not None and l_h > 0) else None
        if r_esr_eq_inj is not None:
            tau_eff = (esr_ohm + r_esr_eq_inj) * c_out
            effective_ratio = tau_eff / tau_min
        else:
            # Without L, report injected RC time constant relative to T_on
            tau_eff = tau_esr + (0.5 * ton_s if tau_inj >= ton_s else 0.25 * tau_inj)
            effective_ratio = tau_eff / tau_min
        inj_info = {
            "r_inj_ohm": r_i,
            "c_inj_f": c_i,
            "tau_inj_s": tau_inj,
            "equivalent_esr_ohm": r_esr_eq_inj,
        }

    stable = effective_ratio > 1.0
    well_damped = effective_ratio >= 1.5
    return {
        "ton_s": ton_s,
        "c_out_f": c_out,
        "esr_ohm": esr_ohm,
        "tau_esr_s": tau_esr,
        "tau_min_required_s": tau_min,
        "esr_min_without_injection_ohm": esr_min_no_inj,
        "esr_only_stable": esr_margin_ratio > 1.0,
        "esr_only_margin_ratio": esr_margin_ratio,
        "ripple_injection": inj_info,
        "effective_margin_ratio": effective_ratio,
        "stable": stable,
        "well_damped": well_damped,
        "recommendation": (
            "Stable & well-damped ACOT operation"
            if well_damped
            else (
                "Marginally stable; increase ESR or add/strengthen ripple injection for >= 1.5x margin"
                if stable
                else "UNSTABLE (double-pulsing risk): R_esr*C_out <= T_on/2; add external ripple injection (R_inj, C_inj) or increase ESR"
            )
        ),
    }


def generate_verification_matrix(spec: Mapping[str, Any]) -> dict[str, Any]:
    """Generate a structured power-electronics verification matrix from a converter spec."""
    vin_nom = float(spec.get("vin_nom", spec.get("vin", 12.0)))
    vin_min = float(spec.get("vin_min", 0.85 * vin_nom))
    vin_max = float(spec.get("vin_max", 1.15 * vin_nom))
    vout = float(spec.get("vout", 1.2))
    iout_max = float(spec.get("iout_max", spec.get("iout", 10.0)))
    iout_nom = float(spec.get("iout_nom", 0.5 * iout_max))
    iout_min = float(spec.get("iout_min", 0.1 * iout_max))
    fsw = float(spec.get("fsw", 500e3))
    topology = str(spec.get("topology", "buck"))

    vin_points = [("vin_min", vin_min), ("vin_nom", vin_nom), ("vin_max", vin_max)]
    load_points = [("light", iout_min), ("nom", iout_nom), ("full", iout_max)]

    pop_corners = [
        {
            "id": f"POP_{v_tag}_{i_tag}",
            "analysis": "POP",
            "vin": v_val,
            "iout": i_val,
            "vout_target": vout,
            "fsw": fsw,
            "checks": ["vout_mean", "vout_ripple_pp", "il_pk", "il_rms", "fsw_actual", "efficiency"],
        }
        for v_tag, v_val in vin_points
        for i_tag, i_val in load_points
    ]

    ac_4port = [
        {
            "id": "AC_LOOP_GAIN_T",
            "port": "T(s)",
            "analysis": "POP+AC",
            "injection": "series_voltage_feedback",
            "vin": vin_nom,
            "iout": iout_max,
            "checks": ["fc_hz", "pm_deg", "gm_db", "all_minus180_crossings"],
        },
        {
            "id": "AC_OUTPUT_IMPEDANCE_ZOUT",
            "port": "Zout(s)",
            "analysis": "POP+AC",
            "injection": "shunt_current_vout",
            "vin": vin_nom,
            "iout": iout_max,
            "checks": ["zout_peak_ohm", "zout_peak_freq_hz"],
        },
        {
            "id": "AC_AUDIO_SUSCEPTIBILITY_GVG",
            "port": "Gvg(s)",
            "analysis": "POP+AC",
            "injection": "series_voltage_vin",
            "vin": vin_nom,
            "iout": iout_max,
            "checks": ["psrr_min_db", "gvg_peak_db"],
        },
        {
            "id": "AC_INPUT_IMPEDANCE_ZIN",
            "port": "Zin(s)",
            "analysis": "POP+AC",
            "injection": "series_voltage_vin",
            "vin": vin_min,
            "iout": iout_max,
            "checks": ["zin_min_ohm", "middlebrook_stability_margin"],
        },
    ]

    startup_cases = [
        {
            "id": f"STARTUP_{v_tag}",
            "analysis": "TRAN",
            "vin": v_val,
            "iout": iout_max,
            "checks": ["monotonic_rise", "overshoot_pct", "inrush_il_pk", "settling_time_s"],
        }
        for v_tag, v_val in (("vin_min", vin_min), ("vin_max", vin_max))
    ]

    load_step_cases = [
        {
            "id": "TRAN_LOAD_STEP_UP",
            "analysis": "POP->TRAN",
            "vin": vin_nom,
            "i_from": iout_min,
            "i_to": iout_max,
            "checks": ["undershoot_v", "settling_time_s", "ringing_cycles"],
        },
        {
            "id": "TRAN_LOAD_STEP_DOWN",
            "analysis": "POP->TRAN",
            "vin": vin_nom,
            "i_from": iout_max,
            "i_to": iout_min,
            "checks": ["overshoot_v", "settling_time_s", "ringing_cycles"],
        },
    ]

    line_step_cases = [
        {
            "id": "TRAN_LINE_STEP_UP",
            "analysis": "POP->TRAN",
            "vin_from": vin_min,
            "vin_to": vin_max,
            "iout": iout_max,
            "checks": ["vout_deviation_v", "settling_time_s"],
        },
        {
            "id": "TRAN_LINE_STEP_DOWN",
            "analysis": "POP->TRAN",
            "vin_from": vin_max,
            "vin_to": vin_min,
            "iout": iout_max,
            "checks": ["vout_deviation_v", "settling_time_s"],
        },
    ]

    total = len(pop_corners) + len(ac_4port) + len(startup_cases) + len(load_step_cases) + len(line_step_cases)
    return {
        "topology": topology,
        "total_cases": total,
        "pop_corners": pop_corners,
        "ac_4port_matrix": ac_4port,
        "startup": startup_cases,
        "load_step": load_step_cases,
        "line_step": line_step_cases,
    }
