# Runtime Discovery & 8.40 Capability Verification

SIMPLIS Automation v4 targets **SIMetrix/SIMPLIS 8.40**. Static discovery never
launches a simulator or checks out a license.

```powershell
simplis doctor --format text
simplis doctor
```

## Discovery Priority

1. Explicit flags (`--install`, `--simetrix-exe`, `--runtime-config`)
2. Project config (`simplis-runtime.json` or `.simplis-runtime.json` in task directory or ancestors)
3. Environment (`SIMETRIX_EXE`, `SIMPLIS_INSTALL`, `SIMPLIS_EXE`, `SIMPLIS_AUTOMATION_CONFIG`)
4. Windows registry (`Uninstall` / `App Paths`), `PATH`, and bounded fixed-drive common paths (`SIMetrix840`, `Simplis8.4`)

Example `simplis-runtime.json`:

```json
{"install": "D:/SIMetrix840"}
```

## Verified 8.40 Capabilities Reported by `doctor`

- `native_gui`: `SIMetrix.exe` + `SxCommand.exe` confirmed version `8.4` via Windows PE version resources.
- `standalone_solver`: `bin/simplis.exe`.
- `verilog_hdl`: `bin/simplis_verilog.cfg`, `bin/simplis_verilog.vpi`, `iverilog.exe`, and `vvp.exe`.
- `c_dll_interface`: `bin/smx_dll_spec_interface.exe`.
- `system_designer`: `SIMPLIS_SYSTEMDESIGNER.sxslb` + `SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb` (`SIMPLIS_SD_Bode_Probe_*`).
- `discrete_time_filters`: `simplis_discrete_time_filters.sxslb`.
- `laplace_s_domain`: `simplis_analog_functions.sxslb`.
- `dvm`: `SIMPLIS_DVM_ADVANCED.sxslb`.

## Startup Script Paths with Spaces

All managed SIMetrix launches use `startup_command()`: if the `.sxscr` path
contains spaces, `/s` invokes `Let sa_startup_result = Execute('<posix-path>')`
so paths are never truncated.
