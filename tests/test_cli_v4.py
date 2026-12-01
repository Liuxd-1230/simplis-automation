"""End-to-end CLI integration tests for SIMPLIS Automation v4 (no simulator GUI launches)."""

from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout

from simplis_v4.cli import main as cli_main
from simplis_v4.verilog_bridge import DigitalControllerSpec

ROOT = Path(__file__).resolve().parents[1]


def _run_cli(*argv: str) -> tuple[int, dict]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = cli_main(list(argv))
    text = buf.getvalue().strip()
    return code, json.loads(text) if text else {}


class CliV4Tests(unittest.TestCase):
    def test_design_multiphase_buck_with_compensator_and_matrix(self) -> None:
        code, data = _run_cli(
            "design", "buck",
            "--vin", "12", "--vout", "1.2", "--iout", "40", "--fsw", "500k",
            "--n-phases", "4", "--di-step", "20", "--dv-step", "30m",
            "--comp-fc", "50k", "--comp-type", "type3", "--matrix",
        )
        self.assertEqual(code, 0)
        self.assertIn("buck", data["topology"])
        self.assertIn("compensator", data)
        self.assertIn("verification_matrix", data)

    def test_design_boost_rhpz_guardrail(self) -> None:
        code, data = _run_cli("design", "boost", "--vin", "12", "--vout", "24", "--iout", "4", "--fsw", "300k")
        self.assertEqual(code, 0)
        self.assertGreater(data["dynamics"]["f_rhpz_hz"], 0)
        self.assertAlmostEqual(data["dynamics"]["fc_max_hz"], data["dynamics"]["f_rhpz_hz"] / 4.0, places=3)

    def test_bode_cli_on_real_native_buck_f2_reports_global_min_gm(self) -> None:
        f2 = ROOT / "tests/fixtures/pop_ac/native_buck.f2"
        code, data = _run_cli(
            "bode", str(f2),
            "--num", "V(XBUCK.XSENSE.#FB_DIV)",
            "--den", "V(XBUCK.XSENSE.#FB)",
            "--negate",
        )
        self.assertEqual(code, 0)
        self.assertAlmostEqual(data["fc_hz"], 179862.0, delta=500.0)
        self.assertAlmostEqual(data["pm_deg"], 87.61, delta=0.5)
        self.assertAlmostEqual(data["gm_db"], 18.636, delta=0.1)

    def test_diagnose_cli_on_real_5020_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            err = run_dir / "input.ckt.err"
            err.write_text((ROOT / "tests/fixtures/pop_ac/trigger_5020.err").read_text(encoding="utf-8"), encoding="utf-8")
            code, data = _run_cli("diagnose", str(run_dir))
            self.assertEqual(code, 0)
            self.assertTrue(any(f["error_id"] == "5020" for f in data["findings"]))

    def test_schem_inspect_patch_diff_motifs(self) -> None:
        src = ROOT / "examples/native/acot_buck/buck_pop_ac.sxsch"
        code, info = _run_cli("schem", "inspect", str(src))
        self.assertEqual(code, 0)
        self.assertGreater(len(info["instances"]), 0)

        code, motifs = _run_cli("schem", "motifs")
        self.assertEqual(code, 0)
        self.assertGreaterEqual(len(motifs["motifs"]), 13)

        with tempfile.TemporaryDirectory() as tmp:
            import shutil
            for f in src.parent.glob("*.sxcmp"):
                shutil.copy2(f, Path(tmp) / f.name)
            out = Path(tmp) / "patched.sxsch"
            # Patch DC source value safely
            dc_ref = next(i["ref"] for i in info["instances"] if i["symbol"] == "dc_source")
            code, patch_res = _run_cli("schem", "patch-params", str(src), "--set", f"{dc_ref}.VALUE=15", "--out", str(out))
            self.assertEqual(code, 0)
            self.assertTrue(out.is_file())
            code, diff_res = _run_cli("schem", "diff-net", str(src), str(out))
            self.assertEqual(code, 0)
            self.assertTrue(diff_res["intact"])

    def test_digital_generate_and_stability_lco_zbode(self) -> None:
        spec = DigitalControllerSpec.from_pid(kp=0.4, ki=12000.0, kd=1e-6, fs_hz=500e3, name="cli_dpid")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec_path = root / "spec.json"
            spec.save(spec_path)
            gen_dir = root / "gen"
            code, gen = _run_cli("digital", "generate", str(spec_path), "--out-dir", str(gen_dir))
            self.assertEqual(code, 0)
            self.assertTrue(Path(gen["files"]["verilog"]).is_file())
            self.assertTrue(Path(gen["files"]["dtf_subcircuit"]).is_file())
            self.assertTrue(Path(gen["files"]["system_designer_recipe"]).is_file())

            code, lco = _run_cli("stability", "lco", "--vin", "12", "--vout", "1.2", "--adc-bits", "10", "--adc-vref", "2", "--dpwm-bits", "8")
            self.assertEqual(code, 0)
            self.assertFalse(lco["lco_free_necessary"])

            plant_path = root / "plant.json"
            plant_path.write_text(json.dumps({"vin": 12.0, "l_h": 1e-6, "c_f": 100e-6, "esr_ohm": 0.005, "r_load": 0.24, "delay_s": 2e-6}), encoding="utf-8")
            code, zb = _run_cli("stability", "z-bode", str(spec_path), "--plant", str(plant_path), "--points", "40")
            self.assertEqual(code, 0)
            self.assertIn("closed_loop", zb)
            self.assertIn("loop_bode", zb)

    def test_find_bilingual_reference(self) -> None:
        code, data = _run_cli("find", "测量支路电流")
        self.assertEqual(code, 0)
        self.assertTrue(any(m["name"] == "InlineCurrentProbe" for m in data["matches"]))


if __name__ == "__main__":
    unittest.main()
