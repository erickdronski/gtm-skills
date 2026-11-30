"""Tests for the funnel, sizing, pricing, scoring, and formatting modules."""

import os
import unittest

from gtmkit import fmt
from gtmkit.funnel import FunnelError, Stage, parse_stage, plan, to_markdown
from gtmkit.pricing import PricingError, analyze, parse_responses
from gtmkit.scoring import Rubric, RubricError, score_all, score_record
from gtmkit.sizing import SizingError, size

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# --------------------------------------------------------------------------
# Funnel
# --------------------------------------------------------------------------


class TestFunnel(unittest.TestCase):
    def stages(self):
        return [parse_stage("visit:0.1"), parse_stage("opp:0.25")]

    def test_deals_needed_is_target_over_acv(self):
        result = plan(1_000_000, 50_000, self.stages())
        self.assertAlmostEqual(result["deals_needed"], 20.0)

    def test_deals_are_whole_and_rounded_up(self):
        # 100 / 45,000 printed "0 deals must close"; 210,000 / 9,000 printed
        # 23, which lands $207k of a $210k target.
        tiny = plan(100, 45_000, [parse_stage("a:0.5")])
        self.assertEqual(tiny["deals_needed"], 1)
        self.assertAlmostEqual(tiny["deals_needed_exact"], 100 / 45_000)
        self.assertIn("1 deal must close (0.0022 at this ACV", to_markdown(tiny))
        short = plan(210_000, 9_000, [parse_stage("opp:0.25")])
        self.assertEqual(short["deals_needed"], 24)
        self.assertIn("24 deals must close (23.3 at this ACV", to_markdown(short))
        # Float noise does not add a deal: 0.3 / 0.1 is 2.9999999999999996.
        self.assertEqual(plan(0.3, 0.1, [parse_stage("a:0.5")])["deals_needed"], 3)

    def test_the_table_multiplies_out_including_the_win_step(self):
        stages = [parse_stage(s) for s in ("contact:0.03", "trial:0.4", "demo:0.5")]
        result = plan(215_500, 9_000, stages, win_rate=0.45)
        volumes = [s["required_volume"] for s in result["stages"]]
        rates = [s["rate_to_next"] for s in result["stages"]]
        chain = [*volumes, result["at_close_volume"]]
        for i, rate in enumerate(rates):
            self.assertAlmostEqual(chain[i] * rate, chain[i + 1])
        self.assertAlmostEqual(result["at_close_volume"] * 0.45, result["deals_needed"])
        brief = to_markdown(result)
        # 24 / 0.45 = 53.3 at close and 106.7 demos, shown rounded up.
        self.assertIn("| demo       | 107             | 50%          |", brief)
        self.assertIn("| at close   | 54              | 45% win rate |", brief)
        self.assertIn("| closed-won | 24              | —            |", brief)
        self.assertNotIn("at close", to_markdown(plan(215_500, 9_000, stages)))

    def test_volumes_chain_backwards_correctly(self):
        result = plan(1_000_000, 50_000, self.stages())
        stages = {s["name"]: s["required_volume"] for s in result["stages"]}
        # 20 deals / 0.25 = 80 opps; 80 / 0.1 = 800 visits.
        self.assertAlmostEqual(stages["opp"], 80.0)
        self.assertAlmostEqual(stages["visit"], 800.0)

    def test_end_to_end_conversion_is_the_product(self):
        result = plan(1_000_000, 50_000, self.stages())
        self.assertAlmostEqual(result["end_to_end_conversion"], 0.025)

    def test_win_rate_increases_required_volume(self):
        without = plan(1_000_000, 50_000, self.stages())
        with_win = plan(1_000_000, 50_000, self.stages(), win_rate=0.5)
        self.assertAlmostEqual(
            with_win["top_of_funnel_volume"],
            without["top_of_funnel_volume"] * 2,
        )

    def test_spend_and_cac(self):
        result = plan(
            1_000_000, 50_000, self.stages(), cost_per_unit=5, cost_stage="visit"
        )
        self.assertAlmostEqual(result["spend"], 4000.0)
        self.assertAlmostEqual(result["cac"], 200.0)

    def test_audience_ceiling_flags_infeasible_plans(self):
        result = plan(1_000_000, 50_000, self.stages(), audience_ceiling=100)
        self.assertFalse(result["feasible"])
        self.assertIn("not reachable", result["ceiling_note"].lower())

    def test_feasible_plan_has_no_ceiling_note(self):
        result = plan(1_000_000, 50_000, self.stages(), audience_ceiling=10_000)
        self.assertTrue(result["feasible"])
        self.assertIsNone(result["ceiling_note"])

    def test_missing_ceiling_is_unknown_and_zero_ceiling_is_unreachable(self):
        unknown = plan(10000, 1000, [parse_stage("lead:0.5")])
        empty = plan(10000, 1000, [parse_stage("lead:0.5")], audience_ceiling=0)
        self.assertIsNone(unknown["feasible"])
        self.assertIn("unverified", to_markdown(unknown))
        self.assertIs(empty["feasible"], False)
        self.assertEqual(empty["top_of_funnel_volume"], 20)
        self.assertIn("audience is zero", to_markdown(empty))

    def test_exact_ceiling_fits_in_library_report(self):
        result = plan(10000, 1000, [parse_stage("lead:0.5")], audience_ceiling=20)
        self.assertIs(result["feasible"], True)
        self.assertEqual(result["audience_ceiling"], 20)
        self.assertIn("fits within", to_markdown(result))

    def test_zero_cost_has_a_named_stage_and_zero_spend(self):
        result = plan(10000, 1000, [parse_stage("lead:0.5")], cost_per_unit=0)
        self.assertEqual(result["cost_stage"], "lead")
        self.assertEqual(result["cost_stage_volume"], 20)
        self.assertEqual(result["spend"], 0)
        self.assertEqual(result["cac"], 0)

    def test_invalid_cost_and_audience_are_rejected(self):
        for field in ("cost_per_unit", "audience_ceiling"):
            for invalid in (-2, float("nan"), float("inf"), float("-inf")):
                case = self.subTest(field=field, invalid=invalid)
                with case, self.assertRaisesRegex(FunnelError, field):
                    plan(10000, 1000, self.stages(), **{field: invalid})

    def test_nonfinite_revenue_and_acv_are_rejected(self):
        for invalid in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(FunnelError, "acv"):
                    plan(10000, invalid, self.stages())
                with self.assertRaisesRegex(FunnelError, "target_revenue"):
                    plan(invalid, 1000, self.stages())

    def test_library_stage_rates_follow_the_same_rules_as_cli_rates(self):
        for rate in (0, -1, 1.1, float("inf"), float("nan")):
            with self.subTest(rate=rate), self.assertRaisesRegex(FunnelError, "lead"):
                plan(10000, 1000, [Stage("lead", rate)])

    def test_unrepresentable_volume_and_cost_raise_funnel_error(self):
        for revenue, acv, rate, cost in (
            (1e-300, 1e300, 1, None),
            (1e300, 1, 1e-300, None),
            (1e300, 1, 1, 1e300),
        ):
            case = self.subTest(revenue=revenue, acv=acv, rate=rate, cost=cost)
            with case, self.assertRaisesRegex(FunnelError, "numeric range"):
                plan(revenue, acv, [Stage("lead", rate)], cost_per_unit=cost)

    def test_rejects_percentage_style_rate(self):
        with self.assertRaises(FunnelError) as ctx:
            parse_stage("mql:25")
        self.assertIn("0.25", str(ctx.exception))

    def test_rejects_malformed_stage(self):
        with self.assertRaises(FunnelError):
            parse_stage("mql")

    def test_rejects_unknown_cost_stage(self):
        with self.assertRaises(FunnelError):
            plan(
                1_000_000,
                50_000,
                self.stages(),
                cost_per_unit=1,
                cost_stage="nope",
            )

    def test_rejects_duplicate_stage_names(self):
        stages = [parse_stage("a:0.5"), parse_stage("a:0.1")]
        with self.assertRaises(FunnelError) as ctx:
            plan(10000, 1000, stages, cost_per_unit=1, cost_stage="a")
        self.assertIn("stage 'a' appears more than once", str(ctx.exception))

    def test_rejects_a_cost_stage_without_a_cost(self):
        with self.assertRaises(FunnelError) as ctx:
            plan(10000, 1000, self.stages(), cost_stage="visit")
        self.assertIn("without a cost", str(ctx.exception))

    def test_rejects_zero_acv(self):
        with self.assertRaises(FunnelError):
            plan(1_000_000, 0, self.stages())

    def test_rejects_empty_funnel(self):
        with self.assertRaises(FunnelError):
            plan(1_000_000, 50_000, [])


