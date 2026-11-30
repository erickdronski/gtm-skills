"""Tests for the finance primitives.

These are the numbers that end up in front of a CFO, so the expected values
here are hand-checked against closed-form results rather than snapshotted from
the implementation. A snapshot test would have happily locked in the off-by-one
discount error these tests exist to prevent.
"""

import unittest

from gtmkit import finance


class TestPresentValue(unittest.TestCase):
    def test_period_zero_is_undiscounted(self):
        self.assertEqual(finance.present_value(1000, 0.1, 0), 1000)

    def test_discounting_matches_closed_form(self):
        # 1000 / 1.1^3 = 751.3148...
        self.assertAlmostEqual(
            finance.present_value(1000, 0.1, 3), 751.3148009, places=6
        )

    def test_rejects_impossible_rate(self):
        with self.assertRaises(finance.InvalidCashFlows):
            finance.present_value(100, -1.0, 1)

    def test_rejects_negative_period(self):
        with self.assertRaises(finance.InvalidCashFlows):
            finance.present_value(100, 0.1, -1)


class TestNPV(unittest.TestCase):
    def test_known_value(self):
        # -1000 + 500/1.1 + 500/1.1^2 + 500/1.1^3
        #   = -1000 + 454.545455 + 413.223140 + 375.657400
        #   = 243.425995
        result = finance.npv(0.1, [-1000, 500, 500, 500])
        self.assertAlmostEqual(result, 243.4259955, places=6)

    def test_zero_rate_is_plain_sum(self):
        self.assertAlmostEqual(finance.npv(0.0, [-100, 60, 60]), 20.0)

    def test_textbook_convention_differs_from_excel(self):
        """Period 0 must not be discounted.

        If this test fails, every business case built on the library is
        overstating or understating by one period of discounting — the single
        most common error in circulated models.
        """
        flows = [-1000, 1100]
        # Textbook: -1000 + 1100/1.1 = 0
        self.assertAlmostEqual(finance.npv(0.1, flows), 0.0, places=9)

    def test_requires_two_periods(self):
        with self.assertRaises(finance.InvalidCashFlows):
            finance.npv(0.1, [100])

    def test_rejects_non_numeric(self):
        with self.assertRaises(finance.InvalidCashFlows):
            finance.npv(0.1, [-100, "500"])

    def test_rejects_booleans(self):
        with self.assertRaises(finance.InvalidCashFlows):
            finance.npv(0.1, [-100, True])


class TestIRR(unittest.TestCase):
    def test_irr_zeroes_the_npv(self):
        flows = [-1000, 400, 400, 400]
        rate = finance.irr(flows)
        self.assertIsNotNone(rate)
        self.assertAlmostEqual(finance.npv(rate, flows), 0.0, places=5)

    def test_known_simple_case(self):
        # -100 today, 110 in one period => exactly 10%.
        self.assertAlmostEqual(finance.irr([-100, 110]), 0.10, places=6)

    def test_ten_year_monthly_series(self):
        for monthly_rate in (0.01, -0.01):
            with self.subTest(monthly_rate=monthly_rate):
                flows = [-1000] + [0] * 119 + [1000 * (1 + monthly_rate) ** 120]
                result = finance.summarize(flows, 0.005, periods_per_year=12)
                self.assertAlmostEqual(result["irr_per_period"], monthly_rate, places=8)
                self.assertAlmostEqual(
                    result["irr_annual"], (1 + monthly_rate) ** 12 - 1, places=8
                )

    def test_amount_scale_and_zero_padding_do_not_change_the_rate(self):
        for scale in (1e-180, 1.0, 1e180):
            with self.subTest(scale=scale):
                flows = [0] * 120 + [-100 * scale, 110 * scale] + [0] * 120
                self.assertAlmostEqual(finance.irr(flows), 0.10, places=8)

    def test_all_positive_has_no_irr(self):
        self.assertIsNone(finance.irr([100, 100, 100]))

    def test_all_negative_has_no_irr(self):
        self.assertIsNone(finance.irr([-100, -100]))

    def test_returns_none_rather_than_diverging(self):
        # Far outside any bracketable range.
        self.assertIsNone(finance.irr([-1, 0.0000001]))

    def test_sign_changes_flags_ambiguity(self):
        self.assertEqual(finance.sign_changes([-100, 300, -250]), 2)
        self.assertEqual(finance.sign_changes([-100, 50, 50]), 1)

    def test_zeros_do_not_count_as_sign_changes(self):
        self.assertEqual(finance.sign_changes([-100, 0, 0, 200]), 1)


