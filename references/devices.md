# Device & Model Interface Lookup (8.40)

Lookups are strictly static and never launch SIMetrix or SIMPLIS.

## 1. Bilingual Functional Device Lookup

```powershell
simplis find "测量支路电流"
simplis find "数字PID" --official
simplis find "bode probe" --official
simplis symbols --library "D:/SIMetrix840/support/symbollibs/simplis_discrete_time_filters.sxslb" --query PID
```

Search priority:
1. Curated user reference (`assets/device-reference/devices.sxsch` + `index.json`) for fast common power-stage/control symbols.
2. Installed 8.40 official symbol libraries (`support/symbollibs/*.sxslb`), highlighting:
   - `passives.sxslb`, `sources.sxslb`, `connection.sxslb`, `simplis.sxslb`
   - `simplis_discrete_time_filters.sxslb` (Z-domain filters)
   - `SIMPLIS_SYSTEMDESIGNER.sxslb`, `SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb`, `SIMPLIS_SYSTEMDESIGNER_PWMs.sxslb`
   - `simplis_analog_functions.sxslb` (Laplace S-domain, summers, PWMs, drivers)

## 2. Parameterized Model Interface Lookup (`support/models/*.lb`)

Symbols with `PARAM_MODEL_NAME` or `SIMPLIS_TEMPLATE` subcircuit calls point into
installed `.lb` model libraries. Inspect their exact subcircuit pins and `vars:`
parameters statically without copying vendor files into version control:

```powershell
simplis model-info SIMPLIS_DTF_PID_FILTER_Y__V2
simplis model-info PERIODIC_OP_V8
```

## 3. Critical 8.40 Pin & Model Rules

- A symbol pin's visual coordinate is **not** its netlist order: always read `order` and `SIMPLIS_TEMPLATE`. Rotation transforms pin coordinates (`transform_pin`).
- `InlineCurrentProbe` goes **in series**; its arrow defines positive current and it emits a 0 V sensing source + `.PRINT`/`.GRAPH`. Do not replace it with a plain DC source.
- Raw `.subckt` definitions in SIMPLIS 8.40 require local `.MODEL` definitions inside the subcircuit scope.
- Parameterized symbols backed by `.lb` files require SIMetrix `PreProcessNetlist` before running in standalone `simplis.exe`.