# --------------------------------------------------------------------------
# Sizing
# --------------------------------------------------------------------------


def sizing_spec(**overrides):
    spec = {
        "name": "Test market",
        "currency": "USD",
        "bottom_up": {
            "units": {
                "value": 1000,
                "confidence": "fact",
                "source": "Crunchbase export dated 2026-07-01",
            },
            "attach_rate": {
                "value": 0.5,
                "confidence": "assumption",
                "source": "Between 30% and 70% based on two comparable rollouts",
                "low": 0.3,
                "high": 0.7,
            },
            "annual_price": {
                "value": 100,
                "confidence": "fact",
                "source": "Published list price on the 2026 pricing page",
            },
        },
        "top_down": {
            "market_total": {
                "value": 1_000_000,
                "confidence": "fact",
                "source": "Vendor S-1 filing, market section, dated 2026-03-14",
            },
            "share": {
                "value": 0.05,
                "confidence": "assumption",
                "source": "Anchored on the 3-8% an adjacent category held",
                "low": 0.03,
                "high": 0.08,
            },
        },
        "sam_share": 0.5,
        "som_share": 0.1,
    }
    spec.update(overrides)
    return spec


class TestSizing(unittest.TestCase):
    def test_bottom_up_multiplies_through(self):
        result = size(sizing_spec())
        self.assertAlmostEqual(result["bottom_up"]["tam"], 50_000.0)

    def test_top_down_multiplies_through(self):
        result = size(sizing_spec())
        self.assertAlmostEqual(result["top_down"]["tam"], 50_000.0)

    def test_identical_methods_agree(self):
        result = size(sizing_spec())
        self.assertTrue(result["reconciliation"]["agrees"])
        self.assertAlmostEqual(result["reconciliation"]["ratio"], 1.0)

    def test_the_recommended_range_is_where_the_stated_ranges_overlap(self):
        # Bottom-up spans 1,000 x 0.3-0.7 x 100 = 30k-70k; top-down spans
        # 1M x 0.03-0.08 = 30k-80k. The advice used to be the span between
        # the two central estimates, here a single point.
        result = size(sizing_spec())
        self.assertEqual(
            result["reconciliation"]["supported_range"], {"low": 30_000, "high": 70_000}
        )
        self.assertIn(
            "Report the range both support, $30k to $70k",
            result["reconciliation"]["verdict"],
        )

    def test_ranges_that_do_not_overlap_support_no_range(self):
        spec = sizing_spec()
        for method in ("bottom_up", "top_down"):
            for entry in spec[method].values():
                entry.pop("low", None)
                entry.pop("high", None)
                entry["confidence"] = "fact"
        spec["top_down"]["share"]["value"] = 0.06
        result = size(spec)
        self.assertIsNone(result["reconciliation"]["supported_range"])
        self.assertIn("do not overlap", result["reconciliation"]["verdict"])

    def test_wide_divergence_is_called_out_not_averaged(self):
        spec = sizing_spec()
        spec["top_down"]["market_total"]["value"] = 100_000_000
        result = size(spec)
        self.assertFalse(result["reconciliation"]["agrees"])
        self.assertIn("wrong assumption", result["reconciliation"]["verdict"])

    def test_sam_and_som_chain_down(self):
        result = size(sizing_spec())
        self.assertAlmostEqual(result["sam"], 25_000.0)
        self.assertAlmostEqual(result["som"], 2_500.0)

    def test_som_without_a_sam_is_labelled_as_a_share_of_tam(self):
        from gtmkit.sizing import to_markdown

        spec = sizing_spec()
        del spec["sam_share"]
        result = size(spec)
        self.assertAlmostEqual(result["som"], 5_000.0)
        self.assertIn("10% of TAM (no SAM given) — winnable", to_markdown(result))
        self.assertIn("10% of SAM — winnable", to_markdown(size(sizing_spec())))

    def test_single_method_reports_that_nothing_checks_it(self):
        spec = sizing_spec()
        del spec["top_down"]
        result = size(spec)
        self.assertFalse(result["reconciliation"]["possible"])
        self.assertIn("assertion", result["reconciliation"]["verdict"])

    def test_requires_at_least_one_method(self):
        with self.assertRaises(SizingError):
            size({"name": "x"})

    def test_rejects_percentage_style_share(self):
        with self.assertRaises(SizingError):
            size(sizing_spec(sam_share=50))

    def test_enforces_the_evidence_rules(self):
        spec = sizing_spec()
        spec["bottom_up"]["units"]["source"] = "industry standard"
        with self.assertRaises(SizingError):
            size(spec)

    def test_a_misspelled_key_is_refused_with_the_key_it_meant(self):
        # "attach" for "attach_rate" was listed in the ledger and ignored, so
        # the attach rate silently became 100%.
        spec = sizing_spec()
        spec["bottom_up"]["attach"] = spec["bottom_up"].pop("attach_rate")
        with self.assertRaises(SizingError) as ctx:
            size(spec)
        self.assertIn(
            "'bottom_up' has an unrecognized key 'attach'. Did you mean 'attach_rate'?",
            str(ctx.exception),
        )
        for where, mutate in (
            ("'top_down'", lambda s: s["top_down"].update(shares=1)),
            ("the spec", lambda s: s.update(som_shares=0.1)),
        ):
            spec = sizing_spec()
            mutate(spec)
            with self.subTest(where=where), self.assertRaises(SizingError) as ctx:
                size(spec)
            self.assertIn("%s has an unrecognized key" % where, str(ctx.exception))

    def test_an_omitted_attach_rate_is_announced(self):
        from gtmkit.sizing import ATTACH_NOT_GIVEN, to_markdown

        spec = sizing_spec()
        del spec["bottom_up"]["attach_rate"]
        result = size(spec)
        self.assertAlmostEqual(result["bottom_up"]["tam"], 100_000.0)
        self.assertFalse(result["bottom_up"]["attach_rate_given"])
        self.assertEqual(result["bottom_up"]["notes"], [ATTACH_NOT_GIVEN])
        brief = to_markdown(result)
        self.assertIn("x 100% attach (not given, assumed) x", brief)
        self.assertIn("- " + ATTACH_NOT_GIVEN, brief)
        self.assertEqual(size(sizing_spec())["bottom_up"]["notes"], [])


