from __future__ import annotations

import cmath
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from simplis_v4 import (
    deck_runner,
    diagnostics,
    execution,
    measurements,
    native_runner,
    run_storage,
)


FIXTURES = Path(__file__).resolve().parent / "fixtures"
POP_AC_DIR = FIXTURES / "pop_ac"
SHOW_DIR = FIXTURES / "show"


def _make_writable_and_rmtree(path: Path) -> None:
    if not path.exists():
        return
    for root, dirs, files in os.walk(path):
        for name in files:
            p = Path(root) / name
            try:
                p.chmod(p.stat().st_mode | stat.S_IWRITE)
            except OSError:
                pass
        for name in dirs:
            p = Path(root) / name
            try:
                p.chmod(p.stat().st_mode | stat.S_IWRITE)
            except OSError:
                pass
    shutil.rmtree(path, ignore_errors=True)


def _write_t2(path: Path, columns: list[str], rows: list[list[float]], *, gz: bool = False) -> Path:
    n_pts = len(rows)
    n_vars = len(columns) - 1
    header = [
        f"$$$ 1  {n_pts} {n_vars}    simplis  DATA FOR PLOTTING,  Synthetic Test",
        "INPUT FILE: synthetic.ckt",
        "Transient Analysis",
        f"{n_pts} DATA PTS",
        f"{n_vars} VARIABLES",
    ]
    for i, col in enumerate(columns):
        header.append(f"{i}   {col}")
    header.append("")
    lines = header + ["   ".join(f"{v:.12e}" for v in row) for row in rows]
    payload = ("\n".join(lines) + "\n").encode("ascii")
    if gz:
        with gzip.open(path, "wb") as fh:
            fh.write(payload)
    else:
        path.write_bytes(payload)
    return path


def _write_complex_show(path: Path, col_name: str, freqs: list[float], vals: list[complex], *, gz: bool = False) -> Path:
    lines = [f"frequency {col_name}"]
    for f, v in zip(freqs, vals):
        lines.append(f"{f:.12e} ({v.real:.12e},{v.imag:.12e})")
    payload = ("\n".join(lines) + "\n").encode("ascii")
    if gz:
        with gzip.open(path, "wb") as fh:
            fh.write(payload)
    else:
        path.write_bytes(payload)
    return path


class _TempDirTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="simplis_v4_track_a_"))

    def tearDown(self) -> None:
        _make_writable_and_rmtree(self.tmp)


