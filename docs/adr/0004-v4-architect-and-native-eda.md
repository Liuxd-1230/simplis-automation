# ADR-0004: SIMPLIS Automation v4 — Power Electronics Architect & Native 8.40 EDA

## Context

v3.1 proved the value of a reference-led skill over a single rigid YAML pipeline,
but real power electronics workflows exposed six systemic bottlenecks:

1. Waveform disk bloat from full-duration, full-node ASCII `.t2` outputs.
2. Under-utilization of SIMPLIS 8.40 native capabilities (multi-group export,
   POP-to-TRAN handoff, $Z_{out}/G_{vg}/Z_{in}$, `.STEP`/Monte Carlo, L0–L3
   fidelity ladder including Verilog-HDL and SystemDesigner).
3. Digital controller frequency-domain stability analysis gaps (Z-domain,
   S-domain, and RTL Verilog FRA).
4. Manual coordinate-heavy schematic drawing without power-electronics layout
   grammar or static aesthetic checks.
5. Rigid modification of existing human-drawn `.sxsch`/`.sxcmp` files.
6. Absence of a top-down analytical power-electronics design layer before
   entering simulation.

Meanwhile, maintaining `legacy/v1/`, the v2 YAML compiler, catalog approval
locks, and 8.30 compatibility branches doubled maintenance overhead while
conflicting with the native `.sxsch`/`.sxcmp` authoritative-source workflow.

## Decision

1. **Archive v3.1.0 and shed pre-v3 baggage**: Tag `v3.1.0` preserves all v1/v2
   contracts. Branch `v4` consolidates all reusable infrastructure (`runtime`,
   `watchdog`, `execution`, `vectors`, `run_storage`) into a single pure-8.40
   package `simplis_v4` with zero required third-party dependencies for core
   tooling.
2. **Core API + CLI + Skill as primary interface; optional Thin MCP**: All
   functionality lives in `simplis_v4` and is exposed through the `simplis` CLI
   and zero-dependency `scripts/simplis_tools.py`. An optional thin MCP wrapper
   can call the exact same Core API when live session reuse or interactive UI
   panels are desired.
3. **Native files as sole authoritative sources**: `.sxsch`, `.sxcmp`, `.ckt`,
   and `.v` (Verilog-HDL) are first-class authoritative sources edited via a
   span-preserving DOM/Patch engine with NetGraph connectivity verification.
4. **Three-track digital frequency-domain stability loop**:
   - Track 1: Native SIMPLIS 8.40 POP + AC via `simplis_discrete_time_filters`
     and `SIMPLIS_SYSTEMDESIGNER` (`SIMPLIS_SD_Bode_Probe_*`).
   - Track 2: Time-domain FRA (single/multi-sine injection + Lock-In DFT) for
     true RTL Verilog-HDL / quantized / nonlinear digital controllers.
   - Track 3: Analytical Python S/Z-domain transfer functions and unit-circle
     pole verification, generated from a single Digital Control Spec.
5. **General first-principles design & composable motifs**: Support arbitrary
   topologies and control laws via orthogonal power/sensing/control motifs and
   analytical sizing before simulation.
6. **Storage-safe execution**: Combine source-level output windowing, optional
   in-engine scalar extraction, pre-run size budgeting, and lossless `.gz`
   waveform archiving with dual SHA-256 provenance.

## Consequences

- Breaking change relative to v2 YAML / catalog CLI commands (archived under
  git tag `v3.1.0`).
- Dramatically simpler, faster, 8.40-native codebase with full support for
  digital power electronics stability analysis and non-destructive schematic
  editing.
