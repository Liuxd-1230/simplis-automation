"""Track C comprehensive unit test suite (pure stdlib; never launches SIMetrix/SIMPLIS)."""

from __future__ import annotations

import math
from pathlib import Path
import shutil
import tempfile
import unittest

from simplis_v4 import design_calc, device_lookup, layout_engine, schematic_dom
from simplis_v4.runtime import resolve_runtime


REPO_ROOT = Path(__file__).resolve().parents[1]
ACOT_DIR = REPO_ROOT / "examples" / "native" / "acot_buck"
BUCK_SXSCH = ACOT_DIR / "buck_pop_ac.sxsch"
BUCK_CORE_SXCMP = ACOT_DIR / "buck_core.sxcmp"
TIMER_SXCMP = ACOT_DIR / "timer.sxcmp"


class TestSchematicDomAndPatch(unittest.TestCase):
    def test_lossless_roundtrip_real_sxsch_and_sxcmp(self) -> None:
        targets = [BUCK_SXSCH, BUCK_CORE_SXCMP, *sorted(ACOT_DIR.glob("*.sxcmp"))]
        seen: set[Path] = set()
        for path in targets:
            if path in seen or not path.is_file():
                continue
            seen.add(path)
            raw_before = path.read_bytes()
            doc = schematic_dom.parse_schematic(path)
            raw_after = doc.serialize().encode(doc.encoding)
            self.assertEqual(raw_before, raw_after, f"Roundtrip byte mismatch on {path.name}")
            if path.suffix.lower() == ".sxcmp":
                self.assertIsNotNone(doc.external_symbol, f"Expected external .Symbol in {path.name}")
                self.assertIn(doc.external_symbol.raw.encode(doc.encoding), raw_after)

    def test_transform_pin_all_8_orientations(self) -> None:
        self.assertEqual(schematic_dom.transform_pin(100, 200, "N0"), (100, 200))
        self.assertEqual(schematic_dom.transform_pin(100, 200, "N90"), (-200, 100))
        self.assertEqual(schematic_dom.transform_pin(100, 200, "N180"), (-100, -200))
        self.assertEqual(schematic_dom.transform_pin(100, 200, "N270"), (200, -100))
        self.assertEqual(schematic_dom.transform_pin(100, 200, "M0"), (-100, 200))
        self.assertEqual(schematic_dom.transform_pin(100, 200, "M90"), (-200, -100))
        self.assertEqual(schematic_dom.transform_pin(100, 200, "M180"), (100, -200))
        self.assertEqual(schematic_dom.transform_pin(100, 200, "M270"), (200, 100))

    def test_inspect_schematic_and_netgraph(self) -> None:
        top = schematic_dom.inspect_schematic(BUCK_SXSCH)
        self.assertEqual(top["file_type"], "sxsch")
        self.assertFalse(top["has_external_symbol"])
        self.assertEqual(len(top["child_components"]), 1)
        self.assertEqual(top["child_components"][0]["ref"], "XBUCK")
        self.assertIn(".POP", top["analysis_text"])
        self.assertIn("right", top["free_regions"])
        self.assertIn("bottom", top["free_regions"])
        self.assertIn("top_left", top["free_regions"])
        # Verify real connectivity across XBUCK external pins and wires
        self.assertIn("0", top["nets"])
        self.assertIn(["VIN1", "N"], top["nets"]["0"])
        self.assertIn("VOUT", top["nets"])
        self.assertIn(["XBUCK", "VOUT"], top["nets"]["VOUT"])
        self.assertIn(["IPRB_LOAD", "P"], top["nets"]["VOUT"])

        core = schematic_dom.inspect_schematic(BUCK_CORE_SXCMP)
        self.assertEqual(core["file_type"], "sxcmp")
        self.assertTrue(core["has_external_symbol"])
        self.assertEqual(len(core["external_symbol"]["pins"]), 4)
        self.assertIn("SW", core["nets"])
        self.assertIn(["L1", "P"], core["nets"]["SW"])
        self.assertIn(["POWER_HS", "N"], core["nets"]["SW"])
        self.assertIn("VOUT", core["nets"])
        self.assertIn(["IPRB_C", "P"], core["nets"]["VOUT"])
        self.assertIn(["IPRB_L", "N"], core["nets"]["VOUT"])
        self.assertIn(["XSENSE", "VOUT"], core["nets"]["VOUT"])
        # COUT.P connects through inline current probe IPRB_C.N
        cout_net = next(n for n, ps in core["nets"].items() if ["COUT", "P"] in ps)
        self.assertIn(["IPRB_C", "N"], core["nets"][cout_net])

    def test_netgraph_orthogonal_t_junction(self) -> None:
        # Build a small sheet where R2 connects to the midpoint (interior) of a horizontal wire
        asm = layout_engine.SheetAssembler(title="T-junction test")
        asm.add_instance("res", x=0, y=0, orient="N270", ref="R1", props={"VALUE": "1k"})
        asm.add_instance("res", x=960, y=0, orient="N270", ref="R3", props={"VALUE": "1k"})
        asm.add_instance("res", x=600, y=240, orient="N0", ref="R2", props={"VALUE": "1k"})
        asm.add_wire(360, 0, 960, 0)  # horizontal wire from R1.N=(360,0) to R3.P=(960,0)
        asm.add_wire(600, 0, 600, 240)  # T-junction lands on interior (600, 0)
        asm.add_gnd(x=600, y=600)
        doc = asm.build()
        nets = schematic_dom.build_netgraph(doc)
        mid_net = next(n for n, ps in nets.items() if ("R1", "N") in ps)
        self.assertIn(("R2", "P"), nets[mid_net])
        self.assertIn(("R3", "P"), nets[mid_net])
        self.assertIn(("R2", "N"), nets["0"])

    def test_patch_parameters_top_level_and_hierarchical(self) -> None:
        orig_core_bytes = BUCK_CORE_SXCMP.read_bytes()
        orig_core_doc = schematic_dom.parse_schematic(BUCK_CORE_SXCMP)
        assert orig_core_doc.external_symbol is not None
        orig_ext_sym_raw = orig_core_doc.external_symbol.raw

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # Copy sibling sxcmp files for realistic staged directory
            for f in ACOT_DIR.glob("*.sxcmp"):
                shutil.copy2(f, tmp_dir / f.name)
            staged_top = tmp_dir / "buck_pop_ac.sxsch"

            res = schematic_dom.patch_parameters(
                BUCK_SXSCH,
                ["VIN1=24", "XBUCK.L1.VALUE=2.2u IC=0", "XBUCK.RESR=0.01"],
                out_path=staged_top,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["netgraph_diff"]["intact"])
            self.assertEqual(len(res["changes"]), 3)

            top_doc = schematic_dom.parse_schematic(staged_top)
            vin1 = next(i for i in top_doc.instances if i.ref == "VIN1")
            self.assertEqual(vin1.value, "24")

            core_doc = schematic_dom.parse_schematic(tmp_dir / "buck_core.sxcmp")
            l1 = next(i for i in core_doc.instances if i.ref == "L1")
            resr = next(i for i in core_doc.instances if i.ref == "RESR")
            self.assertEqual(l1.value, "2.2u IC=0")
            self.assertEqual(resr.value, "0.01")
            # External .Symbol in .sxcmp MUST remain byte-for-byte identical
            self.assertIsNotNone(core_doc.external_symbol)
            self.assertEqual(core_doc.external_symbol.raw, orig_ext_sym_raw)
            # Original repo file untouched
            self.assertEqual(BUCK_CORE_SXCMP.read_bytes(), orig_core_bytes)

    def test_insert_series_inline_and_u_bypass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_inline = Path(tmp) / "buck_inline.sxsch"
            shutil.copy2(BUCK_CORE_SXCMP, Path(tmp) / BUCK_CORE_SXCMP.name)
            res = schematic_dom.insert_series(
                BUCK_SXSCH,
                ref="VIN1",
                pin="P",
                device_name="InlineCurrentProbe",
                new_ref="IPRB_VIN",
                props={"LABEL": "I_VIN"},
                out_path=out_inline,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["mode"], "inline")
            self.assertTrue(res["netgraph_diff"]["intact"])
            nets = schematic_dom.build_netgraph(schematic_dom.parse_schematic(out_inline))
            vin_net = next(n for n, ps in nets.items() if ("VIN1", "P") in ps)
            xbuck_net = next(n for n, ps in nets.items() if ("XBUCK", "SUPPLY") in ps)
            self.assertNotEqual(vin_net, xbuck_net)
            self.assertIn(("IPRB_VIN", "P"), nets[vin_net])
            self.assertIn(("IPRB_VIN", "N"), nets[xbuck_net])

            # Test tight wire triggering orthogonal U-bypass
            tight_src = Path(tmp) / "tight.sxsch"
            tight_out = Path(tmp) / "tight_bypass.sxsch"
            asm = layout_engine.SheetAssembler()
            asm.add_instance("dc_source", x=0, y=0, orient="N0", ref="V1", props={"VALUE": "5"})
            asm.add_instance("res", x=120, y=0, orient="N0", ref="R1", props={"VALUE": "10"})
            asm.add_gnd(x=0, y=480)
            asm.add_gnd(x=120, y=360)
            asm.add_wire(0, 0, 120, 0)  # only 120 units wide; inserting 480-unit ind requires U-bypass
            asm.save(tight_src)

            res_u = schematic_dom.insert_series(
                tight_src,
                ref="V1",
                pin="P",
                device_name="ind",
                new_ref="L_SER",
                props={"VALUE": "1u"},
                out_path=tight_out,
            )
            self.assertTrue(res_u["ok"])
            self.assertEqual(res_u["mode"], "u_bypass")
            nets_u = schematic_dom.build_netgraph(schematic_dom.parse_schematic(tight_out))
            v1_net = next(n for n, ps in nets_u.items() if ("V1", "P") in ps)
            r1_net = next(n for n, ps in nets_u.items() if ("R1", "P") in ps)
            self.assertIn(("L_SER", "P"), nets_u[v1_net])
            self.assertIn(("L_SER", "N"), nets_u[r1_net])

    def test_insert_shunt_and_attach_module(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for f in ACOT_DIR.glob("*.sxcmp"):
                shutil.copy2(f, tmp_dir / f.name)
            shunt_out = tmp_dir / "buck_shunt.sxsch"

            res_shunt = schematic_dom.insert_shunt(
                BUCK_SXSCH,
                net_or_anchor="VOUT",
                device_name="cap",
                new_ref="C_BULK",
                props={"VALUE": "47u"},
                add_ground=True,
                out_path=shunt_out,
            )
            self.assertTrue(res_shunt["ok"])
            self.assertTrue(res_shunt["netgraph_diff"]["intact"])
            nets = schematic_dom.build_netgraph(schematic_dom.parse_schematic(shunt_out))
            self.assertIn(("C_BULK", "P"), nets["VOUT"])
            self.assertIn(("C_BULK", "N"), nets["0"])

            attach_out = tmp_dir / "buck_attached.sxsch"
            res_att = schematic_dom.attach_module(
                shunt_out,
                module_path=tmp_dir / "timer.sxcmp",
                ref="XTIMER_AUX",
                module_name="timer_aux",
                net_bindings={"VIN": "VOUT", "VOUT": "VOUT", "PWM_HS": "TRIG_AUX", "TON_DONE": "TON_AUX"},
                region="right",
                out_path=attach_out,
            )
            self.assertTrue(res_att["ok"])
            self.assertGreaterEqual(len(res_att["bound_ports"]), 2)
            self.assertTrue(res_att["netgraph_diff"]["intact"])
            nets_att = schematic_dom.build_netgraph(schematic_dom.parse_schematic(attach_out))
            self.assertIn(("XTIMER_AUX", "VOUT"), nets_att["VOUT"])

    def test_diff_netgraphs_detects_broken_and_shorted(self) -> None:
        before = {"VIN": {("V1", "P"), ("S1", "P")}, "VOUT": {("L1", "N"), ("R1", "P")}}
        # Break VIN and short L1.N to V1.P
        after = {"VIN": {("V1", "P"), ("L1", "N"), ("R1", "P")}, "ORPHAN": {("S1", "P")}}
        diff = schematic_dom.diff_netgraphs(before, after)
        self.assertFalse(diff["intact"])
        self.assertEqual(len(diff["broken_original_nets"]), 1)
        self.assertEqual(len(diff["shorted_original_nets"]), 1)


class TestMotifsLayoutEngineAndLinter(unittest.TestCase):
    def test_all_13_required_motifs_exist(self) -> None:
        catalog = layout_engine.load_motif_catalog()
        required = {
            "sync_half_bridge",
            "four_switch_bb_bridge",
            "lc_output_stage",
            "input_emi_filter",
            "ac_loop_injection",
            "zout_current_injection",
            "pop_trigger_block",
            "type2_comp",
            "type3_comp",
            "laplace_s_block",
            "dtf_z_pid_block",
            "deadtime_driver",
            "multiphase_channel_slice",
        }
        self.assertTrue(required.issubset(set(catalog["motifs"].keys())))

    def test_assemble_buck_plus_ac_injection_passes_lint_zero_errors(self) -> None:
        asm = layout_engine.SheetAssembler(
            title="Synchronous Buck + AC Loop Injection + Type-III Compensator",
            analysis_text=".OPTIONS PSP_NPT=1001\n.AC DEC 50 1k 2Meg",
        )
        asm.add_motif("sync_half_bridge", ref_suffix="1")
        asm.add_motif("lc_output_stage", ref_suffix="1", param_overrides={"L1": {"VALUE": "2.2u"}, "COUT": {"VALUE": "100u"}})
        asm.add_motif("ac_loop_injection", ref_suffix="1")
        asm.add_motif("pop_trigger_block", ref_suffix="1")
        asm.add_motif("type3_comp", ref_suffix="1")
        asm.add_motif("deadtime_driver", ref_suffix="1")

        doc = asm.build()
        report = layout_engine.lint_schematic(doc)
        self.assertEqual(report["errors"], [], f"Unexpected lint errors: {report['errors']}")
        self.assertTrue(report["ok"])
        self.assertGreaterEqual(report["score"], 85)

        # Verify lossless save + re-parse
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "assembled_buck.sxsch"
            doc.save(out)
            reparsed = schematic_dom.parse_schematic(out)
            self.assertEqual(out.read_text(encoding="utf-8"), reparsed.serialize())
            nets = schematic_dom.build_netgraph(reparsed)
            self.assertIn("VOUT", nets)
            self.assertIn("0", nets)
            self.assertIn(("L1", "N"), nets[next(n for n, ps in nets.items() if ("IPRB_L1", "P") in ps)])

    def test_every_motif_individually_zero_lint_errors(self) -> None:
        active = resolve_runtime()
        has_840 = bool(active.get("symbol_library_count"))
        installed_only = {"laplace_s_block", "dtf_z_pid_block"}
        catalog = layout_engine.load_motif_catalog()
        for name in sorted(catalog["motifs"]):
            if name in installed_only and not has_840:
                continue
            asm = layout_engine.SheetAssembler(title=f"Motif {name}")
            asm.add_motif(name)
            doc = asm.build()
            report = layout_engine.lint_schematic(doc)
            self.assertEqual(report["errors"], [], f"Motif {name} produced lint errors: {report['errors']}")
            floating = [w for w in report["warnings"] if w["code"] == "W_FLOATING_PIN"]
            self.assertEqual(floating, [], f"Motif {name} has floating pins: {floating}")

    def test_linter_catches_all_error_and_warning_classes(self) -> None:
        # 1. E_OVERLAP_SYMBOL + W_FLOATING_PIN
        asm1 = layout_engine.SheetAssembler()
        asm1.add_instance("res", x=0, y=0, orient="N0", ref="R1", props={"VALUE": "1k"})
        asm1.add_instance("res", x=0, y=120, orient="N0", ref="R2", props={"VALUE": "2k"})
        rep1 = layout_engine.lint_schematic(asm1.build())
        codes1 = {e["code"] for e in rep1["errors"]} | {w["code"] for w in rep1["warnings"]}
        self.assertIn("E_OVERLAP_SYMBOL", codes1)
        self.assertIn("W_FLOATING_PIN", codes1)

        # 2. E_WIRE_THROUGH_BODY
        asm2 = layout_engine.SheetAssembler()
        asm2.add_instance("res", x=480, y=0, orient="N0", ref="R1", props={"VALUE": "1k"})
        asm2.add_wire(0, 180, 960, 180)  # cuts directly across R1 body y=90..270
        rep2 = layout_engine.lint_schematic(asm2.build())
        self.assertIn("E_WIRE_THROUGH_BODY", {e["code"] for e in rep2["errors"]})

        # 3. E_AMBIGUOUS_CROSS (4-way junction at (480, 480))
        asm3 = layout_engine.SheetAssembler()
        asm3.add_wire(0, 480, 480, 480)
        asm3.add_wire(480, 480, 960, 480)
        asm3.add_wire(480, 0, 480, 480)
        asm3.add_wire(480, 480, 480, 960)
        rep3 = layout_engine.lint_schematic(asm3.build())
        self.assertIn("E_AMBIGUOUS_CROSS", {e["code"] for e in rep3["errors"]})

        # 4. W_LONG_FEEDBACK_WIRE + W_TEXT_COLLISION
        asm4 = layout_engine.SheetAssembler()
        asm4.add_instance("res", x=480, y=480, orient="N270", ref="R_LONG", props={"VALUE": "100k"})
        # Wire passes right through R_LONG's top text region and meanders > 7200 units
        asm4.add_wire(0, 360, 4800, 360)
        asm4.add_wire(4800, 360, 4800, 3600)
        rep4 = layout_engine.lint_schematic(asm4.build())
        warn_codes4 = {w["code"] for w in rep4["warnings"]}
        self.assertIn("W_LONG_FEEDBACK_WIRE", warn_codes4)
        self.assertIn("W_TEXT_COLLISION", warn_codes4)


class TestDesignCalc(unittest.TestCase):
    def test_ripple_cancellation_exact(self) -> None:
        self.assertAlmostEqual(design_calc.ripple_cancellation_factor(0.3, 1), 1.0, places=12)
        self.assertAlmostEqual(design_calc.ripple_cancellation_factor(0.25, 4), 0.0, places=12)
        self.assertAlmostEqual(design_calc.ripple_cancellation_factor(0.5, 2), 0.0, places=12)
        self.assertAlmostEqual(design_calc.ripple_cancellation_factor(0.25, 2), 2.0 / 3.0, places=12)
        self.assertAlmostEqual(design_calc.ripple_cancellation_factor(0.75, 4), 0.0, places=12)

    def test_size_buck_single_and_multiphase(self) -> None:
        r1 = design_calc.size_buck(
            vin=12.0, vout=1.2, iout=10.0, fsw=500e3,
            ripple_i_ratio=0.3, dv_ripple_max=15e-3, di_step=5.0, dv_step_max=50e-3,
        )
        self.assertAlmostEqual(r1["duty"], 0.1, places=9)
        self.assertAlmostEqual(r1["ripple_cancellation_kc"], 1.0, places=9)
        # L = (12 - 1.2) * 0.1 / (500e3 * 3.0) = 0.72 uH
        self.assertAlmostEqual(r1["inductor"]["l_phase_h"], 0.72e-6, places=12)
        # Load step C = L * di^2 / (2 * vout * dv) = 0.72e-6 * 25 / (2 * 1.2 * 0.05) = 150 uF
        self.assertAlmostEqual(r1["capacitor"]["c_min_step_f"], 150e-6, places=10)
        self.assertEqual(r1["capacitor"]["binding_constraint"], "load_step_energy")
        self.assertGreater(r1["losses"]["efficiency"], 0.7)
        self.assertLess(r1["losses"]["efficiency"], 1.0)

        # 4-phase at D=0.25 -> exact zero output ripple cancellation!
        r4 = design_calc.size_buck(vin=12.0, vout=3.0, iout=40.0, fsw=500e3, n_phases=4)
        self.assertAlmostEqual(r4["ripple_cancellation_kc"], 0.0, places=12)
        self.assertAlmostEqual(r4["inductor"]["di_out_pp_a"], 0.0, places=12)

    def test_size_boost_and_buck_boost_rhpz(self) -> None:
        bst = design_calc.size_boost(vin=12.0, vout=24.0, iout=2.0, fsw=300e3)
        self.assertAlmostEqual(bst["duty"], 0.5, places=9)
        expected_rhpz = (12.0 * 0.25) / (2.0 * math.pi * bst["inductor"]["l_eff_h"])
        self.assertAlmostEqual(bst["dynamics"]["f_rhpz_hz"], expected_rhpz, places=6)
        self.assertAlmostEqual(bst["dynamics"]["fc_max_hz"], expected_rhpz / 4.0, places=6)

        bb = design_calc.size_buck_boost(vin=12.0, vout=12.0, iout=3.0, fsw=400e3)
        self.assertAlmostEqual(bb["duty"], 0.5, places=9)
        expected_bb_rhpz = (4.0 * 0.25) / (2.0 * math.pi * bb["inductor"]["l_h"] * 0.5)
        self.assertAlmostEqual(bb["dynamics"]["f_rhpz_hz"], expected_bb_rhpz, places=6)

    def test_size_flyback_and_llc(self) -> None:
        fb = design_calc.size_flyback(vin_min=90.0, vin_max=264.0, vout=12.0, iout=3.0, fsw=100e3)
        self.assertGreater(fb["turns_ratio_np_over_ns"], 3.0)
        self.assertGreater(fb["magnetics"]["lm_h"], 100e-6)
        self.assertGreater(fb["stresses"]["v_ds_steady_max_v"], 300.0)
        self.assertGreater(fb["dynamics"]["f_rhpz_hz"], 0.0)

        llc = design_calc.size_llc(vin_nom=400.0, vin_min=360.0, vin_max=420.0, vout=12.0, iout=20.0, fr_hz=100e3, ln_ratio=5.0, qe=0.4)
        self.assertTrue(llc["gain_check"]["peak_gain_ok"])
        self.assertAlmostEqual(llc["turns_ratio_n"], 200.0 / 12.0, places=6)
        # Check f_r = 1 / (2*pi*sqrt(Lr*Cr))
        fr_check = 1.0 / (2.0 * math.pi * math.sqrt(llc["tank"]["lr_h"] * llc["tank"]["cr_f"]))
        self.assertAlmostEqual(fr_check, 100e3, places=3)

    def test_compensator_synthesis_type2_type3_ota_and_digital_pid(self) -> None:
        buck = design_calc.size_buck(vin=12.0, vout=1.2, iout=10.0, fsw=500e3, di_step=5.0, dv_step_max=50e-3)
        plant = buck["plant_spec"]

        # Type-III for Buck voltage-mode at 50 kHz
        c3 = design_calc.synthesize_compensator(plant, fc_hz=50e3, pm_target_deg=60.0, comp_type="type3")
        self.assertAlmostEqual(c3["plant_gain_db"] + c3["achieved_comp_gain_db"], 0.0, places=3)
        self.assertAlmostEqual(c3["achieved_pm_deg"], 60.0, places=2)
        for k, v in c3["components"].items():
            self.assertGreater(v, 0.0, f"Component {k} must be positive")

        # Type-II and OTA Type-II on first-order-like current-mode plant
        cm_plant = {"gain_db": -12.0, "phase_deg": -80.0}
        c2 = design_calc.synthesize_compensator(cm_plant, fc_hz=25e3, pm_target_deg=60.0, comp_type="type2")
        self.assertAlmostEqual(c2["achieved_comp_gain_db"], 12.0, places=3)
        self.assertAlmostEqual(c2["achieved_pm_deg"], 60.0, places=2)

        ota = design_calc.synthesize_compensator(cm_plant, fc_hz=25e3, pm_target_deg=60.0, comp_type="ota_type2", gm_ota=1e-3)
        self.assertAlmostEqual(ota["achieved_comp_gain_db"], 12.0, places=3)
        self.assertAlmostEqual(ota["achieved_pm_deg"], 60.0, places=2)

        # Digital PID with transport delay
        dpid = design_calc.synthesize_compensator(
            plant, fc_hz=30e3, pm_target_deg=55.0, comp_type="digital_pid", fs_hz=500e3, delay_s=1e-6,
        )
        self.assertEqual(len(dpid["b"]), 3)
        self.assertEqual(len(dpid["a"]), 3)
        self.assertAlmostEqual(dpid["delay_phase_loss_deg"], -360.0 * 30e3 * 1e-6, places=6)
        self.assertTrue(dpid["poles_stable"])
        self.assertAlmostEqual(dpid["plant_gain_db"] + dpid["achieved_comp_gain_db"], 0.0, places=2)
        self.assertAlmostEqual(dpid["achieved_pm_deg"], 55.0, places=1)
        # Also verify passing full sizing dict directly unwraps plant_spec automatically
        dpid_from_full = design_calc.synthesize_compensator(
            buck, fc_hz=30e3, pm_target_deg=55.0, comp_type="digital_pid", fs_hz=500e3, delay_s=1e-6,
        )
        self.assertAlmostEqual(dpid_from_full["plant_gain_db"], dpid["plant_gain_db"], places=6)
        self.assertEqual(dpid_from_full["b"], dpid["b"])

    def test_pcm_slope_acot_stability_and_verification_matrix(self) -> None:
        # D = 0.7 -> unstable with zero slope, stable with Se = 0.6 * Sf
        sf = 8.4 / 4.7e-6
        bad = design_calc.check_pcm_slope(vin=12.0, vout=8.4, l_h=4.7e-6, fsw=300e3, se_slope=0.0)
        self.assertFalse(bad["stable"])
        good = design_calc.check_pcm_slope(vin=12.0, vout=8.4, l_h=4.7e-6, fsw=300e3, se_slope=0.6 * sf)
        self.assertTrue(good["stable"])
        self.assertTrue(good["meets_half_sf_rule"])

        # ACOT stability
        acot_bad = design_calc.check_acot_stability(ton_s=500e-9, c_out=100e-6, esr_ohm=1e-3)
        self.assertFalse(acot_bad["stable"])
        acot_good = design_calc.check_acot_stability(ton_s=500e-9, c_out=100e-6, esr_ohm=5e-3)
        self.assertTrue(acot_good["stable"])
        acot_inj = design_calc.check_acot_stability(
            ton_s=500e-9, c_out=100e-6, esr_ohm=1e-3, r_inj=10e3, c_inj=10e-9, l_h=1e-6,
        )
        self.assertTrue(acot_inj["stable"])

        vm = design_calc.generate_verification_matrix({"vin_nom": 12.0, "vout": 1.2, "iout_max": 10.0, "fsw": 500e3})
        self.assertEqual(len(vm["pop_corners"]), 9)
        self.assertEqual(len(vm["ac_4port_matrix"]), 4)
        self.assertEqual(len(vm["load_step"]), 2)
        self.assertEqual(len(vm["line_step"]), 2)


class TestDeviceLookup(unittest.TestCase):
    def test_bilingual_reference_search(self) -> None:
        for query, expected_name in [
            ("电感", "ind"),
            ("比较器", "SIMPLIS_DIGI1_COMP_Y"),
            ("波特探针", "Bode_Probe2"),
            ("电流探针", "InlineCurrentProbe"),
            ("压控开关", "simplis_prim_vcswitch"),
        ]:
            res = device_lookup.find_devices(query)
            self.assertGreater(res["match_count"], 0, f"No matches for bilingual query {query!r}")
            names = [m["name"] for m in res["matches"]]
            self.assertIn(expected_name, names, f"Expected {expected_name} in {names} for query {query!r}")

    def test_official_840_sxslb_and_lb_model_interface(self) -> None:
        active = resolve_runtime()
        if not active.get("ready"):
            self.skipTest("SIMetrix/SIMPLIS 8.40 not installed on this host")

        # Official search highlighting DTF / SystemDesigner / Laplace
        dtf_res = device_lookup.find_devices("数字滤波器", official=True)
        self.assertGreater(dtf_res["match_count"], 0)
        self.assertTrue(
            any("simplis_discrete_time_filters" in m["library"].lower() for m in dtf_res["matches"]),
            f"Expected DTF library match: {[m['library'] for m in dtf_res['matches'][:5]]}",
        )

        sd_res = device_lookup.find_devices("ADC", official=True)
        self.assertTrue(any("SIMPLIS_SYSTEMDESIGNER" in m["library"] for m in sd_res["matches"]))

        # .lb model interface lookup (ports + vars:, never copying model bodies)
        m_sw = device_lookup.lookup_model_interface("SIMPLIS_VC_SWITCH", exact=True)
        self.assertTrue(m_sw["ok"])
        self.assertGreaterEqual(m_sw["match_count"], 1)
        hit = m_sw["matches"][0]
        self.assertEqual(hit["port_count"], 4)
        self.assertIn("RON", hit["vars"])
        self.assertIn("ROFF", hit["vars"])
        self.assertIn("THRESHOLD", hit["vars"])

        m_op = device_lookup.lookup_model_interface("PARAM_OPAMP", exact=True)
        self.assertTrue(m_op["ok"])
        self.assertGreaterEqual(m_op["match_count"], 1)
        self.assertIn("GBW", m_op["matches"][0]["vars"])


if __name__ == "__main__":
    unittest.main()
