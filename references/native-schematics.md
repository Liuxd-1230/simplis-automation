# Editable native schematics and modules

Use the existing file or derive the topology from the user's specification. A
native sketch may contain declared functional blocks; a runnable model needs actual
device definitions behind those blocks. Keep those claims separate.

## Build and connect

Choose the source file first. Native workflows keep `.sxsch` authoritative;
netlists and previews are generated outputs. For a simulation-only deck, disclose
that no editable native source exists. If editing is later requested, reconstruct
the required topology, then compare its native export with the intended circuit.

Arrange the signal path before placing devices: source/power stage, sensing,
compensation, comparator/latch, driver. Put forward flow left to right and the
feedback return along an outside edge. Use hierarchy for independently editable
functions; use net labels for long shared nets and module ports at hierarchy
boundaries. Space blocks for their port names and parameter text, then route on the
actual symbol grid. Prefer short orthogonal segments; split wires at intended taps.
Keep crossings away from pins and wire endpoints unless a junction is intended.

Use v4 symbol pin transforms and lint the actual sheet. The [native examples](../examples/native/README.md) use explicit layout, not a general autorouter.

Automatic rows should advance by the previous object's full annotation footprint
and clearance. Multiplying the current object's height by its list index can make
mixed-size rows overlap, leaving the collision resolver to shift them sideways.
The control validation uses the same footprint pack and pin transforms for a
comparator/latch/driver block, with native modules and a crossing-wire variant.
See [control and storage checks](../docs/control-storage-validation.md).

Use installed symbols and a task-specific layout. Native `Inst /loc`, `Wire /loc`,
`Prop`, `SaveAs /force` and `Netlist /simplis` are documented in the local
`ScriptReference.pdf`; syntax and references are indexed in [evidence](evidence.md).
Inspect a matching-version file when directly writing the format. Native APIs can
be more reliable than guessing serialization or orientation codes.

Observed 8.4 pitfalls:

- Use compatible grid coordinates for both instance pins and wire endpoints.
  Native placement can snap coordinates. Split wires at intended terminal/tap
  points and inspect the resulting netlist; a visible crossing is not proof of a net.
- Include needed instance properties, not only library defaults. Missing `VALUE`,
  `netname` or templates can silently change connectivity or device emission.
- Keep display abbreviations separate from the actual `SIMPLIS_TEMPLATE` and model
  value; shortening a waveform label must not shorten the executed waveform.
- `SaveAs /force` avoids an overwrite prompt for task-owned generated files.
  Reopening an already-open file edited on disk can produce reload/exit dialogs.
  Reuse the active document deliberately or use a fresh task-owned session.
- A bare serialized `Wire x1=...` line did not create native wire objects in the
  tested revision-8 files. Preserve the accompanying `.Wire`/`Attributes`/`.EndWire`
  object, or use native `Wire /loc` commands. Inspect native export afterwards.
- Use documented `CloseSheet /force` to close a task sheet unconditionally.
  `CloseSchem /force` stalled the tested batch. Do not close unrelated user tabs.

## Hierarchy

A native `.sxcmp` contains the external `.Symbol` and underlying `.Schematic`.
Its symbol uses `MODEL=X`; its pins must match underlying **module ports**.
In the tested library, `modport` instances use `scterm=1` plus the port's `VALUE`.
Ordinary `term` net labels alone did not cause the netlister to emit the child
subcircuit. A parent component refers to the `.sxcmp` path.

Keep both the external interface and child schematic. In the tested 8.40 workflow,
opening a `.sxcmp` with `OpenSchem` and saving it directly with `SaveAs` dropped the
external `.Symbol`. Edit through the parent hierarchy workflow or deliberately
preserve/rebuild the interface, then verify parent pin order and native subcircuits.
The integration example previews child sheets without overwriting their container.

For runnable hierarchy, inspect `Netlist /simplis` output for the expected
`.subckt` definitions, port mappings and actual R/C/source/gate parameters. For a
new generation path, a small run of the exported netlist is useful confirmation.
Don't redraw or re-run unrelated validated modules just to satisfy a global ritual.

## Drawing completion

View the result at readable scale and check the relevant connections. A native
preview or export is sufficient for ordinary layout review; check it is not blank.
`OpenPDFPrinter`, `PrintSchematic`, `ClosePrinter` are available in the tested 8.4
runtime, but a returned file alone did not reliably establish a rendered page.
A PNG/SVG drawn independently may illustrate the design but is not evidence that
SIMetrix opened the native file.

### Review an isolated series edit (PowerShell, repository root)

Use new directories, with referenced children beside each parent. This example
adds an editable **InlineCurrentProbe** without redrawing the parent.

```powershell
$base = "examples/native/acot_buck"
New-Item -ItemType Directory outputs/probe -ErrorAction Stop
Copy-Item "$base/*.sxcmp" outputs/probe/
python scripts/simplis_tools.py schem insert-series "$base/buck_pop_ac.sxsch" --ref VIN1 --pin P --device InlineCurrentProbe --new-ref IPRB_VIN --out outputs/probe/buck-probe.sxsch
python scripts/simplis_tools.py schem preview "$base/buck_pop_ac.sxsch" --after outputs/probe/buck-probe.sxsch --out-dir outputs/views --live
```

Omit `--live` to stage a script only. With permission, the live path uses a
separate 8.40 session on copies, never SaveAs. Save and close other sessions
first and do not open another during the job. `preview.json` records native
`before.png` / `after.png` dimensions and hashes. Inspect readability yourself;
a valid PNG container proves neither non-blank content nor connectivity.

Check `netgraph_diff.intact` and verify VIN1.P → IPRB_VIN.P and
IPRB_VIN.N → XBUCK.SUPPLY on two distinct nets. For native evidence inspect
the matching exported netlist for a zero-volt `V$IPRB_VIN` branch; node numbers
are generated, not a contract. v4 offers no general component-delete or
automatic reconnection command. Restore the untouched copy to undo the edit.