class TestMeasurements(_TempDirTestCase):
    def test_estimate_waveform_bytes(self) -> None:
        est = measurements.estimate_waveform_bytes(10_000, 6, bytes_per_number=18)
        self.assertEqual(est["estimated_bytes"], 10_000 * 6 * 18)
        self.assertAlmostEqual(est["estimated_mb"], (10_000 * 6 * 18) / (1024 * 1024))
        with self.assertRaises(ValueError):
            measurements.estimate_waveform_bytes(-1, 5)
        with self.assertRaises(ValueError):
            measurements.estimate_waveform_bytes(10, 5, bytes_per_number=0)

    def test_measure_t2_plain_and_gz_with_discontinuity_and_window(self) -> None:
        # Step waveform with SIMPLIS repeated timestamps at t=1.0 and t=2.0:
        # [0,1]: y=1.0, [1,2]: y=3.0 (jump at t=1.0), [2,4]: linear ramp 3.0 -> 5.0
        rows = [
            [0.0, 1.0],
            [1.0, 1.0],
            [1.0, 3.0],
            [2.0, 3.0],
            [2.0, 3.0],
            [4.0, 5.0],
        ]
        plain = _write_t2(self.tmp / "wave.t2", ["TIME", "V(OUT)"], rows, gz=False)
        gz = _write_t2(self.tmp / "wave.t2.gz", ["TIME", "V(OUT)"], rows, gz=True)

        res_plain = measurements.measure_t2(plain)
        res_gz = measurements.measure_t2(gz)
        self.assertEqual(res_plain["points"], 6)
        self.assertEqual(res_gz["points"], 6)

        m = res_plain["metrics"]["V(OUT)"]
        # Area: [0,1]=1, [1,2]=3, [2,4]=8 => total 12 / 4 = 3.0
        self.assertAlmostEqual(m["time_mean"], 3.0, places=12)
        # Squared integral: [0,1]=1, [1,2]=9, [2,4]=(2/3)*(9+15+25)=98/3 => total (10 + 98/3)/4 = 32/3
        self.assertAlmostEqual(m["time_rms"], math.sqrt(32.0 / 3.0), places=12)
        self.assertAlmostEqual(m["min"], 1.0, places=12)
        self.assertAlmostEqual(m["max"], 5.0, places=12)
        self.assertAlmostEqual(m["ripple_pp"], 4.0, places=12)
        self.assertAlmostEqual(m["ripple_pct"], (4.0 / 3.0) * 100.0, places=9)
        self.assertAlmostEqual(res_gz["metrics"]["V(OUT)"]["time_mean"], m["time_mean"], places=12)

        # Sub-window [0.5, 3.0]: [0.5,1]=0.5, [1,2]=3.0, [2,3]=3.5 => total 7.0 / 2.5 = 2.8
        sub = measurements.measure_t2(gz, start=0.5, end=3.0)
        self.assertAlmostEqual(sub["metrics"]["V(OUT)"]["time_mean"], 2.8, places=12)
        self.assertAlmostEqual(sub["metrics"]["V(OUT)"]["min"], 1.0, places=12)
        self.assertAlmostEqual(sub["metrics"]["V(OUT)"]["max"], 4.0, places=12)

    def test_measure_t2_validation_errors(self) -> None:
        # Non-monotonic time
        bad_time = _write_t2(self.tmp / "back.t2", ["TIME", "V(1)"], [[0.0, 1.0], [2.0, 1.0], [1.0, 1.0]])
        with self.assertRaises(ValueError):
            measurements.measure_t2(bad_time)
        # Truncated row count
        trunc = self.tmp / "trunc.t2"
        trunc.write_text(
            "$$$ 1 3 1 simplis TEST\nINPUT\nTRAN\n3 DATA PTS\n1 VARIABLES\n0 TIME\n1 V(1)\n\n0.0 1.0\n1.0 2.0\n",
            encoding="ascii",
        )
        with self.assertRaises(ValueError):
            measurements.measure_t2(trunc)
        # Non-finite value
        nan_file = self.tmp / "nan.t2"
        nan_file.write_text(
            "$$$ 1 2 1 simplis TEST\nINPUT\nTRAN\n2 DATA PTS\n1 VARIABLES\n0 TIME\n1 V(1)\n\n0.0 1.0\n1.0 NaN\n",
            encoding="ascii",
        )
        with self.assertRaises(ValueError):
            measurements.measure_t2(nan_file)

    def test_measure_t2_switch_hysteresis_and_real_show_fixtures(self) -> None:
        # Construct 5 cycles @ 100 kHz (T=10us), duty=40%, with small noise chatter around threshold 2.5V
        rows: list[list[float]] = []
        period = 10e-6
        duty = 0.4
        n_cycles = 5
        dt = 0.1e-6
        t = 0.0
        while t <= (n_cycles + 0.5) * period + 1e-12:
            phase = (t % period) / period
            base = 5.0 if phase < duty else 0.0
            # Add chatter +/-0.15V right near midpoint transitions (won't retrigger with hysteresis=1.0V)
            chatter = 0.15 * math.sin(2 * math.pi * 5e6 * t)
            rows.append([t, base + chatter])
            t += dt
        p = _write_t2(self.tmp / "sw.t2", ["TIME", "V(SW)"], rows)
        res = measurements.measure_t2(p, switch_col="V(SW)", switch_threshold=2.5, switch_hysteresis=1.0)
        sw = res["switching"]
        self.assertEqual(sw["cycle_count"], 4)
        self.assertAlmostEqual(sw["f_sw_hz"], 100e3, delta=1500.0)
        self.assertAlmostEqual(sw["duty_mean"], 0.4, delta=0.03)
        self.assertLess(sw["period_drift_pct"], 2.0)

        # Real SIMPLIS 8.40 fixtures: rc_transient.txt & control_q.txt
        rc = measurements.measure_t2(SHOW_DIR / "rc_transient.txt")
        self.assertEqual(rc["points"], 1001)
        self.assertGreater(rc["metrics"]["vout"]["max"], 0.99)

        ctrl = measurements.measure_t2(SHOW_DIR / "control_q.txt", switch_col="q", switch_threshold=0.5)
        self.assertGreater(ctrl["switching"]["cycle_count"], 10)
        self.assertGreater(ctrl["switching"]["f_sw_hz"], 100e3)
        self.assertTrue(0.1 < ctrl["switching"]["duty_mean"] < 0.9)

    def test_measure_t2_step_and_efficiency(self) -> None:
        # Load step at t=1e-3: target=5.0, undershoot to 4.8 at 1.2e-3, overshoot to 5.05 at 1.6e-3,
        # settles within +/-0.02 at 1.8e-3 and stays at 5.0 through 3.0e-3.
        # Constant Vin=12V, Iin=1A (Pin=12W), Vout=5V, Iout=2A (Pout=10W -> 83.333% efficiency, 2W loss)
        rows = [
            [0.0, 12.0, -1.0, 5.0, 2.0],
            [1.0e-3, 12.0, -1.0, 5.0, 2.0],
            [1.2e-3, 12.0, -1.0, 4.8, 2.0],
            [1.6e-3, 12.0, -1.0, 5.05, 2.0],
            [1.8e-3, 12.0, -1.0, 5.02, 2.0],
            [2.0e-3, 12.0, -1.0, 5.0, 2.0],
            [3.0e-3, 12.0, -1.0, 5.0, 2.0],
        ]
        p = _write_t2(self.tmp / "step_eff.t2", ["TIME", "VIN", "IIN", "VOUT", "IOUT"], rows)
        res = measurements.measure_t2(
            p,
            step_spec={"column": "VOUT", "t_step": 1.0e-3, "target": 5.0, "tol_band": 0.02},
            efficiency_spec={
                "vin": "VIN",
                "iin": "IIN",
                "vout": "VOUT",
                "iout": "IOUT",
                "iin_sign": -1.0,
                "iout_sign": 1.0,
            },
        )
        st = res["step"]
        self.assertAlmostEqual(st["undershoot"], 0.2, places=9)
        self.assertAlmostEqual(st["overshoot"], 0.05, places=9)
        self.assertAlmostEqual(st["peak_time"], 1.2e-3, places=12)
        self.assertTrue(st["settled"])
        self.assertAlmostEqual(st["settling_time"], 0.8e-3, places=9)

        eff = res["efficiency"]
        self.assertAlmostEqual(eff["pin_w"], 12.0, places=6)
        self.assertAlmostEqual(eff["pout_w"], 10.0, delta=0.1)
        self.assertAlmostEqual(eff["ploss_w"], eff["pin_w"] - eff["pout_w"], places=9)
        self.assertAlmostEqual(eff["efficiency_pct"], eff["pout_w"] / eff["pin_w"] * 100.0, places=9)

    def test_analyze_bode_real_fixtures_and_gz(self) -> None:
        f2_src = POP_AC_DIR / "native_buck.f2"
        f2_gz = self.tmp / "native_buck.f2.gz"
        with f2_src.open("rb") as src_f, gzip.open(f2_gz, "wb") as dst_f:
            shutil.copyfileobj(src_f, dst_f)

        bode_plain = measurements.analyze_bode(
            f2_src,
            num="V(XBUCK.XSENSE.#FB_DIV)",
            den="V(XBUCK.XSENSE.#FB)",
            negate=True,
            zout_freq_range=(5e3, 100e3),
        )
        bode_gz = measurements.analyze_bode(
            f2_gz,
            num="V(XBUCK.XSENSE.#FB_DIV)",
            den="V(XBUCK.XSENSE.#FB)",
            negate=True,
            zout_freq_range=(5e3, 100e3),
        )
        self.assertEqual(bode_plain["point_count"], 186)
        self.assertIsNotNone(bode_plain["fc_hz"])
        self.assertGreater(bode_plain["fc_hz"], 1e3)
        self.assertIsNotNone(bode_plain["pm_deg"])
        self.assertAlmostEqual(bode_plain["fc_hz"], bode_gz["fc_hz"], places=9)
        self.assertAlmostEqual(bode_plain["pm_deg"], bode_gz["pm_deg"], places=9)
        self.assertIsNotNone(bode_plain["zout_peak"])

        # Single complex Show fixture
        fb_show = measurements.analyze_bode(SHOW_DIR / "feedback_ac.txt", negate=False)
        self.assertEqual(fb_show["point_count"], 186)
        self.assertEqual(fb_show["source_kind"], "show_single")

    def test_analyze_bode_multi_phase_crossing_global_min_gm_and_show_pair(self) -> None:
        # Synthetic Bode where phase crosses -180° TWICE:
        # - First crossing near f=100 Hz with mag = -20 dB (GM = +20 dB)
        # - Second crossing near f=10 kHz with mag = -6 dB (GM = +6 dB) -> MUST pick global min GM = +6 dB!
        freqs = [10.0, 50.0, 100.0, 200.0, 1000.0, 5000.0, 10000.0, 20000.0, 50000.0]
        mags_db = [20.0, -15.0, -20.0, -15.0, -8.0, -5.0, -6.0, -12.0, -25.0]
        phases = [-90.0, -170.0, -180.0, -195.0, -165.0, -170.0, -180.0, -210.0, -240.0]

        num_vals: list[complex] = []
        den_vals: list[complex] = []
        for db, ph in zip(mags_db, phases):
            h = cmath.rect(10.0 ** (db / 20.0), math.radians(ph))
            # T = -num / den  => num = -h * den
            den_c = complex(1.2, -0.3)
            num_vals.append(-h * den_c)
            den_vals.append(den_c)

        num_p = _write_complex_show(self.tmp / "num.txt.gz", "num", freqs, num_vals, gz=True)
        den_p = _write_complex_show(self.tmp / "den.txt", "den", freqs, den_vals, gz=False)
        bode = measurements.analyze_bode((num_p, den_p), negate=True, zout_freq_range=(1000.0, 20000.0))

        self.assertGreaterEqual(len(bode["phase_crossings"]), 2)
        self.assertAlmostEqual(bode["gm_db"], 6.0, places=2)
        self.assertAlmostEqual(bode["f_gm_hz"], 10000.0, delta=100.0)
        self.assertAlmostEqual(bode["zout_peak"]["peak_freq_hz"], 5000.0)
        self.assertAlmostEqual(bode["zout_peak"]["peak_db"], -5.0, places=6)

    def test_analyze_fra_multisine_exact_recovery(self) -> None:
        # 3-pole plant: H(s) = 10 / ((1 + s/w1)(1 + s/w2)(1 + s/w3))
        # Multi-sine excitation at 5 frequencies spanning 0 dB and -180° crossings, plus DC offset
        w1, w2, w3 = 2 * math.pi * 500.0, 2 * math.pi * 4000.0, 2 * math.pi * 15000.0

        def plant(f_hz: float) -> complex:
            s = 1j * 2.0 * math.pi * f_hz
            return 10.0 / ((1.0 + s / w1) * (1.0 + s / w2) * (1.0 + s / w3))

        freqs = [500.0, 1000.0, 2000.0, 5000.0, 10000.0, 20000.0]
        # Total time = 4.3 ms (non-integer cycles for 500 Hz -> 2 complete cycles = 4.0 ms!)
        fs = 400_000.0
        n_samples = int(round(4.3e-3 * fs))
        rows: list[list[float]] = []
        h_true = {f: plant(f) for f in freqs}
        for i in range(n_samples + 1):
            t = i / fs
            x = 0.25  # DC bias
            y = 5.0   # DC output voltage
            for idx, f in enumerate(freqs):
                amp = 0.05
                phi = 0.3 * idx
                h = h_true[f]
                x += amp * math.cos(2.0 * math.pi * f * t + phi)
                # Loop injection convention with negate=True: y = -H * x
                y += -amp * abs(h) * math.cos(2.0 * math.pi * f * t + phi + cmath.phase(h))
            rows.append([t, x, y])

        t2_gz = _write_t2(self.tmp / "fra.t2.gz", ["TIME", "V(INJ)", "V(FB)"], rows, gz=True)
        fra = measurements.analyze_fra(
            t2_gz,
            input_col="V(INJ)",
            output_col="V(FB)",
            freqs_hz=freqs,
            start=0.2e-3,
            negate=True,
        )
        # Verify exact Bode schema keys
        for key in ("points", "fc_hz", "pm_deg", "gm_db", "gain_crossings", "phase_crossings"):
            self.assertIn(key, fra)
        self.assertEqual(len(fra["points"]), len(freqs))
        for pt in fra["points"]:
            expected = h_true[pt["freq_hz"]]
            exp_db = 20.0 * math.log10(abs(expected))
            exp_ph = math.degrees(cmath.phase(expected))
            self.assertAlmostEqual(pt["mag_db"], exp_db, delta=0.15)
            # Compare wrapped phase difference modulo 360
            diff = ((pt["phase_deg"] - exp_ph + 180.0) % 360.0) - 180.0
            self.assertAlmostEqual(diff, 0.0, delta=0.5)
        self.assertIsNotNone(fra["fc_hz"])
        self.assertIsNotNone(fra["pm_deg"])
        self.assertIsNotNone(fra["gm_db"])


