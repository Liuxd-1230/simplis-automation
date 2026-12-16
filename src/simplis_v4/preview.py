"""Generate a reviewable native PNG export script; launch only on explicit opt-in."""

from __future__ import annotations

from pathlib import Path
import struct
from typing import Any
import zlib

from .execution import _quote_path, _quote_string
from .io import sha256_file, write_json
from .native_runner import snapshot_native
from .run_storage import fresh_directory
from .runtime import resolve_runtime
from .watchdog import WatchdogConfig, run_script_with_watchdog


def _png_record(path: Path) -> dict[str, Any]:
    """Reject missing, truncated or corrupt exports; not a visual inspection."""
    if not path.is_file() or not 45 <= path.stat().st_size <= 64 * 1024 * 1024:
        raise ValueError(f"Expected a new PNG export (up to 64 MiB): {path.name}")
    data = path.read_bytes()
    offset = 8
    width = height = payload_size = 0
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError(f"Not a PNG: {path.name}")
    while offset + 12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, offset)
        end = offset + 8 + length
        if end + 4 > len(data) or zlib.crc32(data[offset + 4:end]) != struct.unpack_from(">I", data, end)[0]:
            raise ValueError(f"Truncated or corrupt PNG chunk: {path.name}")
        if offset == 8:
            if kind != b"IHDR" or length != 13:
                break
            width, height = struct.unpack_from(">II", data, offset + 8)
        elif kind == b"IDAT":
            payload_size += length
        elif kind == b"IEND" and not length and width and height and payload_size:
            return {"file": path.name, "width": width, "height": height, "sha256": sha256_file(path)}
        offset = end + 4
    raise ValueError(f"Incomplete PNG: {path.name}")


def preview(source: str | Path, out: str | Path, *, after: str | Path | None = None,
            live: bool = False, install: str | None = None) -> dict[str, Any]:
    """Stage one or two editable hierarchies in a fresh directory, never save back."""
    sheets = {"before": Path(source).resolve()}
    if after is not None:
        sheets["after"] = Path(after).resolve()
    if any(path.suffix.casefold() != ".sxsch" for path in sheets.values()):
        raise ValueError("Preview a top-level .sxsch, not a .sxcmp; keep each hierarchy beside its sheet.")
    if any(c in str(out) for c in ('"', "'", "\r", "\n", "{", "}")):
        raise ValueError("Unsupported characters in SIMetrix script or output path")
    root = fresh_directory(Path(out))
    script = root / "preview.sxscr"
    status = root / "preview-status.txt"
    log = root / "native.log"
    lines = [
        "Set EchoOn", "Let v4_settle = Sleep(3)",
        f"RedirectMessages dup {_quote_path(log)}",
        f"Let v4_status = OpenEchoFile({_quote_string(status)}, 'w')",
        "Echo script_started=true", "Let v4_close = CloseEchoFile()",
    ]
    for name, sheet in sheets.items():
        staged = snapshot_native(sheet, sheet.parent, root / name)
        lines.extend([
            f"OpenSchem /cd {_quote_path(staged)}",
            f"CopyClipSchem /file {_quote_path(root / (name + '.png'))} /format png /vp 1800 1200",
            "CloseSheet /force",
        ])
    lines.extend([
        f"Let v4_status = OpenEchoFile({_quote_string(status)}, 'a')",
        "Echo completion_token=true", "Let v4_close = CloseEchoFile()",
        "RedirectMessages flush", "RedirectMessages off", "Quit", "",
    ])
    script.write_text("\n".join(lines), encoding="utf-8")
    result: dict[str, Any] = {
        "mode": "live" if live else "script_only", "script": str(script), "ok": not live,
        "export_completed": False, "images": [], "visual_reviewed": False, "electrical_validated": False,
    }
    if live:
        rt = resolve_runtime(install=install)
        if not rt["watchdog_ready"]:
            result["error"] = "Run doctor --format text and check the 8.40 GUI and SxCommand installation."
        else:
            process = run_script_with_watchdog(
                simetrix_exe=Path(rt["executable"]), script=script, status_file=status,
                work_dir=root, message_log=log, job_id=root.name,
                config=WatchdogConfig(hard_timeout=90), assess_completion=False,
            )
            result["classification"] = process["classification"]
            state = process.get("status_values", {})
            if not process["ok"] or state.get("completion_token") != "true" or state.get("script_started") != "true":
                result["error"] = ("Save and close existing SIMetrix sessions yourself before retrying."
                                   if process["classification"] == "unrelated_instance_present"
                                   else "Check native.log, preview-status.txt and the staged sheet hierarchy.")
            else:
                try:
                    result["images"] = [_png_record(root / f"{name}.png") for name in sheets]
                    result.update(ok=True, export_completed=True)
                except (ValueError, OSError) as exc:
                    result["error"] = str(exc)
    write_json(root / "preview.json", result)
    return result
