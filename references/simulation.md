# Simulation, Storage-Safe Sampling, Measurements & Diagnostics (8.40)

## 1. Execution Paths

```powershell
# Live only, with permission, on a licensed Windows 8.40 machine.
simplis acot --live --out-dir outputs/first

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

## 3. Measurements (transparent `.gz`)

SIMPLIS inserts event points and repeats timestamps at transitions. **Never average raw rows.**

```powershell
# Multi-column single-pass transient metrics (mean, rms, ripple_pp, fsw, duty, step, efficiency)
simplis measure outputs/run-01/input.ckt.t2.gz --start 80u --end 100u --col "V(#VOUT)" --switch-col "V(#SW)" --switch-th 6.0

# Archived parser fixture, NOT the ACOT run above. For native Show files see the example.
simplis bode tests/fixtures/pop_ac/native_buck.f2 --num "V(XBUCK.XSENSE.#FB_DIV)" --den "V(XBUCK.XSENSE.#FB)" --negate --summary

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

5020 indicates a missing trigger; check wiring, threshold and edge before changing
MAX_PERIOD. 5039 indicates AC was skipped after POP failed, not an independent
root cause. See [the staged failure control](../examples/native/acot_buck/README.md).

## 5. Bode output contract

- Check injection and sign first. Here `T = -V(FB_DIV)/V(FB)`, assuming a `1+T`
  characteristic. CLI defaults to no negation; Core/MCP historically default to
  negation. Set `--negate` / `--no-negate` or `negate` explicitly. Do not interpret
  an arbitrary impedance or closed-loop transfer as loop gain.
- Keep continuous phase for log-frequency interpolation and all negative-axis
  contacts. `pm_deg` is the signed principal angle of `phase+180°`, not the
  unwrapped sum: +249.78° gives +69.78°, and −200° gives −20°. Highest falling
  unity crossing is primary (last rising if none falling); see `worst_falling_pm_deg`
  too. Touch, plateau or unbracketed edge alone does not establish crossover.
  `gm_db` is the minimum across resolved negative-axis contacts, including
  nonpositive values. Absent crossings are not infinite margins.
- A local +69.78° PM can coexist with −37.67 dB GM. `stability_assessed=false`:
  check sampling, scan limits, injection convention and closed-loop poles/Nyquist
  before a stability claim. `large_phase_step` flags steps ≥120° for refinement;
  exactly 180° is ambiguous and rejected. A finite scan cannot exclude hidden turns.
- CLI `--summary` omits points and caps each contact list at 8; full results retain
  O(N) samples. Use full data for `stability compare`. Recompute legacy tracks:
  ΔPM is omitted for incompatible `pm_convention`. Transient metrics use O(1)
  memory for fixed columns, FRA O(K) for K tones.

## 6. Optional local MCP (stdio)

```powershell
python -m pip install -e ".[mcp]"
python tests/validate_mcp_stdio.py
$env:SIMPLIS_MCP_WORKSPACE = (Get-Location).Path
python -m simplis_v4.mcp_server
```

The wrapper uses FastMCP 1.x. Set the server workspace to a trusted project
(default: launch directory); client paths cannot select another installation.
Set `SIMPLIS_INSTALL` server-side if needed. External Verilog compilation is off
unless both it and `SIMPLIS_MCP_ALLOW_COMPILER=1` are set. This is not an OS
sandbox: use trusted projects only, including their includes and runtime config.

MCP replies are intentionally smaller than CLI results: `analyze_bode` defaults
to a summary; `point_offset` and `point_limit` request up to 32 points. Use
`den_file` for a Show pair. `inspect_schematic` lists up to 50 instances; pass
`ref` for one instance and its nets. Successful JSON payloads above 24 KiB are
refused, not silently treated as complete. Use the CLI for full local data.
