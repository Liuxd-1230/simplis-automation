# Native Schematic Aesthetics, Motifs & Lossless Patching (v4)

Native `.sxsch` and `.sxcmp` files are the **sole authoritative schematic sources**
in v4. Follow these rules both when generating new schematics and when modifying
human-drawn schematics.

## 1. Schematic Grid Grammar (Publication-Grade Readability)

1. **Three Horizontal Functional Bands**:
   - **Top Band — Power Spine (Left → Right)**: input source → input filter → switching bridge → magnetic element → output filter → load. Keep the main power path straight and horizontal.
   - **Middle Band — Sensing & Injection**: feedback divider, current sense, AC injection source, `Bode_Probe2`, and `PERIODIC_OP_V8` POP trigger sit directly below their power-stage tap points.
   - **Bottom Band — Control & Drive**: reference, error amp / compensator / DTF / SystemDesigner / Verilog block, comparator, latch, and gate driver flow cleanly along one direction.
2. **Local Ground Baseline (No Spiderweb Ground Bus)**:
   - Never run a single long black ground wire across the entire sheet connecting distant blocks.
   - Place local `gnd` symbols beneath each shunt branch, aligned to a consistent horizontal baseline Y-coordinate per band.
3. **Named Net Labels Over Long Cross-Band Wires**:
   - Use orthogonal short wires inside each functional block.
   - For feedback returns or cross-band signals spanning > 2 blocks (e.g., `VOUT`, `SW`, `PWM_HS`, `PWM_LS`, `FB`), use aligned `term` labels oriented away from symbol bodies.
4. **Non-Overlapping Typography**:
   - Horizontal two-pin parts (`ind`, series `res`): place `REF` above and `VALUE` below (or stacked clearly outside the wire axis).
   - Vertical parts (`cap`, shunt `res`, switches, sources): place `REF`/`VALUE` on the uncluttered side (default right), never over wires or pins.
5. **Hierarchy Threshold**:
   - Keep top-level sheets readable at a single glance (typically ≤ 20 core instances). Group reusable subsystems into `.sxcmp` modules with clean external `.Symbol` rectangles and left-input / right-output `modport` ordering.

## 2. Building New Schematics with Composable Motifs

Use `simplis_v4.layout_engine.SheetAssembler` and `assets/motifs/motifs.json`
instead of hand-typing raw pixel coordinates:

- Power motifs: `sync_half_bridge`, `four_switch_bb_bridge`, `lc_output_stage`, `input_emi_filter`, `multiphase_channel_slice`.
- Measurement/injection motifs: `ac_loop_injection`, `zout_current_injection`, `pop_trigger_block`.
- Control/digital motifs: `type2_comp`, `type3_comp`, `laplace_s_block`, `dtf_z_pid_block`, `deadtime_driver`.

Always run the static aesthetic linter before opening SIMetrix:

```powershell
simplis schem lint path/to/circuit.sxsch
```

Resolve all `E_*` errors (`E_OVERLAP_SYMBOL`, `E_WIRE_THROUGH_BODY`, `E_AMBIGUOUS_CROSS`) and review `W_TEXT_COLLISION` / `W_FLOATING_PIN` warnings.

## 3. Lossless Modification of Existing Schematics (`schematic_dom`)

Never rewrite a human-drawn `.sxsch` or `.sxcmp` from scratch just to tweak a
parameter, insert a probe, or attach a submodule. Use the span-preserving DOM engine:

- `simplis schem inspect <file>` — extract instances, parameters, real NetGraph connectivity, and unoccupied `free_regions`.
- `simplis schem patch-params <file> --set L1.VALUE=1.5u --set XCTRL.R2.VALUE=20k --out <out>` — modifies only the targeted `Property` lines; untouched coordinates, comments, wires, and `.sxcmp` external `.Symbol` blocks stay byte-identical.
- `simplis schem insert-series <file> --ref L1 --pin P --device InlineCurrentProbe --new-ref IPROBE1 --out <out>` — splits the attached orthogonal wire (or builds a clean U-bypass if space is tight) and embeds the symbol definition automatically.
- `simplis schem insert-shunt <file> --net VOUT --device cap --new-ref C_ADD --prop VALUE=22u --out <out>` — branches cleanly to a local `gnd`.
- `simplis schem attach-module <file> --module ctrl.sxcmp --ref XCTRL --bind VOUT=VOUT,DRV=PWM --region right --out <out>` — places the module in an unoccupied canvas region with aligned `term` labels.
- `simplis schem diff-net <before> <after>` — verifies no undeclared original net was broken or shorted.

## 4. Observed 8.40 File Integrity Rules

- Every revision-8 wire requires both `Wire x1=...` and its paired `.Wire / Attributes / .EndWire` block.
- Never open a `.sxcmp` directly with `OpenSchem` and `SaveAs` in SIMetrix (drops external `.Symbol`); edit `.sxcmp` via `schematic_dom` or through its parent sheet hierarchy, and verify the external `.Symbol` block remains intact.
- Use `CloseSheet /force` (never `CloseSchem /force`) in SIMetrix batch scripts.
