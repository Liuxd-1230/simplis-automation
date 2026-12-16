---
name: simplis-automation
description: Power electronics architect, native SIMetrix/SIMPLIS 8.40 EDA editor, L2 digital/Verilog co-simulation & Z/S/FRA stability analyzer.
metadata:
  version: "4.0.0"
---

# SIMPLIS Automation v4 (SIMetrix/SIMPLIS 8.40)

Use the smallest useful path for the requested result. Design derivation, device
lookup, schematic drawing/patching, simulation, and stability verification are
independent capabilities — invoke only what the user's question requires.

## Read only the relevant reference

| Task | Reference |
|---|---|
| First-principles topology sizing, compensator design & verification matrix | [Power design](references/power-design.md) |
| L2 digital control (DTF, SystemDesigner, Verilog-HDL) & Z/S/FRA stability | [Digital & stability](references/digital-stability.md) |
| POP→TRAN handoff, $T/Z_{out}/G_{vg}/Z_{in}$, Multi-Step, L0–L3 fidelity ladder | [SIMPLIS capabilities](references/simplis-capabilities.md) |
| Aesthetic motif drawing, layout lint & lossless `.sxsch`/`.sxcmp` patching | [Schematic aesthetics](references/schematic-aesthetics.md) |
| Bilingual device lookup & installed `.lb` model interface inspection | [Devices](references/devices.md) |
| Running decks/schematics, storage-safe sampling, streaming metrics & diagnosis | [Simulation](references/simulation.md) |
| Run storage budgets, evidence retention & lossless `.gz` waveform archival | [Run storage](references/run-storage.md) |
| Static 8.40 discovery (GUI, solver, Verilog, SystemDesigner, DTF, Laplace) | [Runtime](references/runtime.md) |
| 8.40 manual citations & verified solver/GUI observations | [Evidence](references/evidence.md) |

All core capabilities are pure Python 3.10+ stdlib via `simplis` (or zero-install
`python scripts/simplis_tools.py --help`).

For first-use verification see [the ACOT example](examples/native/acot_buck/README.md).
`acot --offline` replays old data only. Obtain permission before `acot --live`,
native preview, or compilation. Keep source files intact; stage edits and compare
connectivity. [Review a probe insertion](references/native-schematics.md).
Do not claim automatic deletion/reconnection support.

## Core v4 workflows

- **Design-first before simulation**: For new converter or compensator designs,
  run `design` (`simplis_v4.design_calc`) to establish the Spec Sheet, physical
  constraints (N-phase $K_c$, Boost/Flyback RHPZ $f_c \le f_{RHPZ}/4$, PCM slope
  $S_e \ge 0.5 S_f$, digital delay phase lag, binding $C_{out}$ energy bound),
  and analytical starting values before drawing or running SIMPLIS.
- **Native authoritative sources**: `.sxsch`, `.sxcmp`, `.ckt`, and `.v` are the
  sole authoritative sources. Never rewrite a human-drawn schematic from scratch
  to change a parameter or insert a probe — use `schem patch-params`,
  `insert-series`, `insert-shunt`, `attach-module`, and `diff-net` to preserve
  untouched layout and `.sxcmp` external `.Symbol` blocks byte-for-byte.
- **Aesthetic schematic synthesis**: Assemble new schematics from composable
  Motifs (`assets/motifs/`) following the three-band Grid Grammar (left-to-right
  power spine, local `gnd` baseline, aligned named `term` labels for long
  feedback) and run `schem lint` before opening SIMetrix.
- **Three-track digital stability**: Pure RTL Verilog / ideal staircase
  quantizers cannot be directly linearized by standard SIMPLIS `.AC`. Use one
  `DigitalControllerSpec` to align: (1) native 8.40 POP+AC via DTF or
  SystemDesigner (`SIMPLIS_SD_Bode_Probe_*`), (2) bit-accurate RTL Verilog
  transient + LCO + Lock-In FRA sweep (`fra`), and (3) analytical Python
  S/Z-plane poles (`|z| < 1`).
- **Storage-safe simulation & streaming metrics**: Prevent GB waveform bloat at
  the source with `.TRAN <tstop> <tstart>`, selective probes, POP-to-TRAN
  handoff, `--max-raw-mb` budgets, optional in-engine SIMetrix scalar extraction,
  and lossless `storage compress --apply` (`.gz` with dual SHA-256). Always use
  streaming time-weighted integration (`measure`) — never average raw rows — and
  check feedback sign, report signed local PM and **minimum GM** across all
  negative-axis contacts (`bode --summary`). Check warnings and any truncated
  lists before concluding. Positive PM alone does not establish stability.

## Evidence, fidelity & stopping rules

- **State active fidelity tier (L0–L3)**: Never present L0 ideal-switch
  efficiency as L1/hardware efficiency, or a precharged POP run as cold-start
  validation.
- **Diagnose before retrying**: On any solver/GUI/Verilog failure, run
  `diagnose` (`.err`/`.dbg`/logs) to surface Error Message IDs (`5020`, `1021`,
  `1075`, `1077/1128`, missing `PSP_NPT`, `.NODE_MAP` `#` syntax) and fix the
  root cause instead of repeating an unchanged run.
- **Evidence boundaries**: Do not label a paper equation/table replay as a
  waveform reproduction without the matching model and deck. A recipe or
  generated RTL does not prove that all three digital tracks ran. For Skill
  comparisons hold model, CLI, inputs and permissions fixed; report observed
  tokens and success separately, never infer savings from shorter output.
- **Actual-task evidence**: Check only what supports the requested claim — pins
  and `.lb` interfaces for lookup; `layout_lint` and NetGraph connectivity for
  drawing/patching; fresh finite vectors and electrical metrics for simulation.