# --------------------------------------------------------------------------
# Pricing
# --------------------------------------------------------------------------


def response(tc, c, e, te):
    return {
        "too_cheap": tc,
        "cheap": c,
        "expensive": e,
        "too_expensive": te,
    }


class TestPricing(unittest.TestCase):
    def sample(self, n=60):
        rows = []
        for i in range(n):
            offset = i % 10
            rows.append(response(20 + offset, 40 + offset, 80 + offset, 120 + offset))
        return rows

    def test_rejects_non_monotonic_responses(self):
        valid, rejected = parse_responses([response(100, 50, 30, 10)])
        self.assertEqual(len(valid), 0)
        self.assertEqual(len(rejected), 1)
        self.assertIn("ascending order", rejected[0]["reason"])

    def test_rejects_non_numeric(self):
        _valid, rejected = parse_responses([response("n/a", 40, 80, 120)])
        self.assertEqual(len(rejected), 1)
        self.assertEqual(
            rejected[0]["reason"],
            "non-numeric price (too_cheap: 'n/a' is not a number)",
        )

    def test_rejects_negative_prices(self):
        _valid, rejected = parse_responses([response(-5, 40, 80, 120)])
        self.assertEqual(len(rejected), 1)

    def test_accepts_monotonic_responses(self):
        valid, rejected = parse_responses([response(10, 20, 30, 40)])
        self.assertEqual(len(valid), 1)
        self.assertEqual(len(rejected), 0)

    def test_a_decimal_comma_answer_is_rejected_not_read_as_hundreds(self):
        # Read as 1950/3450/5450/7950, this row was monotonic, so it passed
        # validation and moved the upper intersections.
        rows = self.sample()
        decimal_comma = response("19,50", "34,50", "54,50", "79,50")
        valid, rejected = parse_responses([*rows, decimal_comma])
        self.assertEqual(len(valid), len(rows))
        self.assertEqual(rejected[0]["row"], len(rows) + 1)
        self.assertIn("comma as the decimal separator", rejected[0]["reason"])
        self.assertEqual(
            analyze([*rows, decimal_comma])["points"], analyze(rows)["points"]
        )

    def test_currency_symbols_and_the_currency_code_are_read(self):
        valid, rejected = parse_responses(
            [response("£20", "£35", "GBP 55", "80 GBP")], "GBP"
        )
        self.assertEqual(rejected, [])
        self.assertEqual(valid[0].too_expensive, 80.0)

    def generated(self, n, seed=1):
        import random

        rng = random.Random(seed)
        rows = []
        for _ in range(n):
            base = rng.uniform(20, 200)
            spans = ((0.3, 0.6), (0.6, 0.95), (1.05, 1.5), (1.5, 2.5))
            prices = sorted(round(base * rng.uniform(lo, hi), 2) for lo, hi in spans)
            rows.append(response(*prices))
        return rows

    def test_curves_match_counting_every_response_at_every_price(self):
        import csv

        from gtmkit.pricing import _curves

        with open(
            os.path.join(REPO_ROOT, "examples", "pricing", "responses.csv"),
            encoding="utf-8",
        ) as handle:
            example = list(csv.DictReader(handle))
        for rows in (example, self.generated(300)):
            responses, _ = parse_responses(rows)
            grid = sorted(
                {getattr(r, c) for r in responses for c in ("too_cheap", "expensive")}
            )
            grid += [g + 0.5 for g in grid]
            n = len(responses)
            naive = {
                "too_cheap": [
                    sum(r.too_cheap >= p for r in responses) / n for p in grid
                ],
                "cheap": [sum(r.cheap >= p for r in responses) / n for p in grid],
                "expensive": [
                    sum(r.expensive <= p for r in responses) / n for p in grid
                ],
                "too_expensive": [
                    sum(r.too_expensive <= p for r in responses) / n for p in grid
                ],
            }
            self.assertEqual(_curves(responses, grid), naive)

    def test_a_large_survey_is_fast(self):
        # 3,000 responses took 8.5 seconds when every response was counted at
        # every grid price; 20,000 would have taken minutes.
        import time

        rows = self.generated(20000)
        start = time.perf_counter()
        result = analyze(rows)
        self.assertLess(time.perf_counter() - start, 10)
        self.assertEqual(result["sample"]["usable"], 20000)

    def test_a_plateau_is_reported_as_the_range_it_spans(self):
        # Every "too cheap" answer is at most 40 and every "too expensive"
        # answer at least 47, so nobody rejects a price between them. The
        # report said "Optimal price point | 40", and one more answer moved
        # it to 47.
        from gtmkit.pricing import to_markdown

        rows = [
            response(30 + i % 11, 41 + i % 3, 44 + i % 3, 47 + i % 5) for i in range(20)
        ]
        result = analyze(rows)
        self.assertEqual(
            result["plateaus"]["optimal_price_point"], {"low": 40.0, "high": 47.0}
        )
        self.assertEqual(result["points"]["optimal_price_point"], 40.25)
        brief = to_markdown(result)
        self.assertIn("| Optimal price point             | $40–$47 |", brief)
        self.assertIn(
            "Optimal price point: no respondent calls any price between $40 and "
            "$47 too cheap or too expensive.",
            brief,
        )
        self.assertIn("is not one price: the data fits anything from $40 to $47", brief)

    def test_a_sample_without_variation_says_so(self):
        # All-zero or all-identical answers were diagnosed as "two distinct
        # segments".
        one_price = analyze([response(0, 0, 0, 0)] * 5)
        self.assertIn("gives $0 for all four questions", one_price["interpretation"])
        self.assertNotIn("segments", one_price["interpretation"])
        same = analyze([response(10, 20, 30, 40)] * 5)
        self.assertTrue(
            same["interpretation"].startswith(
                "Every usable response gives the same four answers"
            )
        )

    def test_a_clean_crossing_has_no_plateau(self):
        from gtmkit.pricing import _intersect

        point, plateau = _intersect([1, 2, 3], [1.0, 0.5, 0.0], [0.0, 0.25, 1.0])
        self.assertIsNone(plateau)
        # The difference runs 1, 0.25, -1: it crosses 0.25 / 1.25 past 2.
        self.assertAlmostEqual(point, 2.2)

    def test_missing_column_is_a_hard_error(self):
        with self.assertRaises(PricingError) as ctx:
            parse_responses([{"too_cheap": 1, "cheap": 2}])
        self.assertIn("missing column", str(ctx.exception))

    def test_intersections_are_ordered(self):
        result = analyze(self.sample())
        points = result["points"]
        self.assertLess(
            points["point_of_marginal_cheapness"],
            points["point_of_marginal_expensiveness"],
        )

    def test_acceptable_range_matches_the_two_marginal_points(self):
        result = analyze(self.sample())
        self.assertEqual(
            result["acceptable_range"]["low"],
            result["points"]["point_of_marginal_cheapness"],
        )

    def test_small_samples_are_labelled_indicative(self):
        result = analyze(self.sample(n=10))
        self.assertEqual(result["sample"]["reliability"], "indicative only")
        self.assertIn("not to set a price", result["sample"]["reliability_note"])

    def test_large_samples_are_labelled_strong(self):
        result = analyze(self.sample(n=220))
        self.assertEqual(result["sample"]["reliability"], "strong")

    def test_rejected_rows_are_counted_not_hidden(self):
        rows = [*self.sample(), response(100, 50, 30, 10)]
        result = analyze(rows)
        self.assertEqual(result["sample"]["rejected"], 1)
        self.assertEqual(len(result["rejected_rows"]), 1)

    def test_too_few_usable_responses_raises(self):
        with self.assertRaises(PricingError):
            analyze([response(10, 20, 30, 40)])


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------


