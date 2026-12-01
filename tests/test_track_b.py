"""Unit tests for Track B: L2 Digital Control, Verilog-HDL Bridge & S/Z/FRA Stability Engine.

Strictly never launches SIMetrix.exe or SIMPLIS.exe GUI.
Live iverilog.exe syntax checks run automatically when 8.40's Icarus Verilog is
present and skip gracefully otherwise.
"""

from __future__ import annotations

import cmath
import json
import math
from pathlib import Path
import subprocess
import tempfile
import unittest

from simplis_v4.runtime import resolve_runtime
from simplis_v4.stability import (
    TransferFunctionS,
    TransferFunctionZ,
    bode_eval,
    buck_plant_s,
    closed_loop_s,
    closed_loop_z,
    compare_stability_tracks,
    discretize_backward_euler,
    discretize_tustin,
    lco_criterion,
    poly_add,
    poly_deriv,
    poly_eval,
    poly_mul,
    poly_roots,
    zoh_buck_plant_z,
    zoh_freq_response,
)
from simplis_v4.verilog_bridge import (
    DigitalControllerSpec,
    build_fra_excitation,
    check_verilog_syntax,
    generate_dtf_subcircuit,
    generate_system_designer_recipe,
    generate_verilog_module,
    generate_verilog_tb,
    to_transfer_function_z,
)


def _logspace(f_start: float, f_stop: float, count: int) -> list[float]:
    l0 = math.log10(f_start)
    l1 = math.log10(f_stop)
    return [10.0 ** (l0 + (l1 - l0) * i / (count - 1)) for i in range(count)]


class TestPolynomialAndRoots(unittest.TestCase):
    def test_poly_ops_basic(self) -> None:
        self.assertEqual(poly_add([1, 2, 3], [4, 5]), [1.0, 6.0, 8.0])
        self.assertEqual(poly_mul([1, -1], [1, 1]), [1.0, 0.0, -1.0])
        self.assertEqual(poly_deriv([3, 2, 5, 7]), [9.0, 4.0, 5.0])
        self.assertAlmostEqual(poly_eval([1, -3, 2], 2.0).real, 0.0, places=12)

    def test_poly_roots_real_complex_repeated_and_high_order(self) -> None:
        # Real distinct roots: (x - 1)(x + 2)(x - 0.5)
        p_real = poly_mul(poly_mul([1, -1], [1, 2]), [1, -0.5])
        roots = poly_roots(p_real)
        self.assertEqual(len(roots), 3)
        expected = sorted([1.0, 0.5, -2.0], reverse=True)
        for r, exp in zip(roots, expected):
            self.assertAlmostEqual(r.real, exp, places=9)
            self.assertAlmostEqual(r.imag, 0.0, places=9)

        # Complex conjugate pair + real root: (x^2 - 1.2x + 0.52)(x - 0.8) -> 0.6 +- 0.4j, 0.8
        p_cplx = poly_mul([1.0, -1.2, 0.52], [1.0, -0.8])
        roots_c = poly_roots(p_cplx)
        self.assertEqual(len(roots_c), 3)
        for r in roots_c:
            self.assertLess(abs(poly_eval(p_cplx, r)), 1e-10)

        # Repeated root + zero root: x * (x - 0.5)^2
        p_rep = poly_mul([1.0, 0.0], poly_mul([1.0, -0.5], [1.0, -0.5]))
        roots_rep = poly_roots(p_rep)
        self.assertEqual(len(roots_rep), 3)
        reals_sorted = sorted(r.real for r in roots_rep)
        self.assertAlmostEqual(reals_sorted[0], 0.0, places=9)
        self.assertAlmostEqual(reals_sorted[1], 0.5, places=5)
        self.assertAlmostEqual(reals_sorted[2], 0.5, places=5)

        # High-order degree-8 polynomial with mixed real & complex roots
        target_roots = [
            0.9 + 0.2j,
            0.9 - 0.2j,
            -0.5 + 0.6j,
            -0.5 - 0.6j,
            0.7,
            0.3,
            -0.8,
            -0.2,
        ]
        p_high: list[float] | list[complex] = [1.0]
        for rt in target_roots:
            p_high = poly_mul(p_high, [1.0, -rt])
        found = poly_roots(p_high)
        self.assertEqual(len(found), 8)
        for rt in target_roots:
            dist = min(abs(f - rt) for f in found)
            self.assertLess(dist, 1e-8)


