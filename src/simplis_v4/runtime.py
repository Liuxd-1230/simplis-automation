"""Static SIMetrix/SIMPLIS 8.40 runtime & capability discovery (pure stdlib)."""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, Mapping


_EXECUTABLE_KEYS = ("executable", "simetrix_exe", "exe")
_SYMBOL_LIBRARY_KEYS = ("symbol_library", "symbol_lib_dir", "symbol_library_dir", "symbol_library_path")
_PROJECT_FILES = ("simplis-runtime.json", ".simplis-runtime.json")

_KEY_840_LIBS = {
    "system_designer": "SIMPLIS_SYSTEMDESIGNER.sxslb",
    "system_designer_probes": "SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb",
    "system_designer_pwms": "SIMPLIS_SYSTEMDESIGNER_PWMs.sxslb",
    "discrete_time_filters": "simplis_discrete_time_filters.sxslb",
    "analog_functions": "simplis_analog_functions.sxslb",
    "simplis_core": "simplis.sxslb",
    "dvm": "SIMPLIS_DVM_ADVANCED.sxslb",
}


def _issue(code: str, message: str, **details: Any) -> dict[str, Any]:
    return {"code": code, "message": message, **({"details": details} if details else {})}


def _first_value(values: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    return next((values[k] for k in keys if values.get(k) is not None and str(values[k]).strip()), None)


def normalize_version(value: Any) -> str | None:
    match = re.search(r"(?<!\d)(\d+)\.(\d+)", str(value or ""))
    if not match:
        return None
    major, minor = match.groups()
    return f"{int(major)}.{minor.rstrip('0') or '0'}"


def startup_command(executable: str | Path, script: str | Path) -> list[str]:
    """Build a SIMetrix 8.40 /s startup command that preserves spaces in script paths."""
    path = Path(script)
    argument = str(path)
    if any(c.isspace() for c in argument):
        name = path.as_posix()
        if "'" in name:
            raise ValueError("SIMetrix Execute script path cannot contain an apostrophe")
        argument = f"Let sa_startup_result = Execute('{name}')"
    return [str(executable), "/s", argument]


def _file_version(path: Path) -> str | None:
    if os.name != "nt" or not path.is_file():
        return None
    api = ctypes.WinDLL("version", use_last_error=True)
    size_fn = api.GetFileVersionInfoSizeW
    size_fn.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32)]
    size_fn.restype = ctypes.c_uint32
    unused = ctypes.c_uint32()
    size = size_fn(str(path), ctypes.byref(unused))
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    get_fn = api.GetFileVersionInfoW
    get_fn.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    if not get_fn(str(path), 0, size, data):
        return None
    pointer, length = ctypes.c_void_p(), ctypes.c_uint32()
    query = api.VerQueryValueW
    query.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32)]
    if not query(data, "\\", ctypes.byref(pointer), ctypes.byref(length)) or length.value < 52:
        return None
    fields = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint32))
    if fields[0] != 0xFEEF04BD:
        return None
    ms, ls = fields[2], fields[3]
    return f"{ms >> 16}.{ms & 65535}.{ls >> 16}.{ls & 65535}"


