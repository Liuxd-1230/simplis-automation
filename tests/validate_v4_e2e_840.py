"""Opt-in live SIMetrix/SIMPLIS 8.40 end-to-end validation for v4.

Never discovered by `unittest discover -p "test_*.py"`. Run explicitly:
    python tests/validate_v4_e2e_840.py --out-dir outputs/v4-e2e-check
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from simplis_v4.deck_runner import run_deck
from simplis_v4.design_calc import size_buck, synthesize_compensator
from simplis_v4.diagnostics import diagnose_run
from simplis_v4.layout_engine import SheetAssembler, lint_schematic
from simplis_v4.measurements import analyze_bode, analyze_fra, measure_t2
from simplis_v4.native_runner import run_native
from simplis_v4.run_storage import compress_run
from simplis_v4.runtime import resolve_runtime
from simplis_v4.stability import bode_eval, closed_loop_z, compare_stability_tracks, lco_criterion, zoh_buck_plant_z
from simplis_v4.verilog_bridge import (
    DigitalControllerSpec,
    build_fra_excitation,
    check_verilog_syntax,
    generate_dtf_subcircuit,
    generate_system_designer_recipe,
    generate_verilog_module,
    to_transfer_function_z,
)


def run_validation(out_root: Path, *, run_gui: bool = True) -> dict:
    out_root = out_root.resolve()
    if out_root.exists() and any(out_root.iterdir()):
        raise ValueError("Validation output directory must be new or empty")
    out_root.mkdir(parents=True, exist_ok=True)
    report: dict = {"out_root": str(out_root), "checks": {}}

    # 1. Static 8.40 Runtime & Capabilities
    rt = resolve_runtime()
    assert rt["ready"] and rt["version"] == "8.4", f"8.40 runtime not ready: {rt}"
    report["checks"]["runtime"] = {
        "ok": True,
        "install_root": rt["install_root"],
        "capabilities": rt["capabilities"],
    }

    # 2. First-Principles Design + Digital Controller Single-Source Generation + Live iverilog Check
    sizing = size_buck(12.0, 1.2, 10.0, 500e3, ripple_i_ratio=0.3, di_step=5.0, dv_step_max=0.03)
    comp = synthesize_compensator(sizing, fc_hz=40e3, pm_target_deg=60.0, comp_type="digital_pid", fs_hz=500e3, delay_s=2e-6)
    spec = DigitalControllerSpec(
        name="v4_buck_dpid",
        fs_hz=500e3,
        b_coeffs=comp["b"],
        a_coeffs=comp["a"],
        adc_bits=12,
        adc_vref=2.0,
        dpwm_bits=12,
        delay_samples=1,
    )
    dig_dir = out_root / "digital_artifacts"
    dig_dir.mkdir()
    v_path = dig_dir / f"{spec.name}.v"
    v_path.write_text(generate_verilog_module(spec), encoding="utf-8")
    vcheck = check_verilog_syntax(v_path)
    assert vcheck["ok"], f"iverilog check failed: {vcheck}"
    dtf = generate_dtf_subcircuit(spec)
    sd_recipe = generate_system_designer_recipe(spec)
    plant_z = zoh_buck_plant_z(12.0, sizing["inductor"]["l_phase_h"], sizing["capacitor"]["c_out_f"], 0.005, 0.12, 1.0 / 500e3, delay_s=2e-6)
    cl_z = closed_loop_z(plant_z, to_transfer_function_z(spec))
    lco = lco_criterion(1.2, 12.0, 12, 2.0, 12)
    report["checks"]["design_and_digital"] = {
        "ok": True,
        "l_uH": round(sizing["inductor"]["l_phase_h"] * 1e6, 3),
        "c_uF": round(sizing["capacitor"]["c_out_f"] * 1e6, 3),
        "iverilog_ok": vcheck["ok"],
        "z_max_pole_mag": round(cl_z["max_pole_mag"], 5),
        "z_stable": cl_z["is_stable"],
        "lco_free_necessary": lco["lco_free_necessary"],
        "dtf_sections": len(dtf["sections"]),
        "sd_probe_count": len(sd_recipe.get("bode_probes", [])),
    }

    # 3. Live Standalone SIMPLIS 8.40 Run: Multi-Sine FRA on an RC Low-Pass Filter + Streaming Measure + Gzip Archive
    # Analytical H(jw) = 1 / (1 + j*w*R*C), R=1k, C=10n -> f_p = 15.915 kHz
    fra_freqs = [2e3, 6e3, 16e3, 40e3]
    exc = build_fra_excitation(
        fra_freqs, amplitude=0.1, settle_cycles=4, measure_cycles=6,
        mode="multi_sine", node_pos="1", node_neg="0",
    )
    t_end = exc["t_end"]
    t_start = exc["t_start"]
    deck_dir = out_root / "fra_source"
    deck_dir.mkdir()
    rc_inc = deck_dir / "rc_plant.inc"
    rc_inc.write_text("R1 1 2 1k\nC1 2 0 10n IC=0\n", encoding="utf-8")
    fra_deck = deck_dir / "fra_rc.ckt"
    fra_deck.write_text(
        "* v4 Live Multi-Sine FRA + Include Staging Verification\n"
        f"{exc['sin_cards']}\n"
        ".INCLUDE rc_plant.inc\n"
        ".OPTIONS PSP_NPT=16001\n"
        f".TRAN {t_end:.9g} 0\n"
        ".PRINT V(1) V(2)\n"
        ".END\n",
        encoding="utf-8",
    )
    fra_run = out_root / "run_fra_live"
    deck_res = run_deck(fra_deck, fra_run, project_root=deck_dir, timeout=60, max_raw_mb=50)
    assert deck_res["completed"], f"Live SIMPLIS FRA deck failed: {deck_res}"
    t2_path = fra_run / "fra_rc.ckt.t2"
    orig_bytes = t2_path.stat().st_size
    meas = measure_t2(t2_path, columns=["V(1)", "V(2)"], start=t_start, end=t_end)
    fra_res = analyze_fra(t2_path, input_col="V(1)", output_col="V(2)", freqs_hz=fra_freqs, start=t_start, end=t_end, negate=False)

    # Compare Lock-In FRA against exact analytical H(jw) = 1/(1 + j*2*pi*f*1k*10n)
    max_mag_err = 0.0
    max_phase_err = 0.0
    for pt in fra_res["points"]:
        f = pt["freq_hz"]
        h = 1.0 / (1.0 + 1j * 2.0 * math.pi * f * 1e3 * 10e-9)
        mag_th = 20.0 * math.log10(abs(h))
        ph_th = math.degrees(math.atan2(h.imag, h.real))
        max_mag_err = max(max_mag_err, abs(pt["mag_db"] - mag_th))
        max_phase_err = max(max_phase_err, abs(pt["phase_deg"] - ph_th))
    assert max_mag_err < 0.25 and max_phase_err < 2.0, f"FRA accuracy off: mag={max_mag_err} dB, ph={max_phase_err} deg"

    # Lossless gzip compression + transparent re-read check
    comp_res = compress_run(fra_run, apply=True)
    gz_path = fra_run / "fra_rc.ckt.t2.gz"
    assert gz_path.is_file() and not t2_path.exists()
    meas_gz = measure_t2(gz_path, columns=["V(2)"], start=t_start, end=t_end)
    assert abs(meas_gz["metrics"]["V(2)"]["time_rms"] - meas["metrics"]["V(2)"]["time_rms"]) < 1e-12
    report["checks"]["live_simplis_fra_and_compression"] = {
        "ok": True,
        "elapsed_s": deck_res["elapsed_seconds"],
        "orig_t2_bytes": orig_bytes,
        "compressed_bytes": gz_path.stat().st_size,
        "compression_ratio": round(orig_bytes / max(1, gz_path.stat().st_size), 2),
        "fra_max_mag_err_db": round(max_mag_err, 4),
        "fra_max_phase_err_deg": round(max_phase_err, 4),
    }

    # 4. Motif-Assembled Aesthetic Schematic + Layout Lint
    asm = SheetAssembler()
    asm.add_motif("sync_half_bridge", band="power")
    asm.add_motif("lc_output_stage", band="power")
    asm.add_motif("ac_loop_injection", band="sense")
    asm.add_motif("pop_trigger_block", band="sense")
    asm.add_motif("dtf_z_pid_block", band="control")
    asm.add_motif("deadtime_driver", band="control")
    asm.finalize_connections()
    motif_path = out_root / "assembled_digital_buck.sxsch"
    doc = asm.save(motif_path)
    lint = lint_schematic(doc)
    assert lint["ok"], f"Motif assembly lint failed: {lint}"
    report["checks"]["motif_aesthetic_assembly"] = {
        "ok": True,
        "path": str(motif_path),
        "score": lint["score"],
        "errors": len(lint["errors"]),
        "warnings": len(lint["warnings"]),
    }

    # 5. Live Multi-Group Native SIMetrix/SIMPLIS 8.40 Run (POP + AC in ONE launch!)
    if run_gui:
        buck_src = ROOT / "examples/native/acot_buck/buck_pop_ac.sxsch"
        native_run_dir = out_root / "run_native_pop_ac"
        nres = run_native(
            buck_src,
            native_run_dir,
            group_vectors={
                "simplis_pop1": ["#VOUT", "IPRB_LOAD#P"],
                "simplis_ac1": ["XBUCK.XSENSE.#FB_DIV", "XBUCK.XSENSE.#FB"],
            },
            timeout=120,
        )
        assert nres["completed"], f"Multi-group native POP+AC run failed: {nres}"
        # Run Bode on exported complex Show vectors
        ac_files = {v["vector"]: native_run_dir / v["file"] for v in nres["vectors"] if v["group"] == "simplis_ac1"}
        bode_live = analyze_bode(
            (ac_files["XBUCK.XSENSE.#FB_DIV"], ac_files["XBUCK.XSENSE.#FB"]),
            negate=True,
        )
        assert 100e3 < bode_live["fc_hz"] < 300e3 and bode_live["pm_deg"] > 45.0
        report["checks"]["live_native_multigroup_pop_ac"] = {
            "ok": True,
            "groups_exported": sorted({v["group"] for v in nres["vectors"]}),
            "fc_hz": round(bode_live["fc_hz"], 1),
            "pm_deg": round(bode_live["pm_deg"], 2),
            "global_min_gm_db": round(bode_live["gm_db"], 2) if bode_live["gm_db"] is not None else None,
            "phase_crossing_count": len(bode_live["phase_crossings"]),
        }

    report["all_ok"] = all(c["ok"] for c in report["checks"].values())
    (out_root / "v4_validation_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--no-gui", action="store_true")
    args = p.parse_args()
    print(json.dumps(run_validation(args.out_dir, run_gui=not args.no_gui), ensure_ascii=False, indent=2))
