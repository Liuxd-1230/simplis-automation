"""Optional thin MCP server wrapping the `simplis_v4` Core API.

The primary interface for SIMPLIS Automation v4 is the pure-stdlib Core API +
CLI (`simplis` / `scripts/simplis_tools.py`).  Enable this optional thin wrapper
only when you want direct MCP tool access (e.g., for IDE integration or future
live-session / interactive UI extensions).

Requires optional dependency: ``pip install -e .[mcp]``
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def _inside(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Path is outside the configured SIMPLIS_MCP_WORKSPACE")
    return path


def _bounded(data: dict[str, Any]) -> dict[str, Any]:
    # Bound successful tool payloads, not the simulator's source files. Never
    # silently truncate or spill raw design data to another location.
    if len(json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")) > 24576:
        raise ValueError("Result exceeds 24 KiB; narrow the query, select a ref/columns or use the local CLI.")
    return data


def _sheet(root: Path, name: str) -> Path:
    from .schematic_dom import parse_schematic

    source = _inside(root, name)
    if source.suffix.lower() not in {".sxsch", ".sxcmp"}:
        raise ValueError("Expected a native .sxsch or .sxcmp")
    # NetGraph and layout look up child symbols too. Check paths before
    # either helper can open a child referenced by the document.
    for instance in parse_schematic(source).instances:
        if instance.attr_type == "component":
            child = _inside(root, str(source.parent / instance.path))
            if child.suffix.lower() != ".sxcmp":
                raise ValueError("Expected a native child .sxcmp")
    return source


def create_server() -> Any:
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:  # pragma: no cover - optional extra
        raise RuntimeError(
            "FastMCP requires the optional 1.x SDK. Install with: pip install -e '.[mcp]'"
        ) from exc

    mcp = FastMCP("simplis-automation-v4")
    root = Path(os.environ.get("SIMPLIS_MCP_WORKSPACE") or Path.cwd()).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("SIMPLIS_MCP_WORKSPACE must be a directory")
    install_root = os.environ.get("SIMPLIS_INSTALL")
    allow_compiler = os.environ.get("SIMPLIS_MCP_ALLOW_COMPILER") == "1"

    def installation(requested: str | None) -> str | None:
        if requested and (not install_root or Path(requested).resolve() != Path(install_root).resolve()):
            raise ValueError("Configure SIMPLIS_INSTALL on the server instead of selecting a different installation")
        return install_root

    @mcp.tool()
    def doctor(install: str | None = None) -> dict[str, Any]:
        """Static SIMetrix/SIMPLIS 8.40 runtime & capability check (never launches simulator)."""
        from .runtime import resolve_runtime

        data = resolve_runtime(install=installation(install))
        data.pop("candidates", None)
        return _bounded(data)

    @mcp.tool()
    def find_device(query: str, official: bool = False, install: str | None = None) -> dict[str, Any]:
        """Bilingual functional lookup in curated 8.40 reference and installed .sxslb libraries."""
        from .device_lookup import find_devices

        result = find_devices(query, official=official, install=installation(install), limit=5)
        for match in result["matches"]:
            match.pop("definition", None)
        return _bounded(result)

    @mcp.tool()
    def model_interface(model_name: str, install: str | None = None) -> dict[str, Any]:
        """Inspect subcircuit pins and vars/params of an installed 8.40 .lb model."""
        from .device_lookup import lookup_model_interface

        return _bounded(lookup_model_interface(model_name, install=installation(install), limit=5))

    @mcp.tool()
    def inspect_schematic(path: str, ref: str | None = None) -> dict[str, Any]:
        """List up to 50 native instances. Pass ref for one instance and its nets."""
        from .schematic_dom import inspect_schematic as _inspect

        data = _inspect(_sheet(root, path))
        data["instance_count"] = len(data["instances"])
        data["wire_count"] = len(data.pop("wires"))
        if ref:
            data["instances"] = [r for r in data["instances"] if r["ref"] == ref]
            data["nets"] = {k: pins for k, pins in data["nets"].items() if any(p[0] == ref for p in pins)}
        else:
            data["instances"] = [{k: r[k] for k in ("ref", "symbol", "type", "x", "y")}
                                 for r in data["instances"][:50]]
            data["instances_truncated"] = data["instance_count"] > 50
            data["net_count"] = len(data.pop("nets"))
        return _bounded(data)

    @mcp.tool()
    def lint_schematic(path: str) -> dict[str, Any]:
        """Run static aesthetic & geometric layout linter on a native .sxsch/.sxcmp file."""
        from .layout_engine import lint_schematic as _lint
        from .schematic_dom import parse_schematic

        return _bounded(_lint(parse_schematic(_sheet(root, path))))

    @mcp.tool()
    def measure_waveform(
        path: str,
        columns: list[str] | None = None,
        start: float | None = None,
        end: float | None = None,
    ) -> dict[str, Any]:
        """O(1)-memory streaming time-weighted measurement of a .t2[.gz] or Show waveform."""
        from .measurements import measure_t2

        return _bounded(measure_t2(_inside(root, path), columns=columns, start=start, end=end))

    @mcp.tool()
    def analyze_bode(
        path: str,
        num: str | None = None,
        den: str | None = None,
        negate: bool = True,
        den_file: str | None = None,
        point_offset: int = 0,
        point_limit: int = 0,
    ) -> dict[str, Any]:
        """Signed local PM and worst GM; no stability verdict. Explicitly set negate (MCP default true).
        Supply num/den .f2 columns OR a Show pair via den_file. Request up to 32 points per page.
        """
        from .measurements import analyze_bode as _bode, bode_summary

        if not 0 <= point_limit <= 32 or point_offset < 0:
            raise ValueError("Use nonnegative point_offset and 0 <= point_limit <= 32")
        source = _inside(root, path)
        pair = (source, _inside(root, den_file)) if den_file is not None else source
        data = _bode(pair, num=num, den=den, negate=negate)
        result = bode_summary(data)
        if point_limit:
            result["point_offset"] = point_offset
            result["points"] = data["points"][point_offset:point_offset + point_limit]
            result["points_truncated"] = point_offset > 0 or point_limit < data["point_count"]
        return _bounded(result)

    @mcp.tool()
    def diagnose_run(run_dir: str) -> dict[str, Any]:
        """Parse SIMPLIS/Verilog error files and logs into structured root causes and fixes."""
        from .diagnostics import diagnose_run as _diagnose

        run = _inside(root, run_dir)
        for item in run.rglob("*"):
            _inside(root, str(item))
        data = _diagnose(run)
        data["findings_truncated"] = len(data["findings"]) > 8
        data["findings"] = data["findings"][:8]
        return _bounded(data)

    @mcp.tool()
    def check_verilog(verilog_path: str, install: str | None = None) -> dict[str, Any]:
        """Run static iverilog syntax/compile check using 8.40's bundled Icarus Verilog."""
        from .verilog_bridge import check_verilog_syntax

        if not allow_compiler or not install_root:
            raise ValueError("Compiler disabled; trusted projects require server opt-in and SIMPLIS_INSTALL")
        return _bounded(check_verilog_syntax(_inside(root, verilog_path), install=installation(install)))

    return mcp


def main() -> int:  # pragma: no cover - CLI entrypoint for optional MCP server
    server = create_server()
    server.run()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
