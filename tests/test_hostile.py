"""Hostile input: every one of these used to end in a Python traceback.

Each must instead be one line naming the problem, with exit status 2. Specs
and rubrics come from emails, exports and other people's spreadsheets, so a
traceback is not an acceptable answer to any of them.
"""

import contextlib
import copy
import io
import json
import os
import tempfile
import unittest

from gtmkit import cli
from gtmkit.evidence import EvidenceError, validate_input
from gtmkit.expr import MAX_FORMULA_CHARS, ExpressionError, evaluate

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = "ERP transaction export for FY2025, pulled 2026-07-01"

CASE = {
    "name": "Probe",
    "horizon_years": 3,
    "discount_rate_annual": 0.1,
    "drivers": [
        {
            "id": "savings",
            "label": "Savings",
            "formula": "volume * unit_saving",
            "inputs": {
                "volume": {"value": 100000, "confidence": "fact", "source": SOURCE},
                "unit_saving": {
                    "value": 2.0,
                    "confidence": "assumption",
                    "source": "Observed between 1.50 and 2.50 at two pilot sites",
                    "low": 1.5,
                    "high": 2.5,
                },
            },
        }
    ],
    "costs": [{"id": "pilot", "schedule": [50000, 0, 0, 0]}],
}

RUBRIC = {
    "name": "Probe rubric",
    "criteria": [
        {
            "id": "employees",
            "weight": 2,
            "type": "numeric",
            "bands": [{"min": 100, "score": 5}, {"min": 0, "score": 1}],
        },
        {"id": "sponsor", "weight": 1, "type": "boolean"},
    ],
}


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(argv)
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class Workspace(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, data=None, raw=None):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(raw if raw is not None else json.dumps(data))
        return path

    def assert_one_line_error(self, argv, needle):
        code, out, err = run(argv)
        self.assertEqual(code, 2, err)
        self.assertEqual(out, "")
        self.assertNotIn("Traceback", err)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn(needle, err)


class TestFormulas(Workspace):
    def case_with(self, formula, **unit_saving):
        spec = copy.deepcopy(CASE)
        spec["drivers"][0]["formula"] = formula
        spec["drivers"][0]["inputs"]["unit_saving"].update(unit_saving)
        return self.write("case.json", spec)

    def test_a_domain_error_at_a_range_bound_is_a_spec_error(self):
        # Fine at the base value of 2.0; sqrt of a negative at the low bound.
        path = self.case_with("volume * sqrt(unit_saving - 1.75)")
        # The domain error's wording is Python's and changed in 3.14.
        self.assert_one_line_error(
            ["valuecase", path, "--check"],
            "cannot be evaluated with volume=100000.0, unit_saving=1.5:",
        )

    def test_formula_results_must_be_finite_real_numbers(self):
        for formula, needle in (
            (
                "(1 if ((volume - 200000) ** 0.5) > unit_saving else 2)",
                "fractional power",
            ),
            ("floor(volume * unit_saving * 1e308 * 1e308)", "too large to represent"),
            ("(volume * 1e300) ** 2 * unit_saving", "too large to represent"),
            (
                "10 ** 64 * 10 ** 64 * 10 ** 64 * 10 ** 64 * 10 ** 64 * volume * unit_saving",
                "too large",
            ),
        ):
            with self.subTest(formula=formula):
                self.assert_one_line_error(
                    ["valuecase", self.case_with(formula), "--check"], needle
                )

    def test_formula_size_and_nesting_are_bounded(self):
        long_sum = " + ".join(["volume * unit_saving"] * 2000)
        self.assert_one_line_error(
            ["valuecase", self.case_with(long_sum), "--check"],
            "the limit is %d" % MAX_FORMULA_CHARS,
        )
        deep = "volume * unit_saving" + " + 1" * 150
        self.assert_one_line_error(
            ["valuecase", self.case_with(deep), "--check"], "nested more than"
        )
        with self.assertRaises(ExpressionError) as ctx:
            evaluate("volume\x00", {"volume": 1.0})
        self.assertIn("NUL", str(ctx.exception))