def _load_runtime_mapping(runtime: Mapping[str, Any] | str | Path | None) -> tuple[dict[str, Any], str | None, list[dict[str, Any]]]:
    if runtime is None:
        return {}, None, []
    if isinstance(runtime, Mapping):
        return dict(runtime), "explicit_mapping", []
    source = Path(runtime).expanduser().resolve()
    try:
        raw = json.loads(source.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError("Configuration root must be a JSON object")
    except (OSError, ValueError) as exc:
        return {}, str(source), [_issue("runtime_config_invalid", str(exc), path=str(source))]
    for key in (*_EXECUTABLE_KEYS, *_SYMBOL_LIBRARY_KEYS, "install", "install_root", "simplis_exe"):
        if raw.get(key):
            path = Path(str(raw[key])).expanduser()
            raw[key] = str(path if path.is_absolute() else source.parent / path)
    return raw, str(source), []


def _registry_locations() -> list[Path]:
    if os.name != "nt":
        return []
    import winreg

    found: list[Path] = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            for key_name in (
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\SIMetrix.exe",
            ):
                try:
                    with winreg.OpenKey(hive, key_name, 0, winreg.KEY_READ | view) as key:
                        if "App Paths" in key_name:
                            found.append(Path(winreg.QueryValueEx(key, "")[0]))
                            continue
                        for index in range(winreg.QueryInfoKey(key)[0]):
                            with winreg.OpenKey(key, winreg.EnumKey(key, index)) as item:
                                try:
                                    name = winreg.QueryValueEx(item, "DisplayName")[0]
                                    if re.search("simetrix|simplis", name, re.I):
                                        location = winreg.QueryValueEx(item, "InstallLocation")[0]
                                        if location.strip():
                                            found.append(Path(location))
                                except OSError:
                                    continue
                except OSError:
                    continue
    return found


def _common_locations() -> list[Path]:
    bases = {Path(os.environ[k]) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(k)}
    if os.name == "nt":
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for index in range(26):
            if mask & (1 << index):
                drive = Path(f"{chr(65 + index)}:/")
                if ctypes.windll.kernel32.GetDriveTypeW(str(drive)) == 3:
                    bases.update((drive, drive / "Program Files", drive / "Program Files (x86)"))
    names = ("SIMetrix840", "Simplis8.4", "SIMetrix")
    return [base / name for base in sorted(bases) for name in names]


def _parse_verilog_cfg(cfg_path: Path, bin_dir: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "cfg_path": str(cfg_path) if cfg_path.is_file() else None,
        "vpi_path": None,
        "iverilog_exe": None,
        "vvp_exe": None,
        "simulator": None,
        "ready": False,
    }
    vpi = bin_dir / "simplis_verilog.vpi"
    if vpi.is_file():
        info["vpi_path"] = str(vpi)
    if not cfg_path.is_file():
        return info
    values: dict[str, str] = {}
    for raw in cfg_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip().strip('"').strip("'")
    info["simulator"] = values.get("simulator")
    vdir_raw = values.get("verilog_bin_dir")
    if vdir_raw:
        is_abs = values.get("verilog_bin_dir_is_absolute", "false").lower() == "true"
        vdir = Path(vdir_raw) if is_abs else (bin_dir / vdir_raw).resolve()
        pre = vdir / values.get("preprocessor_binary", "iverilog.exe")
        sim = vdir / values.get("simulator_binary", "vvp.exe")
        if pre.is_file():
            info["iverilog_exe"] = str(pre)
        if sim.is_file():
            info["vvp_exe"] = str(sim)
    info["ready"] = bool(info["vpi_path"] and info["iverilog_exe"] and info["vvp_exe"])
    return info


def _installation(path: Path, source: str) -> dict[str, Any]:
    path = path.expanduser().resolve()
    root = path.parent.parent if path.suffix.lower() == ".exe" else path

    def program(name: str, folders: tuple[str, ...]) -> Path | None:
        return next((root / folder / name for folder in folders if (root / folder / name).is_file()), None)

    gui = path if path.name.lower() == "simetrix.exe" else program("SIMetrix.exe", ("bin64", "bin"))
    solver = path if path.name.lower() == "simplis.exe" else program("simplis.exe", ("bin", "bin64"))
    command = program("SxCommand.exe", (gui.parent.name,) if gui else ("bin64", "bin"))
    dll_iface = program("smx_dll_spec_interface.exe", ("bin", "bin64"))
    versions = {name: _file_version(p) for name, p in (("gui", gui), ("solver", solver), ("command", command)) if p}
    confirmed = {normalize_version(v) for v in versions.values() if v}
    match = re.search(r"(?i)(?:simetrix|simplis)[^\d]*(8[.]?40?)", str(root))
    inferred = "8.4" if match else None
    version = normalize_version(versions.get("gui") if gui else versions.get("solver")) if len(confirmed) <= 1 else None
    symbols = root / "support/symbollibs"
    models = root / "support/models"
    bin_dir = solver.parent if solver else (root / "bin")
    verilog = _parse_verilog_cfg(bin_dir / "simplis_verilog.cfg", bin_dir)
    libs_present = {
        key: str(symbols / filename)
        for key, filename in _KEY_840_LIBS.items()
        if (symbols / filename).is_file()
    }
    capabilities = {
        "native_gui": bool(gui and command),
        "standalone_solver": bool(solver),
        "verilog_hdl": verilog["ready"],
        "c_dll_interface": bool(dll_iface),
        "system_designer": "system_designer" in libs_present and "system_designer_probes" in libs_present,
        "discrete_time_filters": "discrete_time_filters" in libs_present,
        "laplace_s_domain": "analog_functions" in libs_present,
        "dvm": "dvm" in libs_present,
    }
    return {
        "install_root": str(root),
        "executable": str(gui) if gui else None,
        "simplis_exe": str(solver) if solver else None,
        "sxcommand_exe": str(command) if command else None,
        "dll_interface_exe": str(dll_iface) if dll_iface else None,
        "symbol_library": str(symbols),
        "models": str(models),
        "docs": str(root / "support/docs"),
        "examples": str(root / "support/examples"),
        "source": source,
        "version": version,
        "inferred_version": inferred,
        "version_status": "confirmed" if version else "conflicting" if len(confirmed) > 1 else "inferred" if inferred else "unknown",
        "version_evidence": versions,
        "version_supported": version == "8.4",
        "symbol_library_count": len(list(symbols.glob("*.sxslb"))) if symbols.is_dir() else 0,
        "resources_match": len(confirmed) <= 1,
        "verilog": verilog,
        "key_libraries": libs_present,
        "capabilities": capabilities,
    }


def resolve_runtime(
    runtime: Mapping[str, Any] | str | Path | None = None,
    *,
    simetrix_exe: str | Path | None = None,
    symbol_library_dir: str | Path | None = None,
    config_path: str | Path | None = None,
    install: str | Path | None = None,
    project_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Discover and validate a SIMetrix/SIMPLIS 8.40 installation statically."""
    project = Path(project_dir or Path.cwd()).resolve()
    project_config = next(
        (parent / name for parent in (project, *project.parents) for name in _PROJECT_FILES if (parent / name).is_file()),
        None,
    )
    config: dict[str, Any] = {}
    sources: list[str | None] = []
    errors: list[dict[str, Any]] = []
    for value in (os.environ.get("SIMPLIS_AUTOMATION_CONFIG"), project_config, config_path, runtime):
        if value is not None:
            loaded, source, diagnostics = _load_runtime_mapping(value)
            config.update(loaded)
            sources.append(source)
            errors.extend(diagnostics)

    explicit_path = (
        simetrix_exe
        or install
        or _first_value(config, _EXECUTABLE_KEYS)
        or config.get("install")
        or config.get("install_root")
        or config.get("simplis_exe")
    )
    symbol_override = symbol_library_dir or _first_value(config, _SYMBOL_LIBRARY_KEYS) or os.environ.get("SIMPLIS_SYMBOL_LIB_DIR")
    pinned = explicit_path or os.environ.get("SIMETRIX_EXE") or os.environ.get("SIMPLIS_INSTALL") or os.environ.get("SIMPLIS_EXE")
    if not pinned and symbol_override:
        configured_symbols = Path(symbol_override).expanduser().resolve()
        if configured_symbols.name.lower() == "symbollibs" and configured_symbols.parent.name.lower() == "support":
            pinned = configured_symbols.parent.parent

    pinned_source = "explicit" if explicit_path or symbol_library_dir or _first_value(config, _SYMBOL_LIBRARY_KEYS) else "environment"
    locations: list[tuple[Path, str]] = [(Path(pinned), pinned_source)] if pinned else []
    locations += [(p, "registry") for p in _registry_locations()]
    locations += [(Path(p), "PATH") for name in ("SIMetrix.exe", "simplis.exe") if (p := shutil.which(name)) and (Path(p).resolve().parent.parent / "support/symbollibs").is_dir()]
    locations += [(p, "common_location") for p in _common_locations()]

    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path, source in locations:
        item = _installation(path, source)
        key = item["install_root"].casefold()
        if key in seen or (not path.exists() and not (pinned and not candidates)):
            continue
        seen.add(key)
        candidates.append(item)

    if pinned and candidates:
        selected = candidates[0]
    else:
        selected = max(
            candidates,
            key=lambda i: (
                i["version_supported"] and i["resources_match"] and bool(i["executable"]) and bool(i["symbol_library_count"]),
                sum(1 for v in i["capabilities"].values() if v),
                bool(i["simplis_exe"]),
            ),
            default=_installation(Path(explicit_path or project / "__unconfigured__"), "unavailable"),
        )

    executable = selected["executable"]
    symbols = Path(selected["symbol_library"])
    if not executable or not Path(executable).is_file():
        errors.append(_issue("missing_executable", "Configure --install, --simetrix-exe, or simplis-runtime.json for SIMetrix/SIMPLIS 8.40"))
    if symbol_override:
        override = Path(symbol_override).expanduser().resolve()
        if override != symbols:
            errors.append(_issue("mixed_installation_resources", "Symbol library must belong to the selected 8.40 installation", configured=str(override), expected=str(symbols)))
    if not symbols.is_dir() or not selected["symbol_library_count"]:
        errors.append(_issue("missing_symbol_library", "Selected installation has no support/symbollibs/*.sxslb", path=str(symbols)))
    if not selected["resources_match"]:
        errors.append(_issue("conflicting_program_versions", "GUI, solver, or SxCommand executable versions differ"))

    warnings: list[dict[str, Any]] = []
    if not selected["version_supported"]:
        warnings.append(_issue("runtime_version_not_840", "v4 targets confirmed SIMetrix/SIMPLIS 8.40 installations", actual=selected["version"]))
    if not selected["sxcommand_exe"]:
        warnings.append(_issue("sxcommand_missing", "SxCommand.exe is unavailable; GUI watchdog is disabled"))
    if not selected["capabilities"]["verilog_hdl"]:
        warnings.append(_issue("verilog_unavailable", "Icarus Verilog / simplis_verilog.vpi not confirmed; L2 RTL co-simulation unavailable"))

    ready = not errors and selected["version_supported"]
    return {
        **selected,
        "ok": not errors,
        "status": "ready" if ready else "invalid" if errors else "unconfirmed",
        "ready": ready,
        "simetrix_exe": executable,
        "symbol_lib_dir": str(symbols),
        "symbol_library_dir": str(symbols),
        "executable_source": selected["source"],
        "config_source": sources or None,
        "sxcommand_exists": bool(selected["sxcommand_exe"]),
        "watchdog_ready": ready and bool(selected["sxcommand_exe"]),
        "candidates": candidates,
        "errors": errors,
        "warnings": warnings,
        "process_launches": 0,
        "target_release": "8.40",
    }


def format_runtime(runtime: Mapping[str, Any]) -> str:
    lines = [f"SIMPLIS v4 Runtime: {runtime['status']} (static 8.40 check; no simulator launched)"]
    for item in runtime.get("candidates", []):
        lines.append(f"  Candidate: {item['version'] or '?'} [{item['version_status']}] {item['install_root']}")
    lines.append(f"Selected: {runtime['version'] or '?'} ({runtime['version_status']}) @ {runtime['install_root']}")
    lines.append("Capabilities: " + ", ".join(f"{k}={'OK' if v else 'NO'}" for k, v in runtime.get("capabilities", {}).items()))
    if runtime.get("verilog", {}).get("ready"):
        lines.append(f"Verilog: {runtime['verilog']['iverilog_exe']} + {runtime['verilog']['vpi_path']}")
    for item in [*runtime.get("errors", []), *runtime.get("warnings", [])]:
        lines.append(f"  [{item['code']}] {item['message']}")
    return "\n".join(lines)
