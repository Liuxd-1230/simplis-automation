"""Task-level regressions for editing, native preview and scoped agent reads."""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from simplis_v4.cli import main
from simplis_v4.mcp_server import _bounded, _inside, _sheet
from simplis_v4.schematic_dom import build_netgraph, parse_schematic

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/native/acot_buck/buck_pop_ac.sxsch"


def cli(*args):
    out = io.StringIO()
    with redirect_stdout(out):
        code = main([str(a) for a in args])
    return code, json.loads(out.getvalue())


class AgentEntryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.views = self.root / "review with spaces"

    def test_series_edit_and_preview_are_local_and_copy_based(self):
        for child in EXAMPLE.parent.glob("*.sxcmp"):
            shutil.copy2(child, self.root / child.name)
        edited = self.root / "probe.sxsch"
        original = EXAMPLE.read_bytes()
        code, result = cli("schem", "insert-series", EXAMPLE, "--ref", "VIN1", "--pin", "P",
                           "--device", "InlineCurrentProbe", "--new-ref", "IPRB_VIN", "--out", edited)
        self.assertEqual(code, 0)
        self.assertTrue(result["netgraph_diff"]["intact"])
        nets = list(build_netgraph(parse_schematic(edited)).values())
        left = next(net for net in nets if ("VIN1", "P") in net)
        right = next(net for net in nets if ("XBUCK", "SUPPLY") in net)
        self.assertNotEqual(left, right)
        self.assertIn(("IPRB_VIN", "P"), left)
        self.assertIn(("IPRB_VIN", "N"), right)
        with patch("simplis_v4.preview.resolve_runtime", side_effect=AssertionError):
            code, result = cli("schem", "preview", EXAMPLE, "--after", edited, "--out-dir", self.views)
        self.assertEqual(code, 0)
        self.assertFalse(result["export_completed"])
        script = Path(result["script"]).read_text(encoding="utf-8")
        for name in ("before", "after"):
            self.assertIn(f'CopyClipSchem /file "{self.views / (name + ".png")}" /format png /vp 1800 1200', script)
            self.assertTrue((self.views / name / "buck_core.sxcmp").is_file())
        self.assertNotIn("SaveAs", script)
        self.assertNotIn("simplis_run", script)
        self.assertEqual(script.count("CloseSheet /force"), 2)
        self.assertEqual(EXAMPLE.read_bytes(), original)

    def test_completion_token_without_a_png_is_not_success(self):
        process = {"classification": "script_complete", "ok": True,
                   "status_values": {"script_started": "true", "completion_token": "true"}}
        rt = {"watchdog_ready": True, "executable": "mocked"}
        with (patch("simplis_v4.preview.resolve_runtime", return_value=rt),
              patch("simplis_v4.preview.run_script_with_watchdog", return_value=process)):
            code, result = cli("schem", "preview", EXAMPLE, "--out-dir", self.views, "--live")
        self.assertEqual(code, 1)
        self.assertFalse(result["export_completed"])
        self.assertIn("PNG", result["error"])

    def test_reject_child_containers_existing_outputs_and_hostile_paths(self):
        from simplis_v4.preview import preview

        with self.assertRaises(ValueError):
            preview(EXAMPLE.with_suffix(".sxcmp"), self.views)
        with self.assertRaises(ValueError):
            preview(EXAMPLE, self.root / 'foo\ncommand')
        self.views.mkdir()
        (self.views / "before.png").write_bytes(b"keep")
        with self.assertRaises(ValueError):
            preview(EXAMPLE, self.views)
        self.assertEqual((self.views / "before.png").read_bytes(), b"keep")

    def test_mcp_rejects_escaped_sheets_and_oversized_tool_replies(self):
        with self.assertRaisesRegex(ValueError, "outside"):
            _inside(self.root, "../a.txt")
        source = self.root / "top.sxsch"
        source.write_bytes(EXAMPLE.read_bytes().replace(b"buck_core.sxcmp", b"../buck_core.sxcmp"))
        with self.assertRaisesRegex(ValueError, "outside"):
            _sheet(self.root, source.name)
        with self.assertRaisesRegex(ValueError, "24 KiB"):
            _bounded({"data": "测" * 9000})


if __name__ == "__main__":
    unittest.main()