class TestHugeAndDeepInput(Workspace):
    def test_a_400_digit_input_value_is_refused(self):
        with self.assertRaises(EvidenceError):
            validate_input(
                "v", {"value": 10**400, "confidence": "fact", "source": SOURCE}
            )
        raw = json.dumps(CASE).replace('"value": 100000', '"value": 1' + "0" * 400)
        self.assert_one_line_error(
            ["valuecase", self.write("big.json", raw=raw), "--check"],
            "input 'volume' must have a finite value",
        )
        spec = copy.deepcopy(CASE)
        spec["costs"][0]["schedule"][1] = 10**400
        self.assert_one_line_error(
            ["valuecase", self.write("cost.json", spec), "--check"], "non-finite"
        )

    def test_json_nested_too_deeply_is_reported_by_every_analysis(self):
        deep = self.write("deep.json", raw="[" * 100000 + "]" * 100000)
        csv_path = self.write("ok.csv", raw="name,employees,sponsor\nAcme,500,yes\n")
        rubric = self.write("rubric.json", RUBRIC)
        for argv in (
            ["valuecase", deep, "--check"],
            ["sizing", "--spec", deep],
            ["qualify", deep],
            ["qualify", self.write("deal.json", {}), "--rubric", deep],
            ["scoring", "--rubric", deep, "--records", csv_path],
            ["scoring", "--rubric", rubric, "--records", deep],
            ["pipeline", csv_path, "--stages", deep],
        ):
            with self.subTest(argv=argv[:2]):
                code, out, err = run(argv)
                self.assertEqual((code, out), (2, ""), err)
                self.assertEqual(len(err.strip().splitlines()), 1, err)
                # Python 3.9-3.13 cannot parse this depth. 3.14 can, and then
                # the document is the wrong shape or too deep to process.
                self.assertTrue(
                    any(
                        needle in err
                        for needle in (
                            "nested too deeply to read as JSON",
                            "must be a JSON object",
                            "is an array, not an object",
                            "nested too deeply to process",
                        )
                    ),
                    err,
                )

    def test_recursion_from_deep_input_is_an_input_error(self):
        def deep(argv=None, prog=None):
            raise RecursionError("maximum recursion depth exceeded")

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.run(deep, [], prog="gtmkit scoring")
        self.assertEqual(code, 2)
        self.assertEqual(
            err.getvalue(), "gtmkit scoring: an input is nested too deeply to process\n"
        )


class TestRubricStructure(Workspace):
    def scoring(self, rubric=None, records=None):
        return [
            "scoring",
            "--rubric",
            self.write("r.json", rubric if rubric is not None else RUBRIC),
            "--records",
            self.write(
                "records.json",
                records if records is not None else [{"employees": 5, "sponsor": "y"}],
            ),
        ]

    def mutated(self, **changes):
        rubric = copy.deepcopy(RUBRIC)
        rubric.update(changes)
        return rubric

    def test_malformed_rubrics_are_rubric_errors(self):
        band = copy.deepcopy(RUBRIC["criteria"])
        band[0]["bands"][0]["min"] = "100"
        for rubric, needle in (
            (self.mutated(criteria=band), "band whose 'min' is '100'"),
            (self.mutated(criteria=["employees"]), "each criterion must be an object"),
            (
                self.mutated(
                    disqualifiers=[
                        {
                            "field": "employees",
                            "op": "<",
                            "reason": "Too small to deploy",
                        }
                    ]
                ),
                "needs a 'value'",
            ),
            (
                self.mutated(
                    disqualifiers=[
                        {
                            "field": "region",
                            "op": "in",
                            "value": "emea",
                            "reason": "Not covered",
                        }
                    ]
                ),
                "must be a non-empty array",
            ),
            (
                self.mutated(
                    disqualifiers=[
                        {
                            "field": "employees",
                            "op": "<",
                            "value": "50",
                            "reason": "Too small",
                        }
                    ]
                ),
                "must be a finite number",
            ),
            (self.mutated(scale=10**400), "'scale' must be a finite positive number"),
        ):
            with self.subTest(needle=needle):
                self.assert_one_line_error(self.scoring(rubric), needle)

    def test_records_that_are_not_objects_are_refused(self):
        self.assert_one_line_error(
            self.scoring(records=[1, 2, 3]), "record 1 is 1, not an object"
        )
        self.assert_one_line_error(
            self.scoring(records=[[{"a": 1}]]), "record 1 is an array, not an object"
        )
        stages = os.path.join(REPO_ROOT, "examples", "pipeline", "stages.json")
        self.assert_one_line_error(
            ["pipeline", self.write("p.json", [7]), "--stages", stages],
            "record 1 is 7, not an object",
        )

    def test_an_absurd_pipeline_amount_is_excluded_not_squared(self):
        # 1e200 overflowed when the forecast's variance squared it.
        stages = os.path.join(REPO_ROOT, "examples", "pipeline", "stages.json")
        path = self.write(
            "p.csv",
            raw=(
                "opportunity,stage,amount,close_date\n"
                "Huge,proposal,1e200,2026-12-01\n"
                "Real,proposal,50000,2026-12-01\n"
            ),
        )
        code, out, err = run(
            [
                "pipeline",
                path,
                "--stages",
                stages,
                "--as-of",
                "2026-10-06",
                "--period-end",
                "2026-12-31",
            ]
        )
        self.assertEqual(code, 0, err)
        self.assertIn("is larger than 1,000,000,000,000,000", out)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