def rubric_dict(**overrides):
    data = {
        "name": "Test rubric",
        "scale": 5,
        "min_coverage": 0.6,
        "criteria": [
            {
                "id": "size",
                "label": "Size",
                "weight": 3,
                "type": "numeric",
                "bands": [{"min": 500, "score": 5}, {"min": 100, "score": 3}],
            },
            {
                "id": "sponsor",
                "label": "Sponsor",
                "weight": 2,
                "type": "boolean",
                "true_score": 5,
                "false_score": 0,
            },
            {
                "id": "industry",
                "label": "Industry",
                "weight": 1,
                "type": "categorical",
                "map": {"logistics": 5, "retail": 2},
                "default": 0,
            },
        ],
    }
    data.update(overrides)
    return data


class TestScoring(unittest.TestCase):
    def setUp(self):
        self.rubric = Rubric(rubric_dict())

    def test_perfect_record_scores_one(self):
        result = score_record(
            self.rubric,
            {"size": 900, "sponsor": "true", "industry": "logistics"},
        )
        self.assertAlmostEqual(result["fit"], 1.0)
        self.assertAlmostEqual(result["coverage"], 1.0)
        self.assertEqual(result["tier"], "A")

    def test_missing_data_lowers_coverage_not_fit(self):
        """The central behavior: unknown must not read as bad."""
        known = score_record(
            self.rubric, {"size": 900, "sponsor": "true", "industry": "logistics"}
        )
        partial = score_record(self.rubric, {"size": 900, "sponsor": "true"})
        self.assertAlmostEqual(partial["fit"], known["fit"])
        self.assertLess(partial["coverage"], known["coverage"])

    def test_low_coverage_is_held_back_from_ranking(self):
        result = score_record(self.rubric, {"size": 900})
        self.assertEqual(result["tier"], "UNKNOWN")
        self.assertIn("unresearched", result["confidence_note"])

    def test_blank_and_placeholder_values_count_as_missing(self):
        for placeholder in ("", "unknown", "N/A", "-", "?"):
            with self.subTest(placeholder=placeholder):
                result = score_record(
                    self.rubric,
                    {"size": 900, "sponsor": "true", "industry": placeholder},
                )
                self.assertIn("Industry", result["missing_criteria"])

    def test_spreadsheet_placeholders_count_as_missing(self):
        # NaN used to fail every band comparison and score the top band, and
        # "#N/A" in a boolean column was scored as false and counted as data.
        for placeholder in ("NaN", "#N/A", "n.a.", "TBD", "--"):
            with self.subTest(placeholder=placeholder):
                result = score_record(
                    self.rubric,
                    {"size": placeholder, "sponsor": placeholder, "industry": "retail"},
                )
                self.assertEqual(result["missing_criteria"], ["Size", "Sponsor"])
                self.assertEqual(result["unreadable"], [])
                self.assertAlmostEqual(result["coverage"], 1 / 6)

    def test_present_but_unreadable_values_are_listed_not_scored(self):
        result = score_record(
            self.rubric, {"size": "3%", "sponsor": "maybe", "industry": "retail"}
        )
        self.assertEqual(result["missing_criteria"], [])
        self.assertEqual(
            [(u["criterion"], u["value"]) for u in result["unreadable"]],
            [("Size", "3%"), ("Sponsor", "maybe")],
        )
        self.assertIn("percent sign", result["unreadable"][0]["reason"])
        self.assertIn("not one of true/yes", result["unreadable"][1]["reason"])
        # Only industry (weight 1 of 6) was read.
        self.assertAlmostEqual(result["coverage"], 1 / 6)
        self.assertIn("Unreadable: Size, Sponsor", result["confidence_note"])
        detail = {d["id"]: d for d in result["detail"]}
        self.assertEqual(detail["size"]["value"], "3%")
        self.assertIn("percent sign", detail["size"]["unreadable"])

    def test_explicit_false_values_score_false(self):
        for text in ("false", "No", "n", "0", "F", False, 0):
            with self.subTest(text=text):
                result = score_record(
                    self.rubric, {"size": 900, "sponsor": text, "industry": "logistics"}
                )
                detail = {d["id"]: d["score"] for d in result["detail"]}
                self.assertEqual(detail["sponsor"], 0.0)

    def test_unreadable_values_are_listed_in_the_brief(self):
        from gtmkit.scoring import to_markdown

        rubric = Rubric(rubric_dict(min_coverage=0.5))
        records = [
            {"name": "Percent Ltd", "size": 900, "sponsor": "yes", "industry": "x"}
        ]
        records[0]["size"] = "90%"
        brief = to_markdown(rubric, score_all(rubric, records), "name")
        self.assertIn("## Values that could not be read", brief)
        self.assertIn("| Percent Ltd | Size      | 90%   |", brief)
        self.assertIn("Unreadable Size — fix these before acting on the rank.", brief)

    def test_headers_match_criterion_ids_regardless_of_case_and_spacing(self):
        # A CRM export's "Size" and "Industry" headers used to match nothing,
        # so every record was called unresearched.
        exact = score_record(
            self.rubric, {"size": 900, "sponsor": "yes", "industry": "retail"}
        )
        exported = score_record(
            self.rubric, {"Size": 900, " SPONSOR ": "yes", "Industry": "retail"}
        )
        self.assertEqual(exported["fit"], exact["fit"])
        self.assertEqual(exported["coverage"], 1.0)

    def test_a_criterion_with_no_column_is_named_above_the_table(self):
        from gtmkit.scoring import to_markdown, unmatched_criteria

        records = [{"account": "Acme", "headcount": 900, "sponsor": "yes"}]
        self.assertEqual(
            [c.id for c in unmatched_criteria(self.rubric, records)],
            ["size", "industry"],
        )
        brief = to_markdown(self.rubric, score_all(self.rubric, records), "name")
        self.assertIn(
            "- **No column matches criterion 'size' (Size)**, so every record "
            "counts it as missing. The file's columns: account, headcount, sponsor.",
            brief,
        )
        # Without a name column the first column labels the records.
        self.assertIn(
            "- No 'name' column, so records are labelled by 'account', the first "
            "column; pass --name-field to choose another.",
            brief,
        )
        self.assertIn("| Acme   |", brief)
        self.assertNotIn("(unnamed)", brief)

    def test_json_output_names_the_criteria_with_no_column(self):
        import contextlib
        import io
        import json
        import tempfile

        from gtmkit import scoring

        with tempfile.TemporaryDirectory() as tmp:
            rubric_path = os.path.join(tmp, "rubric.json")
            records_path = os.path.join(tmp, "records.csv")
            with open(rubric_path, "w", encoding="utf-8") as handle:
                json.dump(rubric_dict(), handle)
            with open(records_path, "w", encoding="utf-8") as handle:
                handle.write("name,Size,Sponsor\nAcme,900,yes\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = scoring.main(
                    [
                        "--rubric",
                        rubric_path,
                        "--records",
                        records_path,
                        "--format",
                        "json",
                    ]
                )
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["columns_not_found"], ["industry"])
        self.assertAlmostEqual(data["results"][0]["coverage"], 5 / 6)

    def test_json_detail_names_the_band_that_matched(self):
        # The rubric reference promised "which band matched"; the detail had
        # no band at all.
        result = score_record(
            self.rubric, {"size": "1,200", "sponsor": "yes", "industry": "retail"}
        )
        detail = {d["id"]: d for d in result["detail"]}
        self.assertEqual(detail["size"]["band"], {"min": 500, "max": None})
        self.assertNotIn("band", detail["sponsor"])
        low = score_record(self.rubric, {"size": 10, "sponsor": "no", "industry": "x"})
        self.assertIsNone({d["id"]: d for d in low["detail"]}["size"]["band"])

    def test_numeric_below_all_bands_scores_zero(self):
        result = score_record(
            self.rubric, {"size": 10, "sponsor": "true", "industry": "logistics"}
        )
        detail = {d["id"]: d["score"] for d in result["detail"]}
        self.assertEqual(detail["size"], 0.0)

    def test_categorical_falls_back_to_default(self):
        result = score_record(
            self.rubric,
            {"size": 900, "sponsor": "true", "industry": "aerospace"},
        )
        detail = {d["id"]: d["score"] for d in result["detail"]}
        self.assertEqual(detail["industry"], 0.0)

    def test_a_decimal_comma_is_not_read_as_thousands(self):
        result = score_record(
            self.rubric, {"size": "1,50", "sponsor": "yes", "industry": "logistics"}
        )
        detail = {d["id"]: d["score"] for d in result["detail"]}
        self.assertIsNone(detail["size"])

    def test_numeric_parsing_tolerates_formatting(self):
        result = score_record(
            self.rubric,
            {"size": "1,200", "sponsor": "yes", "industry": "logistics"},
        )
        self.assertAlmostEqual(result["fit"], 1.0)

    def test_disqualifier_removes_from_ranking_with_a_reason(self):
        rubric = Rubric(
            rubric_dict(
                disqualifiers=[
                    {
                        "field": "size",
                        "op": "<",
                        "value": 50,
                        "reason": "Below the minimum viable deployment size",
                    }
                ]
            )
        )
        result = score_record(
            rubric, {"size": 10, "sponsor": "true", "industry": "logistics"}
        )
        self.assertTrue(result["disqualified"])
        self.assertEqual(result["tier"], "OUT")
        self.assertIn("minimum viable", result["disqualifier_reason"])

    def test_disqualifier_not_in_operator(self):
        rubric = Rubric(
            rubric_dict(
                disqualifiers=[
                    {
                        "field": "region",
                        "op": "not in",
                        "value": ["na", "emea"],
                        "reason": "No data residency coverage in that region",
                    }
                ]
            )
        )
        result = score_record(rubric, {"size": 900, "region": "apac"})
        self.assertTrue(result["disqualified"])

    def test_ranking_puts_researched_records_first(self):
        records = [
            {"name": "high-fit-unresearched", "size": 900},
            {
                "name": "lower-fit-researched",
                "size": 200,
                "sponsor": "true",
                "industry": "retail",
            },
        ]
        ranked = score_all(self.rubric, records)
        self.assertEqual(ranked[0]["record"]["name"], "lower-fit-researched")

    def test_rejects_zero_weight(self):
        data = rubric_dict()
        data["criteria"][0]["weight"] = 0
        with self.assertRaises(RubricError):
            Rubric(data)

    def test_rejects_score_outside_scale(self):
        data = rubric_dict()
        data["criteria"][0]["bands"][0]["score"] = 9
        with self.assertRaises(RubricError):
            Rubric(data)

    def test_rejects_disqualifier_without_reason(self):
        with self.assertRaises(RubricError) as ctx:
            Rubric(
                rubric_dict(disqualifiers=[{"field": "size", "op": "<", "value": 5}])
            )
        self.assertIn("reason", str(ctx.exception))

    def test_rejects_duplicate_criterion_ids(self):
        data = rubric_dict()
        data["criteria"].append(dict(data["criteria"][0]))
        with self.assertRaises(RubricError):
            Rubric(data)