class TestDiscretizationAndStability(unittest.TestCase):
    def test_tustin_and_backward_euler_match_continuous_below_nyquist(self) -> None:
        fs = 200e3
        ts = 1.0 / fs
        fc = 2e3
        wc = 2.0 * math.pi * fc
        # 1st-order low-pass filter H(s) = wc / (s + wc)
        tf_s = TransferFunctionS([wc], [1.0, wc])
        tf_tustin = discretize_tustin(tf_s, ts)
        tf_prewarp = discretize_tustin(tf_s, ts, prewarp_hz=fc)
        tf_be = discretize_backward_euler(tf_s, ts)

        # Well below Nyquist (500 Hz = fs/400): all match closely
        h_s = tf_s.eval_freq(500.0)
        h_t = tf_tustin.eval_freq(500.0)
        h_be = tf_be.eval_freq(500.0)
        self.assertAlmostEqual(abs(h_t), abs(h_s), delta=1e-3)
        self.assertAlmostEqual(abs(h_be), abs(h_s), delta=2e-2)

        # At prewarp frequency fc: Tustin with prewarp matches continuous EXACTLY
        h_s_fc = tf_s.eval_freq(fc)
        h_p_fc = tf_prewarp.eval_freq(fc)
        self.assertAlmostEqual(abs(h_p_fc - h_s_fc), 0.0, places=10)

    def test_closed_loop_s_stable_and_unstable(self) -> None:
        # 2nd-order plant 1 / (s^2 + 2s + 1)
        plant = TransferFunctionS([1.0], [1.0, 2.0, 1.0])
        ctrl_ok = TransferFunctionS([3.0], [1.0])
        res_ok = closed_loop_s(plant, ctrl_ok)
        self.assertTrue(res_ok["is_stable"])
        self.assertLess(res_ok["max_real_part"], 0.0)

        # Unstable 3rd-order loop: plant = 1/(s+1)^3, high gain K=12 (> 8 Routh limit)
        plant3 = TransferFunctionS([1.0], [1.0, 3.0, 3.0, 1.0])
        ctrl_bad = TransferFunctionS([12.0], [1.0])
        res_bad = closed_loop_s(plant3, ctrl_bad)
        self.assertFalse(res_bad["is_stable"])
        self.assertGreater(res_bad["max_real_part"], 0.0)

    def test_digital_buck_z_plant_delay_and_closed_loop_stability(self) -> None:
        vin = 12.0
        l_h = 10e-6
        c_f = 47e-6
        esr = 15e-3
        r_load = 2.0
        fs = 200e3
        ts = 1.0 / fs

        plant_0 = zoh_buck_plant_z(vin, l_h, c_f, esr, r_load, ts, delay_s=0.0)
        plant_1 = zoh_buck_plant_z(vin, l_h, c_f, esr, r_load, ts, delay_s=ts)
        plant_frac = zoh_buck_plant_z(vin, l_h, c_f, esr, r_load, ts, delay_s=1.5 * ts)

        # Exact DC gain == Vin for all delay values
        self.assertAlmostEqual(plant_0.dc_gain() or 0.0, vin, places=9)
        self.assertAlmostEqual(plant_1.dc_gain() or 0.0, vin, places=9)
        self.assertAlmostEqual(plant_frac.dc_gain() or 0.0, vin, places=9)
        # Zero-ESR Buck plant works cleanly without division by zero
        plant_ideal_c = zoh_buck_plant_z(vin, l_h, c_f, 0.0, r_load, ts, delay_s=0.25 * ts)
        self.assertAlmostEqual(plant_ideal_c.dc_gain() or 0.0, vin, places=9)

        # Verify delay phase lag at 10 kHz:
        # 1*Ts delay -> -360 * 10k / 200k = -18.0 deg exact
        f_test = 10e3
        ph0 = math.degrees(cmath.phase(plant_0.eval_freq(f_test)))
        ph1 = math.degrees(cmath.phase(plant_1.eval_freq(f_test)))
        phf = math.degrees(cmath.phase(plant_frac.eval_freq(f_test)))
        diff_1 = ((ph1 - ph0 + 180.0) % 360.0) - 180.0
        diff_f = ((phf - ph0 + 180.0) % 360.0) - 180.0
        self.assertAlmostEqual(diff_1, -18.0, delta=0.05)
        self.assertAlmostEqual(diff_f, -27.0, delta=0.5)

        # Verify ZOH continuous-frequency approximation matches exact ZOH closely at low freq
        s_plant = buck_plant_s(vin, l_h, c_f, esr, r_load)
        h_approx = zoh_freq_response(s_plant, [2e3], ts, delay_s=ts)[0]
        h_exact = plant_1.eval_freq(2e3)
        self.assertAlmostEqual(20.0 * math.log10(abs(h_exact) / abs(h_approx)), 0.0, delta=0.15)

        # Stable digital PID controller for this Buck (with 1-sample computation delay)
        pid_stable = DigitalControllerSpec.from_pid(
            kp=0.06,
            ki=500.0,
            kd=2.2e-6,
            fs_hz=fs,
            method="tustin",
            derivative_filter_hz=40e3,
        )
        ctrl_stable = to_transfer_function_z(pid_stable)
        cl_ok = closed_loop_z(plant_1, ctrl_stable)
        self.assertTrue(cl_ok["is_stable"])
        self.assertLess(cl_ok["max_pole_mag"], 1.0)

        # Check Bode margins of open loop
        freqs = _logspace(100.0, 95e3, 400)
        bode_ok = bode_eval(plant_1 * ctrl_stable, freqs)
        self.assertIsNotNone(bode_ok["fc_hz"])
        self.assertGreater(bode_ok["pm_deg"], 30.0)
        self.assertIsNotNone(bode_ok["gm_db"])
        self.assertGreater(bode_ok["gm_db"], 6.0)
        self.assertGreater(bode_ok["Ms"], 1.0)
        self.assertLess(bode_ok["Ms"], 3.0)

        # Excessive gain destabilizes Z-plane closed loop
        pid_unstable = DigitalControllerSpec.from_pid(
            kp=3.5,
            ki=30000.0,
            kd=0.0,
            fs_hz=fs,
            method="tustin",
        )
        cl_bad = closed_loop_z(plant_1, to_transfer_function_z(pid_unstable))
        self.assertFalse(cl_bad["is_stable"])
        self.assertGreater(cl_bad["max_pole_mag"], 1.0)

    def test_bode_eval_multiple_phase_crossings_global_min_gm(self) -> None:
        # Loop with transport delay produces multiple -180 - 360k crossings;
        # verify global minimum GM is selected accurately.
        loop = TransferFunctionS([5e4], [1.0, 2e3], delay_s=150e-6)
        freqs = _logspace(100.0, 50e3, 600)
        res = bode_eval(loop, freqs)
        self.assertGreaterEqual(len(res["phase_crossings"]), 2)
        min_expected = min(c["gm_db"] for c in res["phase_crossings"])
        self.assertAlmostEqual(res["gm_db"], min_expected, places=9)

        # Also verify bode_eval accepts arbitrary frequency callables
        res_fn = bode_eval(lambda f: loop.eval_freq(f), freqs)
        self.assertAlmostEqual(res_fn["fc_hz"], res["fc_hz"], places=6)
        self.assertAlmostEqual(res_fn["gm_db"], res["gm_db"], places=6)


