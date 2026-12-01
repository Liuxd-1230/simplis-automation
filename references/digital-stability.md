# L2 Digital Power Control & Three-Track Frequency-Domain Stability (8.40)

SIMPLIS 8.40 provides full digital power co-simulation **and** exact sampled-data
frequency-domain stability analysis — provided you match the right model layer
to the right analysis track.

## Installed 8.40 Native Digital & Frequency-Domain Assets

Verified on SIMetrix/SIMPLIS 8.40 (`simplis doctor` checks all of these statically):

| Library / Binary | Key Primitives | Native POP+AC? | Primary Role |
|---|---|---|---|
| `simplis_discrete_time_filters.sxslb` | `SIMPLIS_DTF_PID_FILTER_Y__V2`, `1POLE/2POLE`, `UNIT_DELAY`, `SNH`, `TNH`, `SCG` | **Yes (exact Z-domain)** | Continuous-valued discrete-time Z-domain control loops & standalone controller Bode |
| `SIMPLIS_SYSTEMDESIGNER*.sxslb` | `SIMPLIS_SD_ADC_32`, `DAC_32`, `ADDER/MULTIPLIER/DIVIDER_32x32`, `UNIT_DELAY_32`, `LIMITER_32`, `ePWM`, **`SIMPLIS_SD_Bode_Probe_*`** | **Yes (small-signal SD_BUS)** | Full digital power architectures (ADC + arithmetic + ePWM + digital-analog Bode) |
| `simplis_analog_functions.sxslb` | `SIMPLIS_LaplaceXfer1st/2nd/3rdOrder`, `SIMPLIS_TEM_PWM_*`, `SIMPLIS_SUMMER2..6` | **Yes (S-domain)** | S-domain rational controllers, filters & hybrid continuous-discrete studies |
| `iverilog 10.1.1` + `simplis_verilog.vpi` + `smx_dll_spec_interface.exe` | Synthesizable/simulatable RTL `.v` & C-DLL | **Transient + FRA** (not direct `.AC`) | Bit-accurate fixed-point RTL, state machines, nonlinear digital V2, LCO checks |

## Why Pure RTL Verilog Cannot Run Direct `.AC` — and the Three-Track Solution

SIMPLIS `.AC` linearizes the periodic switching trajectory found by `.POP` over
one full period $T_{sw}$ (capturing ZOH, sampling delay, and aliasing up to $f_{sw}/2$).
Pure bit-level RTL Verilog / ideal staircase quantizers have zero local derivative
on quantization steps and external VPI state does not participate in SIMPLIS's
internal POP Jacobian.

v4 solves digital stability completely via a **Single-Source Digital Spec** driving
**three cross-checked tracks**:

### Track 1 — Native SIMPLIS Sampled-Data POP + AC (DTF & SystemDesigner)
- Use `simplis_discrete_time_filters` (continuous-valued Z-domain) or `SIMPLIS_SYSTEMDESIGNER` (with `SIMPLIS_SD_Bode_Probe_Analog-SD_BUS` / `SD_BUS-Analog` / `SD_BUS-SD_BUS`).
- Sweeps the **exact coupled digital-controller + switching-power-stage loop** in seconds, capturing ZOH, computation delay $z^{-k}$, and high-frequency aliasing.
- You can also sweep an **isolated digital module** in POP+AC to verify its own $C(e^{j\omega T_s})$ magnitude and phase before closing the loop.

### Track 2 — Time-Domain FRA & LCO Verification for True RTL Verilog-HDL
- For bit-accurate fixed-point Verilog-HDL, custom state machines, or nonlinear/variable-frequency digital controllers (e.g., digital V2 / adaptive COT):
  1. Run `simplis verilog check <file.v>` (uses 8.40's `iverilog.exe` statically before touching SIMPLIS).
  2. Inject a small-signal sinusoidal or **Multi-Sine** perturbation into the closed loop using `verilog_bridge.build_fra_excitation(...)`.
  3. Run a short settled transient (ideally seeded from steady-state initial conditions) and extract the exact closed-loop Bode response via **Lock-In DFT** (`simplis fra ...`) — identical in principle to a hardware Bode100 / AP300 network analyzer!
  4. Verify **Limit Cycle Oscillation (LCO)** in transient with quantization enabled, and check the analytical necessary condition (`q_dpwm < q_adc`) via `stability.lco_criterion`.

### Track 3 — Analytical Python S/Z-Domain Stability Engine (`simplis_v4.stability`)
- Directly computes:
  - Exact Z-plane closed-loop poles (via Durand-Kerner root finding) and strict unit-circle stability (`max |z| < 1`);
  - S-plane poles (`max Re(s) < 0`), Tustin / Backward-Euler discretization, ZOH & delay frequency response;
  - Theoretical Bode ($f_c$, PM, global min GM, peak sensitivity $M_s$);
  - **Three-Track Alignment (`compare_stability_tracks`)**: overlays Track 3 Theory, Track 1 POP+AC, and Track 2 Verilog FRA to attribute phase/gain differences to delay, gain scaling, aliasing, or quantization.

## Single-Source Digital Controller Workflow

Define one `DigitalControllerSpec` JSON (sampling frequency $f_s$, $b/a$ or PID gains, ADC/DPWM bits, Q-format, saturation, delay cycles), then generate all three aligned representations from it:

```powershell
simplis digital generate controller_spec.json --out-dir outputs/digital_ctrl
simplis verilog check outputs/digital_ctrl/controller.v
simplis stability z-bode controller_spec.json --plant plant.json
```

All three tracks share identical coefficients, preventing drift between frequency-domain analysis and RTL implementation.
