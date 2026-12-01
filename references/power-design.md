# Power Electronics Architect Workflow (v4)

Design from first principles **before** drawing or opening the simulator. Every
non-trivial converter design or redesign follows this 5-step engineering loop.

## Step 1 — Structured Spec Sheet

Establish explicit boundaries (mark assumed values clearly if unspecified):

- **Electrical operating range**: $V_{in,\min}$, $V_{in,\text{nom}}$, $V_{in,\max}$, $V_{out}$, $I_{out,\min}$, $I_{out,\max}$.
- **Dynamic & ripple targets**: steady-state $\Delta V_{pp}$, load-step $\Delta I / \Delta V_{\max}$, line-step overshoot, switching frequency $f_{sw}$.
- **Stability targets**: crossover frequency $f_c$, phase margin $\text{PM} \ge 50^\circ\text{–}60^\circ$, global minimum gain margin $\text{GM} \ge 10\text{ dB}$, peak sensitivity $M_s$, and output impedance mask $|Z_{out}(f)|$.
- **Operating modes & fidelity**: CCM/DCM, multiphase count $N$, L0–L3 fidelity target.

## Step 2 — Topology & Control Architecture Trade-off

Evaluate physical constraints quantitatively before selecting components:

- **Multiphase interleaving**: effective output ripple current scales by the cancellation factor
  $$K_c(D, N) = \frac{N \cdot (D - m/N) \cdot ((m+1)/N - D)}{D(1-D)}, \quad m = \lfloor N D \rfloor$$
  Zero net output ripple occurs at $D = k/N$. Choose $N$ from per-phase current/thermal budget and ripple cancellation.
- **RHPZ constraint (Boost / Buck-Boost / Flyback CCM)**:
  $$f_{RHPZ} = \frac{R_{load}(1-D)^2}{2\pi L} \quad (\text{Boost}), \qquad f_c \le \frac{f_{RHPZ}}{4}\text{–}\frac{f_{RHPZ}}{5}$$
  Never attempt to push crossover above $f_{RHPZ}/4$ with linear single-loop compensation.
- **Peak Current Mode (PCM) subharmonic stability**: require external ramp slope $S_e \ge 0.5 S_f$ (where $S_f = V_{out}/L$ for Buck) when $D > 0.5$ or across worst-case duty cycle.
- **COT / ACOT stability**: requires sufficient in-phase ramp at the comparator (`ESR * C_out > T_on / 2`, or explicit external SW–VOUT ripple injection network when using low-ESR ceramic capacitors).
- **Digital control delay budget**: total loop delay $T_d = T_{\text{sample}} + T_{\text{comp}} + T_{\text{dpwm}}$ introduces pure phase lag
  $$\Delta\phi_{\text{delay}}(f_c) = -360^\circ \cdot f_c \cdot T_d$$
  At $f_{sw}=500\text{ kHz}$ with one full cycle delay ($T_d = 2\,\mu\text{s}$), $f_c = 50\text{ kHz}$ already loses $36^\circ$ of phase margin before counting plant or filter poles.

## Step 3 — First-Principles Analytical Sizing (`design_calc`)

Run the stdlib analytical engine before creating or tuning schematics:

```powershell
simplis design buck --vin 12 --vout 1.2 --iout 10 --fsw 500k --ripple-i 0.3 --dv-step 30m --di-step 5 --n-phases 4
simplis design boost --vin 12 --vout 24 --iout 4 --fsw 300k
simplis design flyback --vin-min 90 --vin-max 265 --vout 12 --iout 3 --fsw 100k
simplis design llc --vin-nom 400 --vin-min 360 --vin-max 420 --vout 12 --iout 20 --fr 100k
```

Key sizing rules enforced by `design_calc`:
- **Inductor**: size by ripple ratio $r \in [0.2, 0.4]$ at worst-case $V_{in}$; verify peak current $I_{pk}$ and RMS stress.
- **Output capacitor**: compute all three lower bounds and take the **binding maximum**:
  1. Steady-state capacitive ripple bound
  2. ESR ripple bound
  3. Large-signal load-step energy bound: $C_{\min} \ge \frac{L \cdot \Delta I^2}{2 V_{out} \Delta V_{os}}$ (Buck unload)
- **Compensator synthesis**: derive initial Type-II / Type-III / OTA / Digital PID (2P2Z/3P3Z) parameters directly from plant $f_{LC}$, $f_{ESR}$, $f_{RHPZ}$, and delay budget so the **first simulation** is already near target.

## Step 4 — Verification Matrix

Never declare a converter verified from a single nominal transient. Run the task-appropriate subset of:

1. **POP Steady-State Corners**: $(V_{in,\min}, V_{in,\max}) \times (I_{min}, I_{max})$ — check DC regulation, $\Delta V_{pp}$, $f_{sw}$, inductor peak/RMS, phase current sharing.
2. **4-Port Small-Signal Matrix (POP + AC)**:
   - Loop gain $T(s)$ ($f_c$, PM, **global minimum GM** across all $-180^\circ$ crossings)
   - Closed-loop output impedance $Z_{out}(s)$ (verify $|Z_{out}|_{\max} \le \Delta V_{\max} / \Delta I$)
   - Audio susceptibility $G_{vg}(s)$ (PSRR)
   - Input impedance $Z_{in}(s)$ (Middlebrook criterion with EMI filter: $|Z_{out,\text{filt}}| \ll |Z_{in,\text{conv}}|$)
3. **Large-Signal Transients**: cold-start soft-start (separate from precharged POP!), bidirectional Load Step, Line Step.
4. **Fidelity Escalation**: L1 loss/efficiency verification (PWL MOSFET + DCR/ESR) and L2 quantization/LCO check for digital controllers.

## Step 5 — Theory vs. Simulation Deviation Attribution

Compare `design_calc` / `stability` analytical predictions against SIMPLIS POP+AC and FRA measurements using `compare_stability_tracks`:

- **Linear phase lag difference** ($\Delta\phi \propto -f$) → unmodeled sampling, gate-drive, deadtime, or comparator propagation delay ($\Delta T_d$).
- **Constant magnitude offset** → feedback divider ratio, modulator gain $V_{in}/V_{\text{ramp}}$, or ADC/DPWM scaling mismatch.
- **High-frequency magnitude/phase divergence** → ESR zero shift, switching-frequency folding/aliasing near $f_{sw}/2$, or nonlinear saturation/quantization.

Fix the physical cause first; reserve black-box optimization for fine Pareto refinement after the physics match.
