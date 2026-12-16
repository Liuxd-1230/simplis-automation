from pathlib import Path
import tempfile
import unittest

from simplis_v4.diagnostics import diagnose_run
from simplis_v4.execution import build_simulation_script
from simplis_v4.measurements import validate_f2, validate_t2
from simplis_v4.watchdog import solver_diagnostics

ROOT = Path(__file__).resolve().parents[1]


class PopAcTests(unittest.TestCase):
    def test_real_trigger_failure_preserves_number_and_explanation(self):
        result = solver_diagnostics([ROOT / "tests/fixtures/pop_ac/trigger_5020.err"])
        self.assertEqual(result["messages"][0]["error_id"], "5020")
        self.assertIn("without registering", result["messages"][0]["text"])
        self.assertIn("triggering condition", result["messages"][0]["text"])

    def test_skipped_ac_is_not_the_trigger_cause(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ac.err").write_text("Error Message ID: 5039\nAC analysis will not be performed.")
            report = diagnose_run(root)
            self.assertFalse(report["ok"])
            self.assertEqual(report["findings"][0]["role"], "consequence")
            self.assertIsNone(report["primary_error_code"])
            self.assertNotIn("5020", report["error_ids"])
            (root / "pop.err").write_bytes((ROOT / "tests/fixtures/pop_ac/trigger_5020.err").read_bytes())
            (root / "solver.log").write_text(".NODE_MAP 22 #FB\n")
            report = diagnose_run(root)
            self.assertEqual(report["primary_error_code"], "POP_TRIGGER_TIMEOUT")
            self.assertEqual(report["error_count"], 2)
            self.assertIn("VREF", report["next_step"])
            self.assertNotIn("increase", report["next_step"].lower())

    def test_real_buck_complex_table_is_not_a_time_table(self):
        source = ROOT / "tests/fixtures/pop_ac/native_buck.f2"
        data = validate_f2(source)
        self.assertEqual(data["points"], 186)
        self.assertEqual((data["start_hz"], data["end_hz"]), (1000, 5000000))
        self.assertIn("V(XBUCK.XSENSE.#FB_DIV).REAL", data["columns"])
        with self.assertRaises(ValueError):
            validate_t2(source)

    def test_script_records_return_before_queries_and_guards_missing_group(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            script = build_simulation_script(
                schematic=root / "buck.sxsch",
                status_file=root / "status.txt",
                message_log=root / "messages.log",
                required_vectors={"simplis_ac1": ["#FB"]},
            )
        self.assertLess(script.index("Echo simulation_returned=true"), script.index("GetSIMPLISExitCode()"))
        self.assertIn("Set /temp SimplisSimulationHealthReportGlobalEnable=FALSE", script)
        self.assertLess(script.index("IF Search(v2_groups, 'simplis_ac1') >= 0 THEN"), script.index("SetGroup simplis_ac1"))


if __name__ == "__main__":
    unittest.main()