class TestDiagnostics(_TempDirTestCase):
    def test_diagnose_real_5020_and_script_error_fixtures(self) -> None:
        run_a = self.tmp / "run_5020"
        run_a.mkdir()
        shutil.copy2(POP_AC_DIR / "trigger_5020.err", run_a / "buck.err")
        shutil.copy2(SHOW_DIR / "script_error.log", run_a / "native.log")

        report = diagnostics.diagnose_run(run_a)
        self.assertFalse(report["ok"])
        self.assertIn("5020", report["error_ids"])
        codes = {f["code"] for f in report["findings"]}
        self.assertIn("POP_TRIGGER_TIMEOUT", codes)
        self.assertIn("SIMETRIX_SCRIPT_ERROR", codes)
        f5020 = next(f for f in report["findings"] if f["code"] == "POP_TRIGGER_TIMEOUT")
        self.assertEqual(f5020["severity"], "error")
        self.assertTrue(f5020["root_cause"])
        self.assertTrue(f5020["suggested_fixes"])
        self.assertIn("5020", f5020["evidence_excerpt"])

    def test_diagnose_all_rule_families(self) -> None:
        run_b = self.tmp / "run_all_rules"
        run_b.mkdir()
        (run_b / "case.err").write_text(
            "<<<<<<<< Error Message ID: 1021 >>>>>>>>\nUnknown device card\n\n"
            "<<<<<<<< Error Message ID: 1075 >>>>>>>>\nBad .PRINT directive\n\n"
            "<<<<<<<< Error Message ID: 1077 >>>>>>>>\nVoltage source and capacitor loop detected\n\n"
            "<<<<<<<< Error Message ID: 1128 >>>>>>>>\nInvalid PWL table breakpoints\n\n"
            "<<<<<<<< Error Message ID: 9999 >>>>>>>>\nCustom solver error\n",
            encoding="utf-8",
        )
        (run_b / "solver.log").write_text(
            "Error: .NODE_MAP references unknown node VOUT (missing '#' prefix)\n"
            "Fatal: Singular matrix due to floating node N_FLOAT\n"
            "POP analysis failed to converge after 20 iterations\n",
            encoding="utf-8",
        )
        (run_b / "iverilog.log").write_text(
            "ctrl.v:42: syntax error\nUnable to elaborate top module for simplis_verilog.vpi\n",
            encoding="utf-8",
        )
        # Deck with .TRAN but missing PSP_NPT and no .t2 file
        (run_b / "sim.ckt").write_text(".TRAN 1m\n.PRINT V(1)\n.END\n", encoding="utf-8")

        report = diagnostics.diagnose_run(run_b)
        codes = {f["code"] for f in report["findings"]}
        for expected_code in (
            "NETLIST_SYNTAX_1021",
            "SIMPLIS_CARD_1075",
            "TOPOLOGY_ERROR_1077",
            "DEVICE_DEF_1128",
            "SIMPLIS_ERROR_9999",
            "NODE_MAP_HASH_PREFIX",
            "SINGULAR_TOPOLOGY",
            "POP_CONVERGENCE_FAIL",
            "VERILOG_BUILD_OR_VPI_ERROR",
            "MISSING_PSP_NPT_OR_T2",
        ):
            self.assertIn(expected_code, codes)