class TestPayback(unittest.TestCase):
    def test_interpolates_within_the_crossing_period(self):
        # -100, +50, +50 => cumulative -100, -50, 0 => pays back at exactly 2.
        self.assertAlmostEqual(finance.payback_period([-100, 50, 50]), 2.0)

    def test_fractional_payback(self):
        # -100, +40, +80 => cumulative -100, -60, +20.
        # Crossing inside period 2: 60/80 of the way => 1.75.
        self.assertAlmostEqual(finance.payback_period([-100, 40, 80]), 1.75)

    def test_never_pays_back_returns_none(self):
        self.assertIsNone(finance.payback_period([-100, 10, 10]))

    def test_discounted_payback_is_later_than_undiscounted(self):
        flows = [-1000, 400, 400, 400, 400]
        plain = finance.payback_period(flows)
        discounted = finance.discounted_payback_period(0.12, flows)
        self.assertIsNotNone(plain)
        self.assertIsNotNone(discounted)
        self.assertGreater(
            discounted,
            plain,
            "discounting must make payback later, never earlier",
        )

    def test_delayed_investment_never_recovers(self):
        for flows in ([0, -100, 60], [0, 0, -100], [30, -100, 20]):
            with self.subTest(flows=flows):
                self.assertIsNone(finance.payback_period(flows))
                self.assertIsNone(finance.discounted_payback_period(0.1, flows))

    def test_delayed_investment_recovers_from_the_actual_outlay(self):
        # At 10%, the PV of the outlay is 100/1.1; year two earns 200/1.1**2.
        self.assertEqual(finance.payback_period([0, -100, 200]), 1.5)
        self.assertAlmostEqual(
            finance.discounted_payback_period(0.1, [0, -100, 200]), 1.55
        )
        self.assertEqual(finance.payback_period([0, 0, -100, 100]), 3)
        self.assertIsNone(finance.discounted_payback_period(0.1, [0, -100, 100]))

    def test_no_funding_deficit_is_still_immediate(self):
        for flows in ([0, 0, 0], [0, 50], [100, -50]):
            with self.subTest(flows=flows):
                self.assertEqual(finance.payback_period(flows), 0)
                self.assertEqual(finance.discounted_payback_period(0.1, flows), 0)

    def test_immediate_payback(self):
        self.assertEqual(finance.payback_period([100, 50]), 0.0)

    def test_payback_counts_the_recovery_that_lasts(self):
        # A pilot, a year of benefit, then a phase-two outlay. The running
        # total is -50, 150, -250, -50, 150: it recovers at 0.25, falls back
        # below zero in year 2, and recovers for good 50/200 into year 4.
        flows = [-50, 200, -400, 200, 200]
        self.assertAlmostEqual(finance.payback_period(flows), 3.25)
        # Discounted at 10%: -50, 131.82, -198.76, -48.50, 88.10, so the
        # last deficit (48.50) is cleared 48.50 / 136.60 into year 4.
        pv = [v / 1.1**i for i, v in enumerate(flows)]
        last_deficit = -(pv[0] + pv[1] + pv[2] + pv[3])
        self.assertAlmostEqual(
            finance.discounted_payback_period(0.1, flows), 3 + last_deficit / pv[4]
        )
        self.assertAlmostEqual(finance.discounted_payback_period(0.1, flows), 3.355, 3)

    def test_a_recovery_lost_and_never_regained_is_no_payback(self):
        # The running total recovers in year 1 and ends at -50.
        flows = [-50, 200, -400, 100, 100]
        self.assertIsNone(finance.payback_period(flows))
        self.assertIsNone(finance.discounted_payback_period(0.1, flows))

    def test_relapse_reports_the_recovery_that_did_not_count(self):
        relapse = finance.payback_relapse([-50, 200, -400, 200, 200])
        self.assertAlmostEqual(relapse["recovered"], 0.25)
        self.assertEqual(relapse["below_zero_again"], 2)
        discounted = finance.payback_relapse([-50, 200, -400, 200, 200], 0.1)
        self.assertAlmostEqual(discounted["recovered"], 50 / (200 / 1.1))
        self.assertEqual(discounted["below_zero_again"], 2)
        for flows in ([-100, 50, 80], [0, -100, 200], [100, -150, 100]):
            with self.subTest(flows=flows):
                self.assertIsNone(finance.payback_relapse(flows))
                self.assertIsNone(finance.payback_relapse(flows, 0.1))