class TestTiers(unittest.TestCase):
    """A score below every tier used to take the lowest tier's label: a 32%
    fit was "Tier 2" in a rubric whose Tier 2 starts at 55%."""

    def test_a_rubric_must_say_what_a_score_below_its_tiers_is_called(self):
        tiers = [{"min": 0.75, "label": "Tier 1"}, {"min": 0.55, "label": "Tier 2"}]
        with self.assertRaises(RubricError) as ctx:
            Rubric(rubric_dict(tiers=tiers))
        message = str(ctx.exception)
        self.assertIn("the lowest tier, 'Tier 2', starts at 55%", message)
        self.assertIn('{"min": 0, "label": "Below Tier 2"}', message)

    def test_a_low_score_gets_the_floor_tier_it_meets(self):
        tiers = [
            {"min": 0.55, "label": "Tier 2"},
            {"min": 0.75, "label": "Tier 1"},
            {"min": 0, "label": "Not a fit"},
        ]
        rubric = Rubric(rubric_dict(tiers=tiers))
        # 3 x 3 + 2 x 0 + 1 x 0 = 9 of 30: a 30% fit.
        result = score_record(rubric, {"size": 200, "sponsor": "no", "industry": "x"})
        self.assertAlmostEqual(result["fit"], 0.3)
        self.assertEqual(result["tier"], "Not a fit")
        self.assertEqual(rubric.tier(0.55), "Tier 2")
        self.assertEqual(rubric.tier(0.9), "Tier 1")

    def test_absent_tiers_default_to_a_through_d(self):
        rubric = Rubric(rubric_dict())
        self.assertEqual(
            [(t["min"], t["label"]) for t in rubric.tiers],
            [(0.8, "A"), (0.6, "B"), (0.4, "C"), (0.0, "D")],
        )

    def test_malformed_tiers_are_rubric_errors(self):
        for tiers, needle in (
            ([], "non-empty array"),
            ("A", "non-empty array"),
            (["A"], "must be an object"),
            ([{"label": "A"}], "needs a 'min' between 0 and 1"),
            ([{"min": "0.5", "label": "A"}], "needs a 'min' between 0 and 1"),
            ([{"min": 80, "label": "A"}], "needs a 'min' between 0 and 1"),
            ([{"min": float("nan"), "label": "A"}], "needs a 'min'"),
            ([{"min": 0}], "needs a 'label'"),
            ([{"min": 0, "label": "  "}], "non-empty 'label'"),
            ([{"min": 0, "label": "unknown"}], "is reserved"),
            ([{"min": 0, "label": "OUT"}], "is reserved"),
            (
                [{"min": 0.5, "label": "A"}, {"min": 0, "label": "A"}],
                "share the label 'A'",
            ),
            (
                [{"min": 0, "label": "A"}, {"min": 0, "label": "B"}],
                "share the min 0.0",
            ),
        ):
            with self.subTest(tiers=tiers):
                with self.assertRaises(RubricError) as ctx:
                    Rubric(rubric_dict(tiers=tiers))
                self.assertIn(needle, str(ctx.exception))


