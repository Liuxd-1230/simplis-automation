# SIMPLIS Automation v4

For power and analog IC designers who use SIMetrix/SIMPLIS: size converters from first principles, synthesize compensation, patch native schematics losslessly, and check stability — from the command line or through an AI agent, with zero third-party dependencies.

[![Tests](https://github.com/Liuxd-1230/simplis-automation/actions/workflows/tests.yml/badge.svg)](https://github.com/Liuxd-1230/simplis-automation/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](pyproject.toml)

A **Power Electronics Architect & Native SIMetrix/SIMPLIS 8.40 EDA Automation Platform**.  
Start with [SKILL.md](SKILL.md); read task-specific references on demand. Pure Python 3.10+ stdlib core. [中文说明](README.zh-CN.md).

Example — analytical Buck sizing (real output, trimmed):

```bash
$ python scripts/simplis_tools.py design buck --vin 12 --vout 1.2 --iout 10 --fsw 500k --di-step 5 --dv-step 30m
{
  "topology": "buck",
  "duty": 0.1,
  "inductor": { "l_phase_h": 7.2e-07, "i_pk_phase_a": 11.5, "ccm": true },
  "capacitor": { "c_out_f": 0.00025, "binding_constraint": "load_step_energy" },
  "dynamics": { "f_lc_hz": 11862.7, "q_lc": 1.75 }
}
```

## Highlights

- **Design-First Power Electronics Sizing (`design_calc`)**: First-principles analytical sizing for Buck, N-phase interleaved Buck (exact $K_c(D,N)$), Boost (with RHPZ guardrail), Buck-Boost, Flyback, and LLC, plus Type-II/III, OTA, PCM slope, ACOT, and Digital PID synthesis.
- **L2 Digital Control & Three-Track Stability (`verilog_bridge`, `stability`)**: Unified single-source `DigitalControllerSpec` aligning (1) native 8.40 POP+AC via `simplis_discrete_time_filters` & `SIMPLIS_SYSTEMDESIGNER` (`SIMPLIS_SD_Bode_Probe_*`), (2) bit-accurate RTL Verilog-HDL (`iverilog 10.1.1 + simplis_verilog.vpi`) transient / LCO / Lock-In FRA Bode extraction, and (3) analytical Python S/Z-plane poles (`|z| < 1`).
- **Lossless Native Schematic Patching (`schematic_dom`)**: Span-preserving revision-8 `.sxsch`/`.sxcmp` DOM with `inspect`, `patch-params`, `insert-series`, `insert-shunt`, `attach-module`, `.sxcmp` external `.Symbol` preservation, and `diff-net` connectivity invariants.
- **Aesthetic Schematic Synthesis (`layout_engine`, `assets/motifs/`)**: Composable golden-ratio power-electronics motifs following three-band Grid Grammar, local ground baselines, and static `layout_lint` geometric checks.
- **Storage-Safe Execution, Streaming PE Metrics & Diagnostics**: Delayed output windows, optional in-engine SIMetrix scalar extraction, pre-run `--max-raw-mb` budgets, lossless `.gz` archival with dual SHA-256 provenance, O(1) streaming `measure`/`bode`/`fra` (global minimum GM), and structured Error ID diagnosis.
- **Clean 8.40 Architecture**: Legacy v1 and v2 YAML/catalog contracts are archived under git tag `v3.1.0`. Core Library + CLI is the primary interface, with an optional thin MCP server wrapper.

## Quick Start (Zero Required Dependencies)

PowerShell (Windows):

```powershell
python scripts/simplis_tools.py doctor --format text
python scripts/simplis_tools.py design buck --vin 12 --vout 1.2 --iout 10 --fsw 500k --di-step 5 --dv-step 30m
python scripts/simplis_tools.py find "数字PID" --official
python scripts/simplis_tools.py schem inspect examples/native/acot_buck/buck_pop_ac.sxsch
```

bash (Linux / macOS):

```bash
python3 scripts/simplis_tools.py doctor --format text
python3 scripts/simplis_tools.py design buck --vin 12 --vout 1.2 --iout 10 --fsw 500k --di-step 5 --dv-step 30m
python3 scripts/simplis_tools.py find "数字PID" --official
python3 scripts/simplis_tools.py schem inspect examples/native/acot_buck/buck_pop_ac.sxsch
```

Optional editable install for the `simplis` entrypoint:

```powershell
python -m pip install -e . --no-build-isolation
simplis --help
```

```bash
python3 -m pip install -e . --no-build-isolation
simplis --help
```

## Tests

```powershell
$env:PYTHONPATH="src"
python -m unittest discover -s tests -p "test_*.py"
```

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"
```

Unit tests never launch SIMetrix or SIMPLIS. See [docs/v4-design-spec.md](docs/v4-design-spec.md) and [docs/adr/0004-v4-architect-and-native-eda.md](docs/adr/0004-v4-architect-and-native-eda.md).
