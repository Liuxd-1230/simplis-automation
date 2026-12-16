"""Opt-in real local MCP protocol test. Requires pip install -e ".[mcp]"; no simulator."""

import asyncio
import math
from pathlib import Path
import sys
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


class McpStdioTests(unittest.IsolatedAsyncioTestCase):
    async def test_tools(self):
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "simplis_v4.mcp_server"],
            cwd=str(ROOT), env={"SIMPLIS_MCP_WORKSPACE": str(ROOT)},
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
            await asyncio.wait_for(client.initialize(), timeout=20)
            names = {t.name for t in (await client.list_tools()).tools}
            self.assertIn("analyze_bode", names)
            args = dict(path="tests/fixtures/pop_ac/native_buck.f2", num="V(XBUCK.XSENSE.#FB_DIV)",
                        den="V(XBUCK.XSENSE.#FB)", negate=True)
            result = await client.call_tool("analyze_bode", args)
            self.assertFalse(result.isError, result)
            data = result.structuredContent
            self.assertNotIn("points", data)
            self.assertFalse(data["stability_assessed"])
            self.assertEqual(data["phase_crossing_count"], 7)
            self.assertAlmostEqual(data["pm_deg"], 87.6134, places=3)
            page = await client.call_tool("analyze_bode", dict(args, point_offset=185, point_limit=8))
            self.assertEqual(len(page.structuredContent["points"]), 1)
            self.assertTrue(math.isclose(page.structuredContent["points"][0]["freq_hz"], 5e6))
            sheet = await client.call_tool("inspect_schematic", {
                "path": "examples/native/acot_buck/buck_pop_ac.sxsch", "ref": "VIN1"})
            self.assertEqual(sheet.structuredContent["instances"][0]["ref"], "VIN1")
            for name, payload, message in (
                ("analyze_bode", dict(args, point_limit=33), "32"),
                ("analyze_bode", dict(args, den_file="../escape.txt"), "outside"),
                ("inspect_schematic", {"path": "../escape.sxsch"}, "outside"),
                ("doctor", {"install": "../other"}, "server"),
                ("check_verilog", {"verilog_path": "example.v"}, "disabled"),
            ):
                result = await client.call_tool(name, payload)
                self.assertTrue(result.isError)
                self.assertIn(message, result.content[0].text)


if __name__ == "__main__":
    unittest.main()