# --------------------------------------------------------------------------
# Formatting
# --------------------------------------------------------------------------


class TestFormatting(unittest.TestCase):
    def test_currency_compacts_by_magnitude(self):
        self.assertEqual(fmt.fmt_currency(1_260_000), "$1.3M")
        self.assertEqual(fmt.fmt_currency(12_500), "$12.5k")
        self.assertEqual(fmt.fmt_currency(1_200_000_000), "$1.2B")
        self.assertEqual(fmt.fmt_currency(250), "$250")

    def test_currency_handles_negatives(self):
        self.assertEqual(fmt.fmt_currency(-1_260_000), "-$1.3M")

    def test_exact_ties_round_half_to_even(self):
        """Display rounding follows Python/IEEE, not half-up.

        Pinned rather than "fixed" because these strings are for reading, not
        for arithmetic — every computed number in this package keeps full
        precision internally, and forcing half-up here would only move which
        edge case looks surprising. If you are reconciling a rendered figure
        against a spreadsheet and it differs by one in the last displayed
        digit, this is why.
        """
        self.assertEqual(fmt.fmt_currency(1_250_000), "$1.2M")
        self.assertEqual(fmt.fmt_currency(1_350_000), "$1.4M")

    def test_currency_refuses_to_print_a_non_finite_amount(self):
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                fmt.fmt_currency(value, "GBP")

    def test_currency_precise_keeps_cents(self):
        self.assertEqual(fmt.fmt_currency(1234.5, precise=True), "$1,234.50")

    def test_currency_precise_widens_below_a_dollar(self):
        """A cost-per-impression must not round to two decimals."""
        self.assertEqual(fmt.fmt_currency(0.022, precise=True), "$0.0220")

    def test_currency_uses_symbols(self):
        self.assertTrue(fmt.fmt_currency(100, "EUR").startswith("€"))
        self.assertTrue(fmt.fmt_currency(100, "XYZ").startswith("XYZ"))

    def test_none_renders_as_na_not_zero(self):
        self.assertEqual(fmt.fmt_currency(None), "n/a")
        self.assertEqual(fmt.fmt_pct(None), "n/a")
        self.assertEqual(fmt.fmt_multiple(None), "n/a")

    def test_pct_precision_adapts(self):
        self.assertEqual(fmt.fmt_pct(0.25), "25%")
        self.assertEqual(fmt.fmt_pct(0.075), "7.5%")

    def test_tiny_pct_does_not_collapse_to_zero(self):
        """A 0.0004% conversion rate is a number, not a zero."""
        self.assertNotEqual(fmt.fmt_pct(0.00000392), "0%")
        self.assertEqual(fmt.fmt_pct(0.00000392), "0.0004%")

    def test_exact_zero_is_zero(self):
        self.assertEqual(fmt.fmt_pct(0), "0%")

    def test_periods_render_as_years_and_months(self):
        self.assertEqual(fmt.fmt_periods(1.17), "1 yr 2 mo")
        self.assertEqual(fmt.fmt_periods(2.0), "2 yr")
        self.assertEqual(fmt.fmt_periods(0.5), "6 mo")
        self.assertEqual(fmt.fmt_periods(0), "immediate")

    def test_periods_none_is_explicit(self):
        self.assertIn("never", fmt.fmt_periods(None))

    def test_month_rounding_carries_to_a_year(self):
        self.assertEqual(fmt.fmt_periods(1.999), "2 yr")

    def test_table_escapes_pipes(self):
        rendered = fmt.table(["A"], [["x | y"]])
        self.assertIn("\\|", rendered)

    def test_table_collapses_newlines(self):
        rendered = fmt.table(["A"], [["x\ny"]])
        self.assertNotIn("\n", rendered.splitlines()[2])

    def test_table_pads_columns(self):
        rendered = fmt.table(["Name", "V"], [["long-value", "1"]])
        header, separator, row = rendered.splitlines()
        self.assertEqual(len(header), len(row))
        self.assertEqual(len(header), len(separator))

    def test_empty_table_is_explicit(self):
        self.assertEqual(fmt.table(["A"], []), "_No rows._")

    def test_bar_clamps(self):
        self.assertEqual(len(fmt.bar(2.0, width=10)), 10)
        self.assertEqual(len(fmt.bar(-1.0, width=10)), 10)


