"""ACOT entry point tests. Only the watchdog is faked; no simulator is launched."""

import cmath
from contextlib import redirect_stdout
import io
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from simplis_v4 import acot
from simplis_v4.cli import main


def _fake_watchdog(*, work_dir, **kwargs):
    """Write synthetic Show/stage evidence, or the intentional trigger error."""
    source = work_dir / "source"
    top = source / acot._SOURCE.name
    core = (source / "buck_core.sxcmp").read_text(encoding="utf-8")
    if 'name="VREF" value="50"' in core:
        (work_dir / "failure.err").write_text("Error Message ID: 5020\nError Message ID: 5039\n")
        return {"ok": False, "classification": "simulator_error_artifact"}
    net = source / "SIMPLIS_Data" / "buck_pop_ac.net"
    net.parent.mkdir()
    net.write_text(f"* {top.as_posix()}\n.END\n", encoding="utf-8")
    state = dict.fromkeys(("simulation_started", "simulation_returned", "errors_collected",
                           "vector_export_done", "completion_token"), "true")
    state.update(simplis_exit_code="0", simulation_has_errors="0", simulator_status="None",
                 simulation_errors="<none>", groups="simplis_pop1 simplis_ac1")
    state["simulation_info.netlist_path"] = "False"
    for group, names in acot._GROUPS.items():
        state[f"group.{group}.selected"] = "true"
        for name in names:
            slug = acot._vector_slug(name)
            path = work_dir / "vectors" / f"{group}_{slug}.txt"
            if group == "simplis_pop1":
                val = 1.211 if name == "#VOUT" else 5.0
                path.write_text(f"time {slug}\n0 {val}\n1e-5 {val}\n")
                count = 2
            else:
                # Synthetic straight-line log-f points with known fc, PM and GM.
                count = 186
                with path.open("w") as out:
                    out.write(f"freq {slug}\n")
                    for i in range(count):
                        f = 1e3 * 5000 ** (i / (count - 1))
                        x = math.log10(f / 172684)
                        z = -cmath.rect(10 ** (-x), math.radians(-98.89 - 81.11 / .943 * x))
                        if name == acot._AC[1]:
                            z = 1 + 0j
                        out.write(f"{f} ({z.real},{z.imag})\n")
            state[f"group.{group}.vector.{slug}.length"] = str(count)
    return {"ok": True, "status_values": state, "timeline": [{"progressed": True}]}


class AcotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name).resolve() / "first run"

    def cli(self, *flags):
        output = io.StringIO()
        with redirect_stdout(output):
            rc = main(["acot", "--out-dir", str(self.out), *flags])
        data = json.loads(output.getvalue())
        self.assertEqual(json.loads((self.out / "acceptance.json").read_text(encoding="utf-8")), data)
        return rc, data

    def test_offline_without_runtime_and_no_overwrite(self):
        with mock.patch("simplis_v4.acot.resolve_runtime", side_effect=AssertionError):
            rc, report = self.cli("--offline")
        self.assertEqual(rc, 0)
        self.assertFalse(report["native_accepted"])
        self.assertEqual(report["bode"]["point_count"], 186)
        with self.assertRaisesRegex(ValueError, "new or empty"):
            acot.run_acot(self.out, live=False)
        with self.assertRaisesRegex(ValueError, "require --live"):
            acot.run_acot(self.out, live=False, negative_control=True)

    def test_clean_machine_has_an_actionable_failure(self):
        rt = {"watchdog_ready": False, "errors": [{"code": "missing_executable"}], "warnings": []}
        with mock.patch("simplis_v4.acot.resolve_runtime", return_value=rt):
            rc, report = self.cli("--live")
        self.assertEqual(rc, 1)
        self.assertIn("doctor", report["error"])
        self.assertIn("missing_executable", report["error"])
        self.assertFalse(report["native_accepted"])

    def simulate(self, *, watchdog=_fake_watchdog, control=False):
        rt = {"watchdog_ready": True, "executable": "mocked-no-simulator"}
        with (mock.patch("simplis_v4.acot.resolve_runtime", return_value=rt),
              mock.patch("simplis_v4.native_runner.resolve_runtime", return_value=rt),
              mock.patch("simplis_v4.native_runner.run_script_with_watchdog", side_effect=watchdog)):
            return self.cli("--live", *(["--negative-control"] if control else []))

    def test_control_changes_only_staged_copy_then_restores_baseline(self):
        rc, report = self.simulate(control=True)
        self.assertEqual(rc, 0, report)
        self.assertTrue(report["source_unchanged"])
        self.assertTrue(report["native_accepted"])
        self.assertEqual(report["control"]["ids"], ["5020", "5039"])
        self.assertAlmostEqual(report["pop"]["inductor_mean_a"], 5)
        self.assertAlmostEqual(report["bode"]["fc_hz"], 172684)
        self.assertEqual(len(report["vectors"]), 4)
        core = Path("execution/source/buck_core.sxcmp")
        orig = (acot._SOURCE.parent / core.name).read_bytes()
        self.assertEqual((self.out / "baseline" / core).read_bytes(), orig)
        self.assertNotEqual((self.out / "trigger-50v" / core).read_bytes(), orig)

    def test_incomplete_or_conflicting_evidence_fails_even_with_completion_token(self):
        for key, value in (("group.simplis_ac1.vector.xbuck_xsense_fb.length", "187"),
                           ("simulation_info.netlist_path", "different.net")):
            with self.subTest(key=key):
                self.out = self.out.parent / key
                def corrupt(**kwargs):
                    result = _fake_watchdog(**kwargs)
                    result["status_values"][key] = value
                    return result
                rc, report = self.simulate(watchdog=corrupt)
                self.assertEqual(rc, 1)
                self.assertFalse(report["native_accepted"])

    def test_negative_control_rejects_wrong_failure(self):
        rc, report = self.simulate(watchdog=lambda **k: {"ok": False}, control=True)
        self.assertEqual(rc, 1)
        self.assertIn("5020", report["error"])
        self.assertFalse((self.out / "baseline").exists())

    def test_an_old_fixture_or_positive_pm_alone_cannot_pass_native(self):
        _, report = self.cli("--offline")
        with self.assertRaisesRegex(ValueError, "fc_hz"):
            acot._check_scan(report["bode"], live=True)
        invalid = dict(report["bode"], fc_hz=172684, pm_deg=81.11, gm_db=-37.67)
        with self.assertRaisesRegex(ValueError, "gm_db"):
            acot._check_scan(invalid, live=True)


if __name__ == "__main__":
    unittest.main()
