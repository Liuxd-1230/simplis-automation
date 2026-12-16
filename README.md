# SIMPLIS Automation v4

A **Power Electronics Architect & Native SIMetrix/SIMPLIS 8.40 EDA Automation Platform**.  
Start with [SKILL.md](SKILL.md); read task-specific references on demand. Pure Python 3.10+ stdlib core. [中文说明](README.zh-CN.md).

## First run: choose one

From this checkout, use Python 3.10+ and a new output directory each time. No package installation is required.

**Without a simulator:** replay the archived 186-point Buck `.f2`. Expect about 179.83 kHz, 87.61°, 18.64 dB. `native_accepted=false` is intentional.

```powershell
python scripts/simplis_tools.py acot --offline --out-dir outputs/replay
```

**With licensed SIMetrix/SIMPLIS 8.40 on Windows:** save and close existing SIMetrix sessions first. This runs precharged POP+AC on a staged copy of the current ACOT example.

```powershell
python scripts/simplis_tools.py acot --live --out-dir outputs/first
```

Read `outputs/first/acceptance.json`. `native_accepted=true` means this example passed its regression (about 172.66 kHz, 81.11°, 18.86 dB), not cold-start, digital Buck or hardware sign-off. Missing runtime? Run `python scripts/simplis_tools.py doctor --format text`, then pass `--install "installation root"` and a fresh output directory. See [artifacts and negative control](examples/native/acot_buck/README.md) and [Bode and MCP contracts](references/simulation.md).

## Highlights

- **Design-First Power Electronics Sizing (`design_calc`)**: First-principles analytical sizing for Buck, N-phase interleaved Buck (exact $K_c(D,N)$), Boost (with RHPZ guardrail), Buck-Boost, Flyback, and LLC, plus Type-II/III, OTA, PCM slope, ACOT, and Digital PID synthesis.
- **L2 Digital Control & Three-Track Stability (`verilog_bridge`, `stability`)**: Unified single-source `DigitalControllerSpec` aligning (1) native 8.40 POP+AC via `simplis_discrete_time_filters` & `SIMPLIS_SYSTEMDESIGNER` (`SIMPLIS_SD_Bode_Probe_*`), (2) bit-accurate RTL Verilog-HDL (`iverilog 10.1.1 + simplis_verilog.vpi`) transient / LCO / Lock-In FRA Bode extraction, and (3) analytical Python S/Z-plane poles (`|z| < 1`).
- **Lossless Native Schematic Patching (`schematic_dom`)**: Span-preserving revision-8 `.sxsch`/`.sxcmp` DOM with `inspect`, `patch-params`, `insert-series`, `insert-shunt`, `attach-module`, `.sxcmp` external `.Symbol` preservation, and `diff-net` connectivity invariants.
- **Aesthetic Schematic Synthesis (`layout_engine`, `assets/motifs/`)**: Composable golden-ratio power-electronics motifs following three-band Grid Grammar, local ground baselines, and static `layout_lint` geometric checks.
- **Storage-Safe Execution, Streaming PE Metrics & Diagnostics**: Delayed output windows, optional in-engine SIMetrix scalar extraction, pre-run `--max-raw-mb` budgets, lossless `.gz` archival with dual SHA-256 provenance, streaming `measure`, sampled `bode` and multi-tone `fra`, and structured Error ID diagnosis.
- **Clean 8.40 Architecture**: Legacy v1 and v2 YAML/catalog contracts are archived under git tag `v3.1.0`. Core Library + CLI is the primary interface, with an optional thin MCP server wrapper.

Optional editable install for `simplis`. Keep pip build isolation enabled so it can provision setuptools from `pyproject.toml`:

```powershell
python -m pip install --no-deps -e .
simplis --help
```

## Tests

```powershell
$env:PYTHONPATH="src"
python -m unittest discover -s tests -p "test_*.py"
```

Unit tests never launch SIMetrix or SIMPLIS. See [docs/v4-design-spec.md](docs/v4-design-spec.md) and [docs/adr/0004-v4-architect-and-native-eda.md](docs/adr/0004-v4-architect-and-native-eda.md).
