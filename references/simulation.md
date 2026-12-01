# Simulation, Storage-Safe Sampling, Measurements & Diagnostics (8.40)

## 1. Execution Paths

```powershell
# Multi-group native .sxsch run (e.g. POP + AC in one SIMetrix launch)
simplis native circuit.sxsch --out-dir outputs/run-01 --max-raw-mb 200 \
  --group-vectors simplis_pop1="#VOUT,#IL" \
  --group-vectors simplis_ac1="#FB_DIV,#FB"

# Native run with lossless parameter override (original .sxsch untouched)
simplis native circuit.sxsch --out-dir outputs/run-02 --set L1.VALUE=1.5u --group-vectors simplis_tran1="#VOUT"

# Standalone deck run (stages relative .inc/.lib/.v dependencies inside project-root)
simplis run deck.ckt --out-dir outputs/deck-01 --project-root . --max-raw-mb 150

# Controlled concurrent standalone batch
simplis batch manifest.json --out-dir outputs/batch-01 --workers 2
```

## 2. Source-Level Waveform Size Control (Prevent GB Bloat)

1. **Delayed output window**: use `.TRAN <tstop> <tstart>` so startup transients are not written to `.t2` when only steady-state ripple/metrics matter.
2. **POP-to-TRAN handoff**: converge steady state via `.POP` and seed load/line-step transients instead of running multi-millisecond cold starts.
3. **Selective probing**: `.PRINT` only required nodes; never dump all internal nodes by default.
4. **Dual-resolution passes**: low `PSP_NPT` for multi-millisecond envelopes; 5–10 switching cycles at high `PSP_NPT` for ripple/edge detail.
5. **In-engine scalar extraction**: for sweeps/optimization, pass `scalar_expressions` + `skip_show_export=True` so SIMetrix computes `Mean1`/`RMS1`/`Maxima`/`Minima`/`GainMargin`/`PhaseMargin` directly on binary data without writing huge ASCII files.
6. **Budget guardrail**: set `--max-raw-mb` to fail fast before a misconfigured deck fills the disk.

## 3. Streaming Power Electronics Measurements (O(1) Memory, Transparent `.gz`)

SIMPLIS inserts event points and repeats timestamps at transitions. **Never average raw rows.**

```powershell
# Multi-column single-pass transient metrics (mean, rms, ripple_pp, fsw, duty, step, efficiency)
simplis measure outputs/run-01/input.ckt.t2.gz --start 80u --end 100u --col "V(#VOUT)" --switch-col "V(#SW)" --switch-th 6.0

# Bode loop gain / Zout / Gvg (checks ALL -180 deg crossings -> global minimum GM)
simplis bode outputs/run-01/input.ckt.f2 --num "V(FB_DIV)" --den "V(FB)" --negate

# Time-domain Lock-In FRA demodulation (for RTL Verilog / nonlinear digital loops)
simplis fra outputs/fra-01/input.ckt.t2 --input-col "V(#INJ)" --output-col "V(#OUT)" --freqs 1k,3k,10k,30k,100k
```

## 4. Automatic Structured Error Diagnosis

Every managed run automatically invokes `simplis_v4.diagnostics.diagnose_run` on
errors/warnings (or run manually via `simplis diagnose <run-dir>`). It parses
`.err`, `.dbg`, `.warn`, `solver.log`, `native.log`, and `iverilog` logs to map
Error Message IDs (`5020`, `1021`, `1075`, `1077/1128`, missing `PSP_NPT`,
`.NODE_MAP` `#` syntax, singular topology, Verilog compile/VPI errors) directly
to root causes and targeted fixes. Never blindly retry an unchanged failure.
