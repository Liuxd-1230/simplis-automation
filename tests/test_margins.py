"""Synthetic margin regressions. No proprietary simulator vectors or live runs."""

import cmath
from contextlib import redirect_stdout
import io
import json
import math
from pathlib import Path
import tempfile
import unittest

from simplis_v4.cli import main
from simplis_v4.measurements import _compute_bode_from_points, analyze_bode
from simplis_v4.stability import bode_eval, compare_stability_tracks


def polar(db, degrees):
    return cmath.rect(10 ** (db / 20), math.radians(degrees))


def measured(db, phase):
    return _compute_bode_from_points(
        [10.0 ** i for i in range(len(db))],
        [polar(m, p) for m, p in zip(db, phase)],
    )


class MarginTests(unittest.TestCase):
    def test_synthetic_show_acot_branch_cut_and_signed_gm(self):
        # Synthetic brackets chosen for known log-interpolated roots, NOT a simulation.
        points = [(1000, 37.67, 179.95), (1096, 37.67, -179.994),
                  (96240, 6, -105.22), (384960, -6, -115.22)]
        with tempfile.TemporaryDirectory() as td:
            num = Path(td) / "num.txt"
            den = Path(td) / "den.txt"
            with num.open("w") as n, den.open("w") as d:
                n.write("freq\tfb_div\n")
                d.write("freq\tfb\n")
                for f, db, phase in points:
                    z = -polar(db, phase)
                    n.write(f"{f}\t({z.real} ,{z.imag} )\n")
                    d.write(f"{f}\t(1,0)\n")
            data = analyze_bode((num, den), negate=True)
            self.assertAlmostEqual(data["fc_hz"], 192480, places=6)
            self.assertAlmostEqual(data["f_gm_hz"], 1000 * 1.096 ** (.05 / .056))
            self.assertAlmostEqual(data["gm_db"], -37.67)
            self.assertAlmostEqual(data["pm_deg"], 69.78)
            cross = data["gain_crossings"][0]
            self.assertAlmostEqual(cross["phase_deg"], 249.78)
            self.assertAlmostEqual(cross["phase_wrapped_deg"], -110.22)
            self.assertEqual(cross["direction"], "falling")
            self.assertIn("nonpositive_gm", data["margin_warnings"])
            self.assertFalse(data["stability_assessed"])
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["bode", str(num), "--den-file", str(den),
                                       "--negate", "--summary"]), 0)
            short = json.loads(out.getvalue())
            self.assertNotIn("points", short)
            self.assertEqual(short["transfer"], "-fb_div/fb")
            self.assertEqual(short["pm_deg"], data["pm_deg"])
            self.assertEqual(short["gm_db"], data["gm_db"])
            self.assertEqual(short["phase_crossing_count"], 1)

    def test_lag_beyond_180_not_a_positive_margin(self):
        data = measured([1, -1], [-190, -210])
        self.assertAlmostEqual(data["pm_deg"], -20)
        self.assertIn("nonpositive_pm", data["margin_warnings"])
        self.assertIsNone(data["gm_db"])

    def test_analytic_bisection_and_sampled_results_agree_across_wrap(self):
        def loop(f):
            x = math.log10(f)
            return polar(20 - 20 * x, 175 + 50 * x)
        theory = bode_eval(loop, [1, 100])
        self.assertAlmostEqual(theory["pm_deg"], 45, places=5)
        self.assertAlmostEqual(theory["gm_db"], -18, places=5)
        self.assertAlmostEqual(theory["gm_freq_hz"], 10 ** .1, places=5)
        self.assertAlmostEqual(theory["gain_crossings"][0]["phase_unwrapped_deg"], 225)

    def test_mixed_legacy_comparison_never_emits_spurious_360_delta(self):
        data = measured([1, -1, -2], [-110, -120, -130])
        old = dict(data, pm_deg=data["pm_deg"] + 360)
        del old["pm_convention"]
        pair = compare_stability_tracks(data, old)["comparisons"]["theory_vs_pop_ac"]
        self.assertIsNone(pair["delta_pm_deg"])
        self.assertIn("legacy", pair["pm_comparison"])
        self.assertAlmostEqual(pair["rms_phase_deg"], 0)
        pair = compare_stability_tracks(data, data)["comparisons"]["theory_vs_pop_ac"]
        self.assertAlmostEqual(pair["delta_pm_deg"], 0)
        self.assertIsNone(bode_eval(lambda f: 1j, [1.0])["fc_hz"])

    def test_all_crossings_and_highest_falling_primary(self):
        data = measured([5, -5, 5, -5, 5], [-170, -190, -160, -170, -175])
        self.assertEqual([p["direction"] for p in data["gain_crossings"]],
                         ["falling", "rising", "falling", "rising"])
        self.assertEqual(len(data["phase_crossings"]), 2)
        self.assertAlmostEqual(data["fc_hz"], 10 ** 2.5)
        self.assertAlmostEqual(data["pm_deg"], 15)
        self.assertAlmostEqual(data["worst_falling_pm_deg"], 0)
        self.assertAlmostEqual(data["worst_falling_fc_hz"], 10 ** .5)
        self.assertAlmostEqual(data["gm_db"], 0)
        self.assertIn("multiple_unity_crossings", data["margin_warnings"])

    def test_exact_crossings_once_including_edges_and_multiple_turns(self):
        data = measured([-4, 0, 6, 2, -4], [-180, -260, -360, -450, -540])
        self.assertEqual(len(data["gain_crossings"]), 2)
        self.assertEqual(len(data["phase_crossings"]), 2)
        self.assertAlmostEqual(data["phase_crossings"][1]["freq_hz"], 1e4)
        for sign in (-1, 1):
            sampled = measured([2, 0, -2], [sign * p for p in (170, 180, 190)])
            self.assertEqual(len(sampled["phase_crossings"]), 1)
            self.assertEqual(len(sampled["gain_crossings"]), 1)
            self.assertAlmostEqual(sampled["pm_deg"], 0)
            self.assertAlmostEqual(sampled["gm_db"], 0)

    def test_plateau_and_touch_are_not_unqualified_falling_crossings(self):
        flat = measured([3, 0, 0, -3], [-180, -180, -180, -180])
        self.assertIn("unity_plateau", flat["margin_warnings"])
        self.assertIsNone(flat["fc_hz"])
        self.assertAlmostEqual(flat["gm_db"], -3)
        touch = measured([3, 0, 3], [-100, -110, -120])
        self.assertEqual(touch["gain_crossings"][0]["direction"], "touch")
        self.assertIsNone(touch["fc_hz"])

    def test_unbracketed_band_edges_are_contacts_not_crossovers(self):
        for db in ([0, -6], [6, 0]):
            data = measured(db, [-90, -100])
            self.assertEqual(data["gain_crossings"][0]["direction"], "edge")
            self.assertEqual(data["unity_crossing_count"], 0)
            self.assertIsNone(data["pm_deg"])
            self.assertIsNone(data["fc_hz"])

    def test_negative_axis_contacts_and_single_tone(self):
        for phases, direction in (([-170, -180, -190], "falling"),
                                  ([-170, -180, -170], "touch"),
                                  ([-170, -180, -180, -190], "plateau"),
                                  ([-180, -170], "edge")):
            data = measured([3] * len(phases), phases)
            self.assertEqual(len(data["phase_crossings"]), 1)
            self.assertEqual(data["phase_crossings"][0]["direction"], direction)
        single = bode_eval(lambda f: -1, [100])
        for key in ("pm_deg", "gm_db", "fc_hz", "gm_freq_hz"):
            self.assertIsNone(single[key])

    def test_no_crossings_and_undersampling(self):
        data = measured([1, 2], [-10, -160])
        for key in ("pm_deg", "gm_db", "fc_hz", "f_gm_hz"):
            self.assertIsNone(data[key])
        self.assertIn("large_phase_step", data["margin_warnings"])
        self.assertIn("no_unity_crossing", data["margin_warnings"])
        self.assertIn("no_phase_crossing", data["margin_warnings"])
        with self.assertRaisesRegex(ValueError, "180"):
            measured([1, -1], [0, 180])

    def test_invalid_samples_do_not_bridge_missing_data(self):
        for bad in [0j, complex(float("nan")), complex(float("inf"))]:
            with self.assertRaises(ValueError):
                _compute_bode_from_points([1, 2, 3], [2j, bad, .5j])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "bad.txt"
            for text in ("freq a\n1 (2,0)\n2\n3 (.5,0)\n", "time a\n1 (2,0)\n3 (.5,0)\n"):
                path.write_text(text)
                with self.assertRaises(ValueError):
                    analyze_bode(path)
            path.write_text("freq a\n1 (2,0)\n3 (0,0)\n")
            with self.assertRaisesRegex(ValueError, "denominator"):
                analyze_bode((path, path))


if __name__ == "__main__":
    unittest.main()
