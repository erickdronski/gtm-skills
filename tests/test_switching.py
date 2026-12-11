"""Known roots, discontinuities and reporting boundaries for NPV thresholds."""

import json
import math
import random
import unittest

from gtmkit.valuecase import load_spec, validate_spec
from tests.test_valuecase import EXAMPLE, one_year_spec


def spec(formula, low=0.0, high=1.0, base=0.5, cost=100):
    raw = one_year_spec(cost)
    raw["drivers"][0].update(
        formula=formula,
        inputs={
            "x": {
                "confidence": "assumption",
                "source": "Illustrative bounds from the pilot",
                "value": base,
                "low": low,
                "high": high,
            }
        },
    )
    return raw


def solve(raw):
    case = validate_spec(raw)
    (row,) = case.sensitivity()
    result = row["break_even"]
    for value in result["values"]:
        assert row["low"] <= value <= row["high"]
        residual = case.npv_with({row["driver_id"]: {row["input"]: value}})
        assert abs(residual) <= 1e-7, residual
    return result


class TestSwitchingValues(unittest.TestCase):
    def test_northwind_threshold_in_all_outputs(self):
        case = load_spec(EXAMPLE)
        threshold = case.to_dict()["sensitivity"][0]["break_even"]
        self.assertEqual(threshold["status"], "single")
        self.assertEqual(threshold["positive_when"], "above")
        (rate,) = threshold["values"]
        # Independently discounted three-year cost and benefit schedules.
        self.assertAlmostEqual(rate, 0.13273268, places=8)
        self.assertAlmostEqual(
            case.npv_with({"deflection": {"deflection_rate": rate}}), 0
        )
        for output in (case.to_markdown(), case.to_html()):
            self.assertIn("13.27%", output)
            self.assertIn("Positive above 13.27%", output)

    def test_northwind_threshold_moves_with_retained_ticket_time(self):
        with open(EXAMPLE, encoding="utf-8") as stream:
            raw = json.load(stream)
        for minutes, expected in ((0.8, 0.17436917), (2.6, None)):
            raw["drivers"][1]["inputs"]["minutes_saved"]["value"] = minutes
            model = validate_spec(raw).to_dict()
            result = next(
                r["break_even"]
                for r in model["sensitivity"]
                if r["input"] == "deflection_rate"
            )
            if expected is None:
                # The extrapolated root of 9.63% is outside the declared range.
                self.assertEqual(result["status"], "none")
                self.assertEqual(result["values"], [])
                self.assertEqual(result["positive_when"], "throughout")
            else:
                self.assertAlmostEqual(result["values"][0], expected, places=8)

    def test_includes_ramp_realization_discount_and_period_zero(self):
        raw = spec("1000*x", cost=100)
        raw["drivers"][0].update(ramp=[0.5], realization=0.5)
        raw["discount_rate_annual"] = 0.25
        self.assertEqual(solve(raw)["values"], [0.5])

    def test_inverse_driver_needs_a_ceiling(self):
        raw = spec("400*(1-x)")
        self.assertEqual(solve(raw)["positive_when"], "below")
        self.assertIn("Positive below 0.75", validate_spec(raw).to_html())

    def test_independent_inputs_with_the_same_name(self):
        raw = spec("200*x", cost=200)
        raw["drivers"].append(dict(raw["drivers"][0], id="d2", formula="400*x"))
        by_driver = {
            row["driver_id"]: row["break_even"]["values"]
            for row in validate_spec(raw).sensitivity()
        }
        self.assertEqual(by_driver, {"d1": [0.0], "d2": [0.25]})

    def test_aliases_of_one_input_in_one_driver_move_together(self):
        raw = spec("500*x*(1-y)")
        driver = raw["drivers"][0]
        raw["shared_inputs"] = {"share": driver["inputs"]["x"]}
        driver["inputs"] = {"x": {"ref": "share"}, "y": {"ref": "share"}}
        roots = solve(raw)["values"]
        self.assertEqual(len(roots), 2)
        for value, expected in zip(
            roots, [(1 - math.sqrt(0.2)) / 2, (1 + math.sqrt(0.2)) / 2]
        ):
            self.assertAlmostEqual(value, expected)

    def test_two_roots_profit_only_in_the_middle(self):
        raw = spec("4000*x*(1-x)", cost=900)
        result = solve(raw)
        self.assertEqual(
            (result["status"], result["positive_when"]), ("multiple", "between")
        )
        for actual, want in zip(
            result["values"], [(1 - math.sqrt(0.1)) / 2, (1 + math.sqrt(0.1)) / 2]
        ):
            self.assertAlmostEqual(actual, want)
        for output in [validate_spec(raw).to_html(), validate_spec(raw).to_markdown()]:
            self.assertIn("Positive between 0.341886 and 0.658114", output)

    def test_interior_loss_despite_positive_base_and_endpoints(self):
        raw = spec("99 + 100*(x-0.3)**2")
        case = validate_spec(raw)
        result = solve(raw)
        self.assertEqual(result["positive_when"], "outside")
        for actual, want in zip(result["values"], [0.2, 0.4]):
            self.assertAlmostEqual(actual, want)
        self.assertGreater(case.npv_with(), 0)
        self.assertTrue(case.sensitivity()[0]["flips_decision"])
        self.assertAlmostEqual(case.sensitivity()[0]["swing"], 49)
        floor = case.floor_case()
        self.assertAlmostEqual(floor["npv"], -1)
        self.assertAlmostEqual(case.npv_with(floor["overrides"]), -1)
        self.assertIn("turning point", floor["scenario"])

    def test_touch_does_not_imply_a_sign_change(self):
        for sign, where in [("+", "except"), ("-", "never")]:
            result = solve(spec(f"100 {sign} 128*(x-0.5)**2"))
            self.assertEqual(result["status"], "touch")
            self.assertEqual(result["values"], [0.5])
            self.assertEqual(result["positive_when"], where)

    def test_zero_at_both_endpoints(self):
        for sign, where in [("+", "between"), ("-", "never")]:
            result = solve(spec(f"100 {sign} 100*x*(1-x)"))
            self.assertEqual(result["values"], [0, 1])
            self.assertEqual(result["positive_when"], where)

    def test_zero_at_one_bound_never_extrapolates(self):
        for formula, expected, where in [
            ("100*x", 1, "never"),
            ("100+x", 0, "above"),
            ("101-x", 1, "below"),
        ]:
            result = solve(spec(formula))
            self.assertEqual(result["values"], [expected])
            self.assertEqual(result["positive_when"], where)

    def test_flat_results_distinguish_every_value_from_no_value(self):
        for fixed, status, where in [
            (100, "all", "never"),
            (101, "none", "throughout"),
            (99, "none", "never"),
        ]:
            result = solve(spec(f"{fixed}+x-x"))
            self.assertEqual(
                (result["status"], result["positive_when"]), (status, where)
            )
            self.assertEqual(result["values"], [])

    def test_zero_width_range(self):
        self.assertEqual(solve(spec("200*x", 0.5, 0.5))["status"], "fixed")
        self.assertEqual(solve(spec("100*x", 0.5, 0.5))["values"], [])

    def test_variable_denominators_steps_and_higher_powers_are_unresolved(self):
        for formula in [
            "200 if x>0.4 else 50",
            "100+1/(x-0.4)",
            "50+100*floor(x+0.6)",
            "200*x**3",
            "200*sqrt(x)",
            "500*abs(x-0.2)",
        ]:
            with self.subTest(formula=formula):
                raw = spec(formula)
                result = solve(raw)
                self.assertEqual(result["status"], "unresolved")
                self.assertEqual(result["reason"], "unsupported_formula")
                self.assertEqual(result["values"], [])
                self.assertIsNone(result["positive_when"])
                self.assertIn("Unresolved", validate_spec(raw).to_html())

    def test_non_polynomial_constant_factor_is_safe(self):
        raw = spec("x*sqrt(40000)")
        self.assertEqual(solve(raw)["values"], [0.5])

    def test_no_float_available_between_bounds(self):
        high = math.nextafter(1, 2)
        result = solve(spec("(x-1)*1e18", low=1, high=high, base=1))
        self.assertEqual(result["reason"], "precision")
        self.assertEqual(result["values"], [])

    def test_seeded_pairs_of_known_roots(self):
        rng = random.Random(1412)
        for _ in range(40):
            left, right = sorted(rng.sample(range(1, 100), 2))
            raw = spec(f"100+(x-{left})*(x-{right})", 0, 100, base=50)
            result = solve(raw)
            self.assertEqual(result["status"], "multiple")
            for actual, expected in zip(result["values"], [left, right]):
                self.assertAlmostEqual(actual, expected)

    def test_roundoff_that_conceals_a_loss_is_unresolved(self):
        result = solve(spec("1e16+x-1e16-x", low=0, base=1, high=2, cost=0))
        self.assertEqual(result["reason"], "precision")
        self.assertIsNone(result["positive_when"])

    def test_tiny_quadratic_root_does_not_use_a_poor_approximation(self):
        result = solve(spec("x**2", cost=1e-300))
        self.assertEqual(result["reason"], "precision")
        self.assertEqual(result["values"], [])

    def test_readme_scenarios_match_the_original_cash_flows(self):
        case = load_spec(EXAMPLE)
        for minutes, low, high in (
            (1.8, -6081.57, 16173.35),
            (0.8, -103722.85, -80345.61),
        ):
            for rate, want in ((0.13, low), (0.14, high)):
                got = case.npv_with(
                    {
                        "deflection": {"deflection_rate": rate},
                        "handle_time": {"minutes_saved": minutes},
                    }
                )
                self.assertAlmostEqual(got, want, places=2)
