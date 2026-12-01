# SIMPLIS Automation v4 — Domain Glossary & Context

v4 is a pure SIMetrix/SIMPLIS 8.40 Power Electronics Architect and Native EDA
platform with a compact reference-led skill router (`SKILL.md`), a pure-stdlib
core package (`simplis_v4`), a primary CLI (`simplis` / `simplis_tools.py`),
and an optional thin MCP wrapper.

Historical v1 and v2 YAML/catalog contracts are archived under git tag `v3.1.0`.

## Domain Vocabulary

**Native Authoritative Source**:
`.sxsch`, `.sxcmp`, `.ckt`, and `.v` (Verilog-HDL) files maintained directly via
span-preserving DOM/Patch operations rather than a shadow YAML representation.

**Model Fidelity Ladder (L0–L3)**:
Explicitly scoped simulation fidelity tiers: L0 ideal/behavioral PWL, L1 lossy
PWL power devices, L2 digital control (DTF / SystemDesigner / Verilog-HDL /
C-DLL), and L3 dual-mode SIMetrix SPICE transistor-level verification.

**Three-Track Digital Stability Loop**:
Cross-checking digital controller stability across Track 1 (SIMPLIS native
POP+AC via DTF or SystemDesigner `SIMPLIS_SD_Bode_Probe_*`), Track 2 (true RTL
Verilog time-domain Lock-In FRA + LCO transient checks), and Track 3 (analytical
Python S/Z-domain poles and Bode).

**Single-Source Digital Spec**:
One JSON specification (`DigitalControllerSpec`) that generates aligned
DTF/SystemDesigner models, fixed-point RTL Verilog-HDL, and Python Z-domain
transfer functions.

**Storage Guard**:
Source-level sampling control (`.TRAN tstop tstart`, selective probes, optional
in-engine SIMetrix scalar extraction), pre-run size budgets (`--max-raw-mb`),
and lossless `.gz` archival with dual SHA-256 provenance.

**Actual-Task Evidence**:
Completion and electrical claims backed by the user's actual circuit outputs:
ordered stage tokens, zero errors, fresh finite vectors, and task-relevant
electrical metrics (never a blank screenshot, exit code alone, or unrelated
calibration fixture).
