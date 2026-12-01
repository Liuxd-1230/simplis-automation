"""Optional thin MCP server wrapping the `simplis_v4` Core API.

The primary interface for SIMPLIS Automation v4 is the pure-stdlib Core API +
CLI (`simplis` / `scripts/simplis_tools.py`).  Enable this optional thin wrapper
only when you want direct MCP tool access (e.g., for IDE integration or future
live-session / interactive UI extensions).

Requires optional dependency: ``pip install -e .[mcp]``
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def create_server() -> Any:
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:  # pragma: no cover - optional extra
        raise RuntimeError(
            "Optional MCP dependency is not installed. Install with: pip install -e .[mcp]"
        ) from exc

    mcp = FastMCP("simplis-automation-v4")

    @mcp.tool()
    def doctor(install: str | None = None) -> dict[str, Any]:
        """Static SIMetrix/SIMPLIS 8.40 runtime & capability check (never launches simulator)."""
        from .runtime import resolve_runtime

        return resolve_runtime(install=install)

    @mcp.tool()
    def find_device(query: str, official: bool = False, install: str | None = None) -> dict[str, Any]:
        """Bilingual functional lookup in curated 8.40 reference and installed .sxslb libraries."""
        from .device_lookup import find_devices

        return find_devices(query, official=official, install=install)

    @mcp.tool()
    def model_interface(model_name: str, install: str | None = None) -> dict[str, Any]:
        """Inspect subcircuit pins and vars/params of an installed 8.40 .lb model."""
        from .device_lookup import lookup_model_interface

        return lookup_model_interface(model_name, install=install)

    @mcp.tool()
    def inspect_schematic(path: str) -> dict[str, Any]:
        """Inspect a native .sxsch/.sxcmp file: instances, parameters, NetGraph, and free regions."""
        from .schematic_dom import inspect_schematic as _inspect

        return _inspect(Path(path))

    @mcp.tool()
    def lint_schematic(path: str) -> dict[str, Any]:
        """Run static aesthetic & geometric layout linter on a native .sxsch/.sxcmp file."""
        from .layout_engine import lint_schematic as _lint
        from .schematic_dom import parse_schematic

        return _lint(parse_schematic(Path(path)))

    @mcp.tool()
    def measure_waveform(
        path: str,
        columns: list[str] | None = None,
        start: float | None = None,
        end: float | None = None,
    ) -> dict[str, Any]:
        """O(1)-memory streaming time-weighted measurement of a .t2[.gz] or Show waveform."""
        from .measurements import measure_t2

        return measure_t2(Path(path), columns=columns, start=start, end=end)

    @mcp.tool()
    def analyze_bode(
        path: str,
        num: str | None = None,
        den: str | None = None,
        negate: bool = True,
    ) -> dict[str, Any]:
        """Compute crossover fc, PM, and global minimum GM across all -180 deg crossings."""
        from .measurements import analyze_bode as _bode

        return _bode(Path(path), num=num, den=den, negate=negate)

    @mcp.tool()
    def diagnose_run(run_dir: str) -> dict[str, Any]:
        """Parse SIMPLIS/Verilog error files and logs into structured root causes and fixes."""
        from .diagnostics import diagnose_run as _diagnose

        return _diagnose(Path(run_dir))

    @mcp.tool()
    def check_verilog(verilog_path: str, install: str | None = None) -> dict[str, Any]:
        """Run static iverilog syntax/compile check using 8.40's bundled Icarus Verilog."""
        from .verilog_bridge import check_verilog_syntax

        return check_verilog_syntax(Path(verilog_path), install=install)

    return mcp


def main() -> int:  # pragma: no cover - CLI entrypoint for optional MCP server
    server = create_server()
    server.run()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