class TestRunStorage(_TempDirTestCase):
    def test_check_budget(self) -> None:
        ok = run_storage.check_budget(2 * 1024 * 1024, 5.0)
        self.assertTrue(ok["within_budget"])
        self.assertFalse(ok["exceeded"])
        over = run_storage.check_budget(10 * 1024 * 1024, 5.0)
        self.assertFalse(over["within_budget"])
        self.assertTrue(over["exceeded"])
        unbounded = run_storage.check_budget(100 * 1024 * 1024, None)
        self.assertTrue(unbounded["within_budget"])

    def test_compress_run_dual_sha256_and_refuses_modified(self) -> None:
        run_dir = run_storage.fresh_directory(self.tmp / "run_comp")
        vec_dir = run_dir / "vectors"
        vec_dir.mkdir()

        t2_path = _write_t2(
            run_dir / "wave.t2",
            ["TIME", "V(OUT)"],
            [[i * 1e-6, 5.0 + 0.01 * math.sin(i)] for i in range(200)],
        )
        f2_path = run_dir / "ac.f2"
        shutil.copy2(POP_AC_DIR / "native_buck.f2", f2_path)
        show_path = vec_dir / "simplis_tran1_vout.txt"
        shutil.copy2(SHOW_DIR / "rc_transient.txt", show_path)
        note_path = run_dir / "notes.txt"
        note_path.write_text("user evidence note outside vectors\n", encoding="utf-8")

        orig_t2_bytes = t2_path.read_bytes()
        orig_t2_sha = hashlib.sha256(orig_t2_bytes).hexdigest()
        orig_f2_sha = hashlib.sha256(f2_path.read_bytes()).hexdigest()

        run_storage.finish_run(run_dir, {"completed": True, "runtime": {}, "source": {}}, kind="candidate")

        # Preview (dry-run) must NOT modify anything on disk
        preview = run_storage.compress_run(run_dir, apply=False)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["eligible_count"], 3)
        self.assertTrue(t2_path.is_file())
        self.assertFalse((run_dir / "wave.t2.gz").exists())

        # Modify show_path after registration -> compress_run MUST refuse it while compressing unchanged files
        show_path.write_text(show_path.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")

        applied = run_storage.compress_run(run_dir, apply=True, level=6)
        self.assertFalse(applied["dry_run"])
        self.assertEqual(applied["compressed_count"], 2)
        self.assertEqual(applied["refused_count"], 1)
        self.assertGreater(applied["compression_ratio"], 2.0)

        # Verify modified file was left untouched and non-vectors txt was untouched
        self.assertTrue(show_path.is_file())
        self.assertFalse((vec_dir / "simplis_tran1_vout.txt.gz").exists())
        self.assertTrue(note_path.is_file())

        # Verify wave.t2.gz and ac.f2.gz exist, originals deleted, dual SHA-256 recorded in storage.json
        t2_gz = run_dir / "wave.t2.gz"
        f2_gz = run_dir / "ac.f2.gz"
        self.assertFalse(t2_path.exists())
        self.assertTrue(t2_gz.is_file())
        self.assertTrue(f2_gz.is_file())

        record = run_storage.load_run(run_dir)
        t2_entry = next(f for f in record["files"] if f["path"] == "wave.t2.gz")
        f2_entry = next(f for f in record["files"] if f["path"] == "ac.f2.gz")
        self.assertEqual(t2_entry["original_sha256"], orig_t2_sha)
        self.assertEqual(t2_entry["compressed_sha256"], hashlib.sha256(t2_gz.read_bytes()).hexdigest())
        self.assertEqual(gzip.decompress(t2_gz.read_bytes()), orig_t2_bytes)
        self.assertEqual(f2_entry["original_sha256"], orig_f2_sha)
        self.assertTrue(run_storage.unchanged(t2_gz, t2_entry))

        # Verify streaming measurements transparently read compressed files
        m = measurements.measure_t2(t2_gz)
        self.assertEqual(m["points"], 200)
        b = measurements.analyze_bode(f2_gz, num="V(XBUCK.XSENSE.#FB_DIV)", den="V(XBUCK.XSENSE.#FB)")
        self.assertEqual(b["point_count"], 186)

        # Verify cleanup still respects retention on compressed raw files
        dry_clean = run_storage.cleanup(run_dir, apply=False)
        t2_clean = next(e for e in dry_clean["files"] if e["path"] == "wave.t2.gz")
        self.assertEqual(t2_clean["action"], "keep")


class TestExecutionScripts(_TempDirTestCase):
    def test_build_simulation_script_scalars_and_skip_show(self) -> None:
        schem = self.tmp / "buck.sxsch"
        schem.write_text("SIMetrixFile\n", encoding="utf-8")
        status = self.tmp / "status.txt"
        log = self.tmp / "native.log"
        metrics = self.tmp / "scalar-metrics.txt"

        script = execution.build_simulation_script(
            schematic=schem,
            status_file=status,
            message_log=log,
            required_vectors={"simplis_pop1": ["#VOUT"], "simplis_ac1": ["#FB", "#FB_DIV"]},
            scalar_expressions={
                "simplis_pop1": {"vout_mean": "Mean1(Vec('#VOUT'))", "vout_rms": "RMS1(Vec('#VOUT'))"},
            },
            metrics_file=metrics,
            skip_show_export=True,
        )
        self.assertIn("SetGroup simplis_pop1", script)
        self.assertIn("SetGroup simplis_ac1", script)
        self.assertIn("Mean1(Vec('#VOUT'))", script)
        self.assertIn("RMS1(Vec('#VOUT'))", script)
        self.assertIn("Echo simplis_pop1.vout_mean={v4_scalar_0}", script)
        self.assertIn("Echo scalar_metrics_done=true", script)
        self.assertNotIn("Show /force", script)

        # Verify scalar metrics file parser
        metrics.write_text(
            "# simplis_v4 scalar metrics\nsimplis_pop1.vout_mean=5.0012\nsimplis_pop1.vout_rms=5.0015\n",
            encoding="utf-8",
        )
        parsed = execution.parse_scalar_metrics_file(metrics)
        self.assertAlmostEqual(parsed["simplis_pop1"]["vout_mean"], 5.0012)
        self.assertAlmostEqual(parsed["simplis_pop1"]["vout_rms"], 5.0015)

    def test_build_single_session_sweep_script(self) -> None:
        schem = self.tmp / "buck.sxsch"
        schem.write_text("SIMetrixFile\n", encoding="utf-8")
        script = execution.build_single_session_sweep_script(
            schematic=schem,
            cases=[
                {"case_id": "low_line", "params": {"V1.VALUE": "9", "ILOAD": "2"}},
                {"case_id": "high_line", "params": {"V1.VALUE": "15", "ILOAD": "5"}},
            ],
            status_file=self.tmp / "sweep-status.txt",
            message_log=self.tmp / "sweep.log",
            required_vectors={"simplis_tran1": ["#VOUT"]},
            scalar_expressions={"simplis_tran1": {"vout_mean": "Mean1(Vec('#VOUT'))"}},
            skip_show_export=True,
            out_root=self.tmp / "cases",
        )
        # Schematic opened only ONCE in single-session mode
        self.assertEqual(script.count("OpenSchem /cd /readonly"), 1)
        self.assertIn("Select /prop REF V1", script)
        self.assertIn("Prop VALUE 9", script)
        self.assertIn("Prop VALUE 15", script)
        self.assertIn("Let global:ILOAD = 2", script)
        self.assertIn("Echo case.low_line.done=true", script)
        self.assertIn("Echo case.high_line.done=true", script)
        self.assertNotIn("Show /force", script)


class TestDeckRunner(_TempDirTestCase):
    def test_stage_dependencies_recursive_readonly_and_rejects_escape(self) -> None:
        proj = self.tmp / "proj"
        (proj / "models" / "sub").mkdir(parents=True)
        (proj / "rtl").mkdir()

        (proj / "rtl" / "lut.hex").write_text("00\nFF\n", encoding="utf-8")
        (proj / "rtl" / "ctrl.v").write_text(
            'module ctrl; initial $readmemh("lut.hex", mem); endmodule\n', encoding="utf-8"
        )
        (proj / "models" / "sub" / "diode.inc").write_text("* ideal diode\n", encoding="utf-8")
        (proj / "models" / "mos.lib").write_text('.include "sub/diode.inc"\n.subckt mos d g s\n.ends\n', encoding="utf-8")
        deck = proj / "top.ckt"
        deck.write_text(
            '* top\n.lib "models/mos.lib"\n.VERILOG_FILE="rtl/ctrl.v"\n.OPTIONS PSP_NPT=100\n.PRINT V(1)\n.END\n',
            encoding="utf-8",
        )

        out = self.tmp / "staged"
        out.mkdir()
        info = deck_runner.stage_deck_dependencies(deck, out, project_root=proj)
        self.assertEqual(info["dependency_count"], 4)
        for rel in ("top.ckt", "models/mos.lib", "models/sub/diode.inc", "rtl/ctrl.v", "rtl/lut.hex"):
            staged_p = out / rel
            self.assertTrue(staged_p.is_file(), f"Missing staged file {rel}")
            if rel != "top.ckt":
                self.assertFalse(bool(staged_p.stat().st_mode & stat.S_IWRITE), f"{rel} should be read-only")

        # Reject path traversal escaping project_root
        outside = self.tmp / "secret.lib"
        outside.write_text("* outside\n", encoding="utf-8")
        bad_deck = proj / "escape.ckt"
        bad_deck.write_text('.include "../secret.lib"\n.END\n', encoding="utf-8")
        out_bad = self.tmp / "staged_bad"
        out_bad.mkdir()
        with self.assertRaises(ValueError):
            deck_runner.stage_deck_dependencies(bad_deck, out_bad, project_root=proj)

    def test_run_deck_budget_rejection_and_mocked_execution_and_batch(self) -> None:
        proj = self.tmp / "proj_sim"
        proj.mkdir()
        fake_exe = self.tmp / "fake_simplis.exe"
        fake_exe.write_bytes(b"")

        huge_deck = proj / "huge.ckt"
        huge_deck.write_text(
            "* huge\n.OPTIONS PSP_NPT=1000000\n.PRINT V(1) V(2) V(3) V(4) V(5)\n.TRAN 10m\n.END\n",
            encoding="utf-8",
        )
        # 1e6 * 6 * 18 bytes ~= 103 MB > 10 MB budget -> must reject BEFORE launching solver
        with mock.patch("simplis_v4.deck_runner.subprocess.run") as mock_sub:
            with self.assertRaises(ValueError):
                deck_runner.run_deck(huge_deck, self.tmp / "out_huge", exe=fake_exe, max_raw_mb=10.0)
            mock_sub.assert_not_called()

        # Normal deck with mocked subprocess producing valid .t2
        ok_deck = proj / "ok.ckt"
        ok_deck.write_text(".OPTIONS PSP_NPT=10\n.PRINT V(OUT)\n.TRAN 10u\n.END\n", encoding="utf-8")
        fail_deck = proj / "fail.ckt"
        fail_deck.write_text(".OPTIONS PSP_NPT=10\n.PRINT V(OUT)\n.POP\n.END\n", encoding="utf-8")

        def fake_run(cmd, cwd, stdout, stderr, timeout, check):
            cwd_path = Path(cwd)
            deck_name = cmd[1]
            stdout.write(b"SIMPLIS VERSION 8.40 Mock\n")
            if "fail" in deck_name:
                shutil.copy2(POP_AC_DIR / "trigger_5020.err", cwd_path / f"{deck_name}.err")
                return subprocess.CompletedProcess(cmd, 1)
            _write_t2(cwd_path / "ok.t2", ["TIME", "V(OUT)"], [[i * 1e-6, 5.0] for i in range(10)])
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch("simplis_v4.deck_runner.subprocess.run", side_effect=fake_run):
            res_ok = deck_runner.run_deck(ok_deck, self.tmp / "out_ok", exe=fake_exe, max_raw_mb=10.0)
            self.assertTrue(res_ok["completed"])
            self.assertEqual(len(res_ok["outputs"]), 1)
            self.assertTrue((self.tmp / "out_ok" / "storage.json").is_file())

            res_fail = deck_runner.run_deck(fail_deck, self.tmp / "out_fail", exe=fake_exe)
            self.assertFalse(res_fail["completed"])
            self.assertEqual(res_fail["diagnostics"]["error_ids"], ["5020"])

            batch = deck_runner.run_batch(
                [{"id": "case_ok", "deck": ok_deck}, {"id": "case_fail", "deck": fail_deck}],
                self.tmp / "batch_out",
                workers=2,
                exe=fake_exe,
            )
            self.assertEqual(batch["total"], 2)
            self.assertEqual(batch["completed"], 1)
            self.assertEqual(batch["failed"], 1)
            self.assertTrue((self.tmp / "batch_out" / "batch-summary.json").is_file())


class TestNativeRunner(_TempDirTestCase):
    def test_snapshot_native_includes_sxcmp_and_verilog(self) -> None:
        proj = self.tmp / "native_proj"
        (proj / "blocks").mkdir(parents=True)
        (proj / "rtl").mkdir()

        (proj / "rtl" / "dpwm.v").write_text("module dpwm(input clk); endmodule\n", encoding="utf-8")
        (proj / "blocks" / "ctrl.sxcmp").write_text(
            '.Instance\nAttributes name="VLOG" type="symbol"\nProperty name="VERILOG_FILE" value="../rtl/dpwm.v"\n.EndInstance\n',
            encoding="utf-8",
        )
        top = proj / "top.sxsch"
        top.write_text(
            '.Instance\nAttributes name="XCTRL" type="component" path="blocks/ctrl.sxcmp"\n.EndInstance\n',
            encoding="utf-8",
        )

        dest = self.tmp / "staged_native"
        staged = native_runner.snapshot_native(top, proj, dest)
        self.assertTrue(staged.is_file())
        self.assertTrue((dest / "blocks" / "ctrl.sxcmp").is_file())
        self.assertTrue((dest / "rtl" / "dpwm.v").is_file())

        # Reject escaping .sxcmp
        bad = proj / "bad.sxsch"
        bad.write_text(
            '.Instance\nAttributes name="XBAD" type="component" path="../outside.sxcmp"\n.EndInstance\n',
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            native_runner.snapshot_native(bad, proj, self.tmp / "staged_bad_native")

    def test_run_native_multigroup_scalars_patcher_and_budget(self) -> None:
        proj = self.tmp / "nat_run"
        proj.mkdir()
        schem = proj / "buck.sxsch"
        schem.write_text("SIMetrixFile\n.OPTIONS PSP_NPT=1000000\n", encoding="utf-8")

        # Budget exceeded BEFORE launching SIMetrix
        with mock.patch("simplis_v4.native_runner.run_script_with_watchdog") as mock_wd:
            with self.assertRaises(ValueError):
                native_runner.run_native(
                    schem,
                    self.tmp / "out_budget",
                    group_vectors={"simplis_pop1": ["#VOUT", "#IL"], "simplis_ac1": ["#FB", "#FB_DIV"]},
                    max_raw_mb=1.0,
                )
            mock_wd.assert_not_called()

        # Successful mocked multi-group + scalar + patcher run
        schem_small = proj / "buck_small.sxsch"
        schem_small.write_text("SIMetrixFile\n.OPTIONS PSP_NPT=500\n", encoding="utf-8")
        patched_calls: list[tuple[Path, dict[str, str]]] = []

        def fake_patcher(path: Path, overrides: dict[str, str]) -> dict[str, str]:
            patched_calls.append((path, dict(overrides)))
            return {"patched": len(overrides)}

        fake_runtime = {
            "watchdog_ready": True,
            "executable": str(self.tmp / "SIMetrix.exe"),
            "errors": [],
            "warnings": [],
        }

        def fake_watchdog(*, simetrix_exe, script, status_file, work_dir, message_log, job_id, config, assess_completion):
            staged_schem = work_dir / "source" / "buck_small.sxsch"
            net_dir = staged_schem.parent / "SIMPLIS_Data"
            net_dir.mkdir(parents=True, exist_ok=True)
            net_file = net_dir / "buck_small.net"
            net_file.write_text(f"* {staged_schem.as_posix()}\n.END\n", encoding="utf-8")

            vec_dir = work_dir / "vectors"
            shutil.copy2(SHOW_DIR / "rc_transient.txt", vec_dir / "simplis_pop1_vout.txt")
            shutil.copy2(SHOW_DIR / "feedback_ac.txt", vec_dir / "simplis_ac1_fb.txt")
            (work_dir / "scalar-metrics.txt").write_text("simplis_pop1.vout_mean=5.0\n", encoding="utf-8")

            return {
                "ok": True,
                "classification": "script_complete",
                "timeline": [{"progressed": True}],
                "recent_error_files": [],
                "status_values": {
                    "simulation_started": "true",
                    "simulation_returned": "true",
                    "errors_collected": "true",
                    "vector_export_done": "true",
                    "completion_token": "true",
                    "simplis_exit_code": "0",
                    "simulation_has_errors": "0",
                    "simulator_status": "Complete",
                    "simulation_errors": "<none>",
                    "groups": "simplis_pop1 simplis_ac1",
                    "group.simplis_pop1.selected": "true",
                    "group.simplis_pop1.vector.vout.length": "1001",
                    "group.simplis_ac1.selected": "true",
                    "group.simplis_ac1.vector.fb.length": "186",
                    "simulation_info.netlist_path": str(net_file),
                    "simulation_info.analysis": "POP+AC",
                },
            }

        with (
            mock.patch("simplis_v4.native_runner.resolve_runtime", return_value=fake_runtime),
            mock.patch("simplis_v4.native_runner.run_script_with_watchdog", side_effect=fake_watchdog),
        ):
            res = native_runner.run_native(
                schem_small,
                self.tmp / "out_native",
                group_vectors={"simplis_pop1": ["#VOUT"], "simplis_ac1": ["#FB"]},
                scalar_expressions={"simplis_pop1": {"vout_mean": "Mean1(Vec('#VOUT'))"}},
                param_overrides={"R1.VALUE": "10k"},
                patcher=fake_patcher,
                max_raw_mb=50.0,
            )
            self.assertTrue(res["completed"])
            self.assertEqual(len(res["vectors"]), 2)
            self.assertAlmostEqual(res["scalar_metrics"]["simplis_pop1"]["vout_mean"], 5.0)
            self.assertEqual(len(patched_calls), 1)
            self.assertEqual(patched_calls[0][1], {"R1.VALUE": "10k"})
            self.assertTrue(res["diagnostics"]["ok"])

    def test_run_native_sweep_single_session_mocked(self) -> None:
        proj = self.tmp / "nat_sweep"
        proj.mkdir()
        schem = proj / "buck.sxsch"
        schem.write_text("SIMetrixFile\n.OPTIONS PSP_NPT=500\n", encoding="utf-8")

        fake_runtime = {
            "watchdog_ready": True,
            "executable": str(self.tmp / "SIMetrix.exe"),
            "errors": [],
            "warnings": [],
        }

        def fake_watchdog(*, simetrix_exe, script, status_file, work_dir, message_log, job_id, config, assess_completion):
            cases_root = work_dir / "cases"
            (cases_root / "c1" / "scalar-metrics.txt").write_text("simplis_tran1.vout_mean=4.98\n", encoding="utf-8")
            (cases_root / "c2" / "scalar-metrics.txt").write_text("simplis_tran1.vout_mean=5.02\n", encoding="utf-8")
            return {
                "ok": True,
                "classification": "script_complete",
                "timeline": [{"progressed": True}],
                "recent_error_files": [],
                "status_values": {
                    "completion_token": "true",
                    "case.c1.simplis_exit_code": "0",
                    "case.c1.simulation_has_errors": "0",
                    "case.c1.simulator_status": "Complete",
                    "case.c1.done": "true",
                    "case.c2.simplis_exit_code": "0",
                    "case.c2.simulation_has_errors": "0",
                    "case.c2.simulator_status": "Complete",
                    "case.c2.done": "true",
                },
            }

        with (
            mock.patch("simplis_v4.native_runner.resolve_runtime", return_value=fake_runtime),
            mock.patch("simplis_v4.native_runner.run_script_with_watchdog", side_effect=fake_watchdog),
        ):
            sweep = native_runner.run_native_sweep(
                schem,
                self.tmp / "out_sweep",
                cases=[
                    {"case_id": "c1", "params": {"V1.VALUE": "9"}},
                    {"case_id": "c2", "params": {"V1.VALUE": "15"}},
                ],
                scalar_expressions={"simplis_tran1": {"vout_mean": "Mean1(Vec('#VOUT'))"}},
                skip_show_export=True,
            )
            self.assertTrue(sweep["completed"])
            self.assertEqual(len(sweep["cases"]), 2)
            self.assertAlmostEqual(sweep["cases"][0]["scalar_metrics"]["simplis_tran1"]["vout_mean"], 4.98)
            self.assertAlmostEqual(sweep["cases"][1]["scalar_metrics"]["simplis_tran1"]["vout_mean"], 5.02)


if __name__ == "__main__":
    unittest.main()