class TestBreakEvenValue(unittest.TestCase):
    """The net-flow form, which had no direct test."""

    def test_multiplier_is_cost_pv_over_benefit_pv(self):
        # PV of benefits at 10%: 500/1.1 + 500/1.21 + 500/1.331 = 1,243.43.
        flows = [-1000, 500, 500, 500]
        benefit_pv = sum(500 / 1.1**i for i in (1, 2, 3))
        multiplier = finance.break_even_value(0.1, flows)
        self.assertAlmostEqual(multiplier, 1000 / benefit_pv)
        scaled = [flows[0]] + [v * multiplier for v in flows[1:]]
        self.assertAlmostEqual(finance.npv(0.1, scaled), 0.0, places=6)

    def test_no_benefit_and_no_cost_edges(self):
        self.assertIsNone(finance.break_even_value(0.1, [-100, -50]))
        self.assertEqual(finance.break_even_value(0.1, [100, 50]), 0.0)
        with self.assertRaises(finance.InvalidCashFlows):
            finance.break_even_value(0.1, [-100, 50], period_weights=[1])


class TestBreakEven(unittest.TestCase):
    def test_multiplier_scales_benefits_to_zero_npv(self):
        benefits = [0, 500, 500, 500]
        costs = [1000, 0, 0, 0]
        multiplier = finance.break_even_multiplier(0.1, benefits, costs)
        self.assertIsNotNone(multiplier)
        scaled = [b * multiplier - c for b, c in zip(benefits, costs)]
        self.assertAlmostEqual(finance.npv(0.1, scaled), 0.0, places=6)

    def test_multiplier_below_one_means_slack(self):
        benefits = [0, 900, 900, 900]
        costs = [1000, 0, 0, 0]
        multiplier = finance.break_even_multiplier(0.1, benefits, costs)
        self.assertLess(multiplier, 1.0)

    def test_multiplier_above_one_means_no_margin(self):
        benefits = [0, 100, 100, 100]
        costs = [1000, 0, 0, 0]
        multiplier = finance.break_even_multiplier(0.1, benefits, costs)
        self.assertGreater(multiplier, 1.0)

    def test_no_benefits_returns_none(self):
        self.assertIsNone(finance.break_even_multiplier(0.1, [0, 0], [100, 0]))

    def test_no_costs_breaks_even_immediately(self):
        self.assertEqual(finance.break_even_multiplier(0.1, [0, 100], [0, 0]), 0.0)


class TestRates(unittest.TestCase):
    def test_monthly_compounds_not_adds(self):
        # 1% monthly is 12.6825% annually, not 12%.
        self.assertAlmostEqual(
            finance.annualized_rate(0.01, 12), 0.1268250301, places=8
        )

    def test_round_trip(self):
        annual = 0.15
        monthly = finance.periodic_rate(annual, 12)
        self.assertAlmostEqual(finance.annualized_rate(monthly, 12), annual, places=10)

    def test_rejects_zero_periods(self):
        with self.assertRaises(finance.InvalidCashFlows):
            finance.annualized_rate(0.01, 0)


class TestSummarize(unittest.TestCase):
    def setUp(self):
        self.benefits = [0, 400, 600, 600]
        self.costs = [500, 100, 100, 100]
        self.net = [b - c for b, c in zip(self.benefits, self.costs)]

    def test_gross_flows_beat_inferring_from_net(self):
        """A year with both benefit and cost must not net to 'benefit'."""
        with_gross = finance.summarize(
            self.net, 0.1, benefit_flows=self.benefits, cost_flows=self.costs
        )
        without = finance.summarize(self.net, 0.1)
        self.assertEqual(with_gross["total_benefit"], 1600)
        self.assertEqual(with_gross["total_investment"], 800)
        # The inferred version undercounts both sides.
        self.assertLess(without["total_benefit"], with_gross["total_benefit"])

    def test_reports_nulls_rather_than_fabricating(self):
        result = finance.summarize([100, 100], 0.1)
        self.assertIsNone(result["irr_per_period"])
        self.assertIsNone(result["irr_annual"])

    def test_flags_ambiguous_irr(self):
        result = finance.summarize([-100, 300, -250], 0.1)
        self.assertTrue(result["irr_is_ambiguous"])

    def test_all_keys_present(self):
        result = finance.summarize(self.net, 0.1)
        for key in (
            "npv",
            "irr_annual",
            "roi",
            "payback_periods",
            "discounted_payback_periods",
            "payback_relapse",
            "discounted_payback_relapse",
            "break_even_benefit_multiplier",
            "total_investment",
            "total_benefit",
        ):
            self.assertIn(key, result)