class TestLcoAndThreeTrackComparison(unittest.TestCase):
    def test_lco_criterion_free_and_prone(self) -> None:
        # LCO-free: 12V / 2^14 = 0.732 mV < 3.3V / 2^10 = 3.223 mV
        free = lco_criterion(
            vout=3.3,
            vin=12.0,
            adc_bits=10,
            adc_vref=3.3,
            dpwm_bits=14,
            integrator_gain=0.05,
            eff_gain=1.0,
        )
        self.assertTrue(free["lco_free_necessary"])
        self.assertGreater(free["margin_ratio"], 4.0)
        self.assertTrue(free["integrator_ok"])

        # LCO-prone: 12V / 2^10 = 11.72 mV > 3.3V / (2^12 * 0.5) = 1.61 mV
        prone = lco_criterion(
            vout=3.3,
            vin=12.0,
            adc_bits=12,
            adc_vref=3.3,
            dpwm_bits=10,
            integrator_gain=0.0,
            eff_gain=0.5,
        )
        self.assertFalse(prone["lco_free_necessary"])
        self.assertLess(prone["margin_ratio"], 1.0)
        self.assertFalse(prone["integrator_ok"])
        self.assertGreaterEqual(prone["min_dpwm_bits"], 13)
        self.assertTrue(any("dpwm_bits" in r for r in prone["recommendations"]))

    def test_compare_stability_tracks_delay_and_gain_attribution(self) -> None:
        # Base analytical loop
        base_tf = TransferFunctionS([4e4], [1.0, 500.0])
        freqs_theory = _logspace(100.0, 50e3, 200)
        theory = bode_eval(base_tf, freqs_theory)

        # Synthetic POP+AC track with exact +350 ns unmodeled delay on a different grid
        true_delay_s = 350e-9
        pop_tf = TransferFunctionS([4e4], [1.0, 500.0], delay_s=true_delay_s)
        freqs_pop = _logspace(200.0, 45e3, 60)
        pop_ac = bode_eval(pop_tf, freqs_pop)

        # Synthetic FRA track with +2.5 dB flat gain mismatch and +200 ns delay on sparse grid
        gain_lin = 10.0 ** (2.5 / 20.0)
        fra_tf = TransferFunctionS([4e4 * gain_lin], [1.0, 500.0], delay_s=200e-9)
        freqs_fra = _logspace(500.0, 30e3, 18)
        fra = bode_eval(fra_tf, freqs_fra)

        report = compare_stability_tracks(theory, pop_ac=pop_ac, fra=fra)
        self.assertEqual(report["tracks_present"], ["theory", "pop_ac", "fra"])

        cmp_pop = report["comparisons"]["theory_vs_pop_ac"]
        self.assertAlmostEqual(cmp_pop["delta_td_ns"], 350.0, delta=3.0)
        self.assertGreater(cmp_pop["delay_r2"], 0.99)
        self.assertTrue(any(a["category"] == "unmodeled_delay" for a in cmp_pop["attributions"]))

        cmp_fra = report["comparisons"]["theory_vs_fra"]
        self.assertAlmostEqual(cmp_fra["gain_offset_db"], 2.5, delta=0.1)
        self.assertAlmostEqual(cmp_fra["delta_td_ns"], 200.0, delta=3.0)
        cats = {a["category"] for a in cmp_fra["attributions"]}
        self.assertIn("gain_mismatch", cats)
        self.assertIn("unmodeled_delay", cats)

    def test_compare_stability_tracks_high_freq_discrepancy(self) -> None:
        freqs = _logspace(100.0, 50e3, 80)
        theory = bode_eval(TransferFunctionS([1e4], [1.0, 1e3]), freqs)
        # Add high-frequency zero at 20 kHz (simulating unmodeled ESR mismatch)
        meas = bode_eval(TransferFunctionS([1e4 / (2.0 * math.pi * 20e3), 1e4], [1.0, 1e3]), freqs)
        report = compare_stability_tracks(theory, pop_ac=meas)
        cmp_res = report["comparisons"]["theory_vs_pop_ac"]
        self.assertTrue(any(a["category"] == "high_freq_effects" for a in cmp_res["attributions"]))