if __name__ == "__main__":
    unittest.main()


# --------------------------------------------------------------------------
# Currency
# --------------------------------------------------------------------------


def _without_dollars(value):
    """A spec with "$" removed from every string, so only computed text can add one."""
    if isinstance(value, dict):
        return {k: _without_dollars(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_without_dollars(v) for v in value]
    if isinstance(value, str):
        return value.replace("$", "")
    return value


class TestEveryAmountUsesTheChosenCurrency(unittest.TestCase):
    """Sizing's method column and the funnel's CAC sentence printed "$" in a
    GBP or EUR analysis. Every analysis is run here in a currency other than
    USD on input with no "$" of its own, and no "$" may appear."""

    def run_main(self, module, argv):
        import contextlib
        import io

        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            module.main(argv)
        return out.getvalue()

    def write_json(self, tmp, name, data):
        import json

        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        return path

    def test_no_dollar_sign_outside_usd(self):
        import json
        import tempfile

        from gtmkit import funnel, pipeline, pricing, qualify, sizing, valuecase

        examples = os.path.join(REPO_ROOT, "examples")
        with open(
            os.path.join(examples, "value-case", "northwind-support-deflection.json"),
            encoding="utf-8",
        ) as handle:
            case = _without_dollars(json.load(handle))
        with open(
            os.path.join(examples, "deal", "kestrel-expansion.json"), encoding="utf-8"
        ) as handle:
            deal = _without_dollars(json.load(handle))
        with tempfile.TemporaryDirectory() as tmp:
            outputs = {
                "sizing": self.run_main(
                    sizing,
                    [
                        "--spec",
                        self.write_json(tmp, "m.json", sizing_spec(currency="GBP")),
                    ],
                ),
                "funnel": self.run_main(
                    funnel,
                    [
                        "--target-revenue",
                        "215500",
                        "--acv",
                        "9000",
                        "--stage",
                        "contact:0.03",
                        "--stage",
                        "demo:0.5",
                        "--win-rate",
                        "0.45",
                        "--cost-per-unit",
                        "6.5",
                        "--currency",
                        "EUR",
                    ],
                ),
                "pricing": self.run_main(
                    pricing,
                    [
                        "--responses",
                        os.path.join(examples, "pricing", "responses.csv"),
                        "--currency",
                        "GBP",
                    ],
                ),
                "pipeline": self.run_main(
                    pipeline,
                    [
                        os.path.join(examples, "pipeline", "pipeline.csv"),
                        "--stages",
                        os.path.join(examples, "pipeline", "stages.json"),
                        "--target",
                        "1200000",
                        "--as-of",
                        "2026-10-06",
                        "--period-end",
                        "2026-12-31",
                        "--currency",
                        "GBP",
                    ],
                ),
                "valuecase": self.run_main(
                    valuecase,
                    [self.write_json(tmp, "c.json", dict(case, currency="EUR"))],
                ),
                "qualify": self.run_main(
                    qualify,
                    [
                        self.write_json(tmp, "d.json", dict(deal, currency="EUR")),
                        "--as-of",
                        "2026-10-06",
                    ],
                ),
            }
        for name, text in outputs.items():
            with self.subTest(analysis=name):
                self.assertTrue(text.strip(), "%s printed nothing" % name)
                self.assertTrue("£" in text or "€" in text, name)
                self.assertNotIn("$", text)
