# Sources, 8.40 Observations & Evidence Boundaries

All v4 guidance is grounded in **SIMetrix/SIMPLIS 8.40** (`Rel-20.40.0`)
installed manuals, libraries, and real-simulator validation runs. No vendor
manuals or `.sxslb`/`.lb` libraries are redistributed in this repository.

## Documented 8.40 Sources (Installation-Relative)

| ID | Source | Relevant Topics |
|---|---|---|
| D1 | `support/docs/UsersManual.pdf` | Hierarchical `.sxcmp` (`MODEL=X`, `modport`), probes, `/s` startup scripts |
| D2 | `support/docs/ScriptReference.pdf` | `Inst`, `Wire`, `Prop`, `SaveAs`, `Netlist`, `PreProcessNetlist`, `simplis_run`, `Show`, `Mean1`/`RMS1`/`GainMargin`/`PhaseMargin`, `CloseSheet /force` |
| D3 | `support/docs/SIMPLIS_Reference.pdf` | Device types, PWL models, `.POP`, `.AC`, `.OPTIONS PSP_NPT`, `.TRAN tstop tstart`, `.STEP`, `.PRINT` |
| D4 | `support/symbollibs/*.sxslb` & `support/models/*.lb` | Exact pin orders/coordinates, `SIMPLIS_TEMPLATE`, `SIMPLIS_SYSTEMDESIGNER*`, `simplis_discrete_time_filters`, `simplis_analog_functions` |
| D5 | `bin/simplis_verilog.cfg`, `bin/simplis_verilog.vpi`, `iverilog/10.1.1/bin/` | Built-in Icarus Verilog 10.1.1 co-simulation and VPI interface |
| D6 | `bin/simplis.exe -help` | Standalone solver CLI `simplis ifile [-f]` |

## Verified 8.40 Observations

| ID | Observed Behavior on 8.40 | v4 Handling |
|---|---|---|
| O1 | Raw `.subckt` did not resolve top-level `.MODEL` definitions. | Scope `.MODEL` locally inside authored `.subckt` blocks. |
| O2 | Standalone `.TRAN` without `PSP_NPT` exited 0 with no `.t2`. | Validate non-empty waveforms; diagnose missing `PSP_NPT` explicitly. |
| O3 | Exported numeric netlists with `.NODE_MAP VOUT 4` require `.PRINT V(#VOUT)` or `V(4)`. | `diagnostics.py` flags bare `V(VOUT)` print mismatches. |
| O4 | 8.40 `simplis_health_report` can stall `simplis_run` postprocessing after POP/AC finishes. | Managed scripts set `Set /temp SimplisSimulationHealthReportGlobalEnable=FALSE`. |
| O5 | Event-driven `.t2` repeats timestamps at discontinuities. | All streaming metrics use Kahan-compensated trapezoidal integration preserving left/right limits. |
| O6 | Revision-8 bare `Wire x1=...` lines are ignored without paired `.Wire/Attributes/.EndWire`. | `schematic_dom` and `layout_engine` always emit paired wire objects. |
| O7 | Opening a `.sxcmp` directly via `OpenSchem` + `SaveAs` drops its external `.Symbol`. | `schematic_dom` preserves `.Symbol` byte-for-byte; validate hierarchy via parent sheet. |
| O8 | `CloseSchem /force` stalled batch runs; `CloseSheet /force` completed cleanly. | Use `CloseSheet /force` in managed scripts. |
| O9 | Multiple $-180^\circ$ crossings occur at MHz switching frequencies in Buck AC sweeps. | `analyze_bode` reports ALL crossings and selects the global minimum GM. |
| O10 | Solver state files `.t0`/`.tc` can be marked read-only on Windows. | `run_storage.cleanup` clears read-only attribute only for eligible unchanged registered files. |
| O11 | `RedirectMessages` locks the message log exclusively during a GUI run; `RedirectMessages flush` flushes without releasing lock. | Watchdog flushes on probes and re-reads full log after process exit. |
| O12 | Pure RTL Verilog / ideal staircase quantizers do not linearize cleanly under standard `.AC`. | Use Three-Track Digital Stability Loop: DTF/SystemDesigner POP+AC + Verilog Lock-In FRA + Python Z-plane poles. |
| O13 | Standalone `simplis.exe` requires unsigned integer node numbers (Error 1032), terminating `.END` (Error 1014), and PWL `NSEG < 254` (Error 1050). | `verilog_bridge.build_fra_excitation` emits stacked native `SIN` cards (`VOFFSET/APEAK/FREQ/TDELAY`) with zero segment cap and caps PWL at `NSEG <= 253`; `diagnostics.py` diagnoses 1014/1032/1050 automatically. |