class TestSingleSourceDigitalBridge(unittest.TestCase):
    def _sample_spec(self, *, delay_samples: int = 1) -> DigitalControllerSpec:
        return DigitalControllerSpec.from_pid(
            kp=0.4,
            ki=2500.0,
            kd=5e-6,
            fs_hz=200e3,
            method="tustin",
            name="buck_pid_2p2z",
            adc_bits=12,
            adc_vref=3.3,
            dpwm_bits=12,
            duty_min=0.05,
            duty_max=0.90,
            delay_samples=delay_samples,
            frac_bits=12,
            vref_target=1.2,
        )

    def test_spec_json_roundtrip_and_tf_z(self) -> None:
        spec = self._sample_spec(delay_samples=1)
        raw = spec.to_json()
        restored = DigitalControllerSpec.from_json(raw)
        self.assertEqual(spec.to_dict(), restored.to_dict())

        tf_z = to_transfer_function_z(spec)
        self.assertAlmostEqual(tf_z.ts, 1.0 / 200e3, places=15)
        self.assertEqual(tf_z.delay_samples, 1)
        b_out, a_out = tf_z.to_z_inv()
        for x, y in zip(b_out, spec.b_coeffs):
            self.assertAlmostEqual(x, y, places=12)
        for x, y in zip(a_out, spec.a_coeffs):
            self.assertAlmostEqual(x, y, places=12)

    def test_dtf_subcircuit_matches_transfer_function_z_for_2p2z_and_3p3z(self) -> None:
        # 1P1Z PI controller via Backward-Euler
        spec_pi = DigitalControllerSpec.from_pid(
            kp=0.5,
            ki=1200.0,
            kd=0.0,
            fs_hz=100e3,
            method="backward_euler",
            name="pi_be_1p1z",
        )
        dtf_1 = generate_dtf_subcircuit(spec_pi)
        self.assertIn("SIMPLIS_DTF_1POLE_FILTER_Y__V2", dtf_1["subckt_text"])
        self._assert_dtf_sections_match_spec(spec_pi, dtf_1["sections"])

        # 2P2Z from PID + 1 sample delay
        spec_2p2z = self._sample_spec(delay_samples=1)
        dtf_2 = generate_dtf_subcircuit(spec_2p2z)
        self.assertIn("SIMPLIS_DTF_2POLE_FILTER_Y__V2", dtf_2["subckt_text"])
        self.assertIn("SIMPLIS_DTF_UNIT_DELAY_Y__V2", dtf_2["subckt_text"])
        self.assertIn("SIMPLIS_DTF_SCG_Y__V2", dtf_2["ckt_snippet"])
        self.assertEqual(dtf_2["pins"], ["OUT", "CLK_OUT", "IN", "CLK_IN", "RTN"])
        self._assert_dtf_sections_match_spec(spec_2p2z, dtf_2["sections"])

        # 3P3Z arbitrary IIR + 2 sample delays
        spec_3p3z = DigitalControllerSpec(
            name="ctrl_3p3z",
            fs_hz=250e3,
            b_coeffs=[0.85, -1.45, 0.78, -0.14],
            a_coeffs=[1.0, -1.65, 0.82, -0.15],
            delay_samples=2,
            frac_bits=14,
        )
        dtf_3 = generate_dtf_subcircuit(spec_3p3z)
        self.assertIn("SIMPLIS_DTF_2POLE_FILTER_Y__V2", dtf_3["subckt_text"])
        self.assertIn("SIMPLIS_DTF_1POLE_FILTER_Y__V2", dtf_3["subckt_text"])
        self.assertEqual(
            sum(1 for s in dtf_3["sections"] if s["model"] == "SIMPLIS_DTF_UNIT_DELAY_Y__V2"),
            2,
        )
        self._assert_dtf_sections_match_spec(spec_3p3z, dtf_3["sections"])

    def _assert_dtf_sections_match_spec(
        self, spec: DigitalControllerSpec, sections: list[dict]
    ) -> None:
        tf_ref = to_transfer_function_z(spec)
        tf_rebuilt = TransferFunctionZ([1.0], [1.0], ts=spec.ts_s, delay_samples=0)
        for sec in sections:
            model = sec["model"]
            v = sec["vars"]
            if model == "SIMPLIS_DTF_2POLE_FILTER_Y__V2":
                stg = TransferFunctionZ([v["N2"], v["N1"], v["N0"]], [1.0, v["D1"], v["D0"]], ts=spec.ts_s)
            elif model == "SIMPLIS_DTF_1POLE_FILTER_Y__V2":
                stg = TransferFunctionZ([v["N1"], v["N0"]], [1.0, v["D0"]], ts=spec.ts_s)
            elif model == "SIMPLIS_DTF_UNIT_DELAY_Y__V2":
                stg = TransferFunctionZ([1.0], [1.0], ts=spec.ts_s, delay_samples=1)
            else:
                self.fail(f"Unexpected DTF section model: {model}")
            tf_rebuilt = tf_rebuilt.series(stg)

        for freq in [100.0, 1e3, 10e3, 50e3]:
            h_ref = tf_ref.eval_freq(freq)
            h_reb = tf_rebuilt.eval_freq(freq)
            self.assertAlmostEqual(abs(h_reb - h_ref) / max(1e-12, abs(h_ref)), 0.0, places=7)

    def test_system_designer_recipe_uses_verified_840_symbols(self) -> None:
        spec = self._sample_spec(delay_samples=1)
        recipe = generate_system_designer_recipe(spec)
        # Ensure JSON serializable
        json.dumps(recipe)
        self.assertEqual(recipe["sampled_data_mode"], "FLOAT")

        block_symbols = {b["symbol"] for b in recipe["blocks"]}
        for expected in (
            "SIMPLIS_SD_ADC_32",
            "SIMPLIS_SD_CONSTANT_32",
            "SIMPLIS_SD_SUBTRACTOR_32x32_0",
            "SIMPLIS_SD_UNIT_DELAY_32",
            "SIMPLIS_SD_GAIN_32",
            "SIMPLIS_SD_ADDER_32x32_0",
            "SIMPLIS_SD_LIMITER_32",
            "system_designer_ePWM_display_trailing",
        ):
            self.assertIn(expected, block_symbols)

        probe_symbols = {p["symbol"] for p in recipe["bode_probes"]}
        self.assertEqual(
            probe_symbols,
            {
                "SIMPLIS_SD_Bode_Probe_Analog-SD_BUS",
                "SIMPLIS_SD_Bode_Probe_SD_BUS-Analog",
                "SIMPLIS_SD_Bode_Probe_SD_BUS-SD_BUS",
            },
        )

    def test_build_fra_excitation_multisine_and_single_sine(self) -> None:
        freqs = [500.0, 1500.0, 5000.0, 15000.0]
        multi = build_fra_excitation(freqs, amplitude=0.05, settle_cycles=5, measure_cycles=10, mode="multi_sine")
        self.assertEqual(multi["mode"], "multi_sine")
        self.assertEqual(multi["freqs_hz"], freqs)
        self.assertAlmostEqual(multi["t_start"], 5.0 / 500.0, places=12)
        self.assertAlmostEqual(multi["t_end"], 15.0 / 500.0, places=12)
        self.assertIn("PWL NSEG=", multi["pwl_card"])
        self.assertIn("PWL(", multi["spice_pwl_card"])
        self.assertIn("SIN VOFFSET=0 APEAK=", multi["sin_cards"])
        self.assertIn(".TRAN", multi["tran_card"])
        # Schroeder phases keep crest factor low (< 2.5 for 4 tones)
        self.assertLess(multi["crest_factor"], 2.5)

        single = build_fra_excitation(freqs, amplitude=0.02, settle_cycles=4, measure_cycles=8, mode="single_sine")
        self.assertEqual(single["mode"], "single_sine")
        self.assertEqual(len(single["per_frequency_windows"]), 4)
        self.assertAlmostEqual(single["per_frequency_windows"][0]["t_start"], 4.0 / 500.0, places=12)
        self.assertAlmostEqual(single["per_frequency_windows"][0]["t_end"], 12.0 / 500.0, places=12)

    def test_verilog_generation_and_live_iverilog_syntax_check(self) -> None:
        spec_2p2z = self._sample_spec(delay_samples=0)
        spec_3p3z = DigitalControllerSpec(
            name="ctrl_3p3z_pipe",
            fs_hz=250e3,
            b_coeffs=[0.85, -1.45, 0.78, -0.14],
            a_coeffs=[1.0, -1.65, 0.82, -0.15],
            delay_samples=2,
            frac_bits=12,
        )

        v2 = generate_verilog_module(spec_2p2z)
        tb2 = generate_verilog_tb(spec_2p2z, step_cycles=12)
        v3 = generate_verilog_module(spec_3p3z)
        tb3 = generate_verilog_tb(spec_3p3z, step_cycles=12)

        for port in ("clk", "rst_n", "adc_code", "ref_code", "duty_code", "valid_out"):
            self.assertIn(port, v2)
            self.assertIn(port, v3)

        rt = resolve_runtime()
        iverilog_exe = rt.get("verilog", {}).get("iverilog_exe")
        vvp_exe = rt.get("verilog", {}).get("vvp_exe")
        if not iverilog_exe or not Path(iverilog_exe).is_file():
            self.skipTest("SIMPLIS 8.40 iverilog.exe not installed on this host")

        with tempfile.TemporaryDirectory(prefix="test_track_b_v_") as tmp:
            tmp_dir = Path(tmp)
            p_v2 = tmp_dir / "buck_pid_2p2z.v"
            p_tb2 = tmp_dir / "tb_buck_pid_2p2z.v"
            p_v3 = tmp_dir / "ctrl_3p3z_pipe.v"
            p_tb3 = tmp_dir / "tb_ctrl_3p3z_pipe.v"
            p_bad = tmp_dir / "broken.v"

            p_v2.write_text(v2, encoding="utf-8")
            p_tb2.write_text(tb2, encoding="utf-8")
            p_v3.write_text(v3, encoding="utf-8")
            p_tb3.write_text(tb3, encoding="utf-8")
            p_bad.write_text("module broken(input clk); assign x = ; endmodule\n", encoding="utf-8")

            res2 = check_verilog_syntax(p_v2)
            self.assertTrue(res2["available"])
            self.assertTrue(res2["ok"], msg=f"iverilog failed: {res2['stderr']}")
            self.assertEqual(res2["error_count"], 0)
            self.assertEqual(res2["warning_count"], 0, msg=f"Unexpected warnings: {res2['diagnostics']}")

            res3 = check_verilog_syntax(p_v3, extra_sources=[p_tb3])
            self.assertTrue(res3["ok"], msg=f"iverilog failed on 3P3Z + TB: {res3['stderr']}")
            self.assertEqual(res3["error_count"], 0)
            self.assertEqual(res3["warning_count"], 0, msg=f"Unexpected warnings: {res3['diagnostics']}")

            # Verify broken Verilog fails with structured diagnostic
            res_bad = check_verilog_syntax(p_bad)
            self.assertTrue(res_bad["available"])
            self.assertFalse(res_bad["ok"])
            self.assertGreater(res_bad["error_count"], 0)
            self.assertTrue(any(d["line"] == 1 for d in res_bad["diagnostics"]))

            # Bonus live functional verification with vvp.exe (pure RTL, never touches SIMetrix/SIMPLIS)
            if vvp_exe and Path(vvp_exe).is_file():
                import os

                sim_env = dict(os.environ)
                sim_env["PATH"] = f"{Path(iverilog_exe).resolve().parent}{os.pathsep}{sim_env.get('PATH', '')}"
                sim_vvp = tmp_dir / "sim2.vvp"
                c_proc = subprocess.run(
                    [iverilog_exe, "-g2001", "-Wall", "-o", str(sim_vvp), str(p_v2), str(p_tb2)],
                    capture_output=True,
                    text=True,
                    env=sim_env,
                    check=False,
                )
                self.assertEqual(c_proc.returncode, 0, msg=c_proc.stderr)
                r_proc = subprocess.run(
                    [vvp_exe, str(sim_vvp)],
                    capture_output=True,
                    text=True,
                    env=sim_env,
                    check=False,
                )
                self.assertEqual(r_proc.returncode, 0, msg=r_proc.stderr)
                self.assertIn("PASS:", r_proc.stdout)

    def test_compare_stability_tracks_accepts_points_schema(self) -> None:
        freqs = [1e3, 3e3, 10e3, 30e3, 100e3]
        tf = TransferFunctionS([1e5], [1.0, 1e4])
        th = bode_eval(tf, freqs)
        pop_points = {
            "points": [
                {"freq_hz": f, "mag_db": m, "phase_deg": p}
                for f, m, p in zip(th["freqs_hz"], th["mag_db"], th["phase_unwrapped_deg"])
            ],
            "fc_hz": th["fc_hz"],
            "pm_deg": th["pm_deg"],
            "gm_db": th["gm_db"],
        }
        cmp_res = compare_stability_tracks(th, pop_ac=pop_points)
        self.assertLess(cmp_res["comparisons"]["theory_vs_pop_ac"]["rms_mag_db"], 1e-6)
        self.assertLess(cmp_res["comparisons"]["theory_vs_pop_ac"]["rms_phase_deg"], 1e-6)


if __name__ == "__main__":
    unittest.main()