class TestOneRoiDefinition(unittest.TestCase):
    """roi() and summarize()["roi"] are one definition.

    roi() took only net flows and inferred the totals from each period's sign,
    while summarize() used the gross totals when it had them, so the same case
    had two ROIs: a year with 200 of benefit and 190 of cost counts as 10 of
    benefit and no cost when only its net flow is known.
    """

    benefits = (0.0, 200.0, 200.0)
    costs = (100.0, 190.0, 0.0)
    net = (-100.0, 10.0, 200.0)

    def test_gross_totals_when_given(self):
        # (400 - 290) / 290: every unit of benefit and cost counted.
        self.assertAlmostEqual(
            finance.roi(self.net, benefit_flows=self.benefits, cost_flows=self.costs),
            110 / 290,
        )

    def test_net_flows_alone_infer_the_totals_from_their_signs(self):
        # (210 - 100) / 100: year 1's 190 of cost is invisible in its net 10.
        self.assertAlmostEqual(finance.roi(self.net), 1.1)

    def test_summarize_reports_the_same_roi(self):
        gross = {"benefit_flows": self.benefits, "cost_flows": self.costs}
        for kwargs in ({}, gross):
            with self.subTest(gross=bool(kwargs)):
                self.assertEqual(
                    finance.summarize(self.net, 0.1, **kwargs)["roi"],
                    finance.roi(self.net, **kwargs),
                )

    def test_no_investment_has_no_roi(self):
        self.assertIsNone(finance.roi([0.0, 10.0]))
        self.assertIsNone(
            finance.roi([0.0, 10.0], benefit_flows=[0.0, 10.0], cost_flows=[0.0, 0.0])
        )
        # Credits larger than the costs leave nothing to divide by either.
        self.assertIsNone(
            finance.roi([5.0, 10.0], benefit_flows=[0.0, 10.0], cost_flows=[-5.0, 0.0])
        )
        self.assertIsNone(
            finance.summarize(
                [5.0, 10.0], 0.1, benefit_flows=[0.0, 10.0], cost_flows=[-5.0, 0.0]
            )["roi"]
        )

    def test_gross_flows_must_be_finite(self):
        with self.assertRaises(finance.InvalidCashFlows):
            finance.roi(
                self.net, benefit_flows=[0, float("nan"), 0], cost_flows=self.costs
            )


class TestTotalsAreTheSameOnEveryPython(unittest.TestCase):
    """From Python 3.12 the built-in sum() adds floats with compensated
    summation, so totals differed in their last bits between 3.9-3.11 and
    3.12+, and one on a rounding boundary printed as $619.4k on one and
    $619.5k on the other. Totals are exactly rounded (math.fsum) instead."""

    # Four cost years in cents that add up to exactly 619,450.00.
    CENTS = (69151.48, 166414.54, 318846.41, 65037.57)

    def test_npv_and_totals_are_exactly_rounded(self):
        self.assertEqual(finance.npv(0.0, self.CENTS), 619450.0)
        benefits = [0.0, 400000.0, 400000.0, 400000.0]
        summary = finance.summarize(
            [b - c for b, c in zip(benefits, self.CENTS)],
            0.0,
            benefit_flows=benefits,
            cost_flows=self.CENTS,
        )
        self.assertEqual(summary["total_investment"], 619450.0)
        self.assertEqual(summary["net_cash"], 1200000.0 - 619450.0)
        self.assertEqual(finance.roi([*(-v for v in self.CENTS), 619450.0]), 0.0)


class TestFiniteFinance(unittest.TestCase):
    def test_cash_flows_and_discount_rates_must_be_finite(self):
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(value=value):
                with self.assertRaises(finance.InvalidCashFlows):
                    finance.npv(0.1, [-100, value])
                with self.assertRaises(finance.InvalidCashFlows):
                    finance.npv(value, [-100, 110])
                with self.assertRaises(finance.InvalidCashFlows):
                    finance.present_value(value, 0.1, 1)

    def test_irr_preserves_roots_at_bracket_endpoints(self):
        self.assertEqual(finance.irr([-100, 100], low=0, high=1), 0)
        self.assertEqual(finance.irr([-100, 200], low=0, high=1), 1)


if __name__ == "__main__":
    unittest.main()
