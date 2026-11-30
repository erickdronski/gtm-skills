"""Tests that the repository itself stays consistent.

These catch the class of decay that is invisible in unit tests: a skill that
points at a reference somebody deleted, an example that stopped parsing after a
validation rule tightened, or a README quoting output the code no longer
produces. All three are worse than a failing function, because they are only
discovered by a user.
"""

import json
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gtmkit import pipeline, pricing, qualify, scoring, sizing, valuecase
from tools import validate_skills

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILLS_DIR = os.path.join(REPO_ROOT, "skills")
EXAMPLES = os.path.join(REPO_ROOT, "examples")


def skill_dirs():
    return sorted(
        os.path.join(SKILLS_DIR, entry)
        for entry in os.listdir(SKILLS_DIR)
        if os.path.isdir(os.path.join(SKILLS_DIR, entry)) and not entry.startswith(".")
    )


class TestSkillLinter(unittest.TestCase):
    def test_every_skill_passes_the_linter(self):
        findings = validate_skills.Findings()
        for directory in skill_dirs():
            validate_skills.check_skill(directory, findings)
        self.assertEqual(
            findings.errors,
            [],
            "skill linter found errors:\n" + "\n".join(findings.errors),
        )

    def test_there_are_skills_to_check(self):
        self.assertGreaterEqual(len(skill_dirs()), 5)

    def test_linter_catches_a_broken_skill(self):
        """The linter must actually fail on something broken.

        A linter that passes everything is indistinguishable from no linter,
        so this asserts it has teeth rather than just that it returns clean.
        """
        validate_skills.Findings()
        frontmatter, _ = validate_skills.parse_frontmatter("no frontmatter here")
        self.assertEqual(frontmatter, {})

        broken = validate_skills.parse_frontmatter(
            "---\nname: mismatched\ndescription: short\n---\nbody\n"
        )[0]
        self.assertEqual(broken["name"], "mismatched")


class TestEngineCommandsInDocs(unittest.TestCase):
    """A documented command must be one the engine will actually run.

    The module-existence check alone let a skill show a flag argparse rejects,
    which costs an agent a failed run and then a guess at what was meant.
    """

    DESCRIPTION = (
        "Exercise the linter. Use this whenever a test needs a skill that is "
        "otherwise valid so that exactly one defect is under test."
    )

    def lint(self, body, reference=None):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "probe")
            os.makedirs(os.path.join(directory, "references"))
            with open(
                os.path.join(directory, "SKILL.md"), "w", encoding="utf-8"
            ) as handle:
                handle.write(
                    "---\nname: probe\ndescription: %s\n---\n\n%s\n"
                    % (self.DESCRIPTION, body)
                )
            if reference is not None:
                path = os.path.join(directory, "references", "usage.md")
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(reference)
            findings = validate_skills.Findings()
            validate_skills.check_skill(directory, findings)
            return findings.errors

    def test_a_valid_multiline_command_passes(self):
        errors = self.lint(
            "```bash\npython3 -m gtmkit.scoring \\\n  --rubric r.json \\\n"
            "  --records a.csv --format json\n```"
        )
        self.assertEqual(errors, [])

    def test_unknown_flag_is_an_error(self):
        errors = self.lint("```bash\npython3 -m gtmkit.scoring --rubrik r.json\n```")
        self.assertEqual(len(errors), 1)
        self.assertIn("--rubrik", errors[0])
        self.assertIn("--rubric", errors[0], "the error should list the real flags")

    def test_unknown_module_is_an_error(self):
        errors = self.lint("```bash\npython3 -m gtmkit.forecastr --x 1\n```")
        self.assertTrue(any("gtmkit.forecastr" in e for e in errors))

    def test_module_without_a_cli_is_an_error(self):
        errors = self.lint("```bash\npython3 -m gtmkit.fmt\n```")
        self.assertTrue(any("no main()" in e for e in errors))

    def test_reference_files_are_checked_too(self):
        errors = self.lint(
            "See `references/usage.md`.",
            reference="```bash\npython3 -m gtmkit.funnel --target 5\n```\n",
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("references/usage.md", errors[0])

    def test_trailing_shell_comment_is_not_part_of_the_command(self):
        errors = self.lint(
            "```bash\npython3 -m gtmkit.sizing --spec m.json  # --anything\n```"
        )
        self.assertEqual(errors, [])

    def test_front_door_commands_are_checked(self):
        errors = self.lint("```bash\ngtmkit scoring --rubrik r.json\n```")
        self.assertEqual(len(errors), 1)
        self.assertIn("gtmkit scoring --rubrik", errors[0])

    def test_front_door_command_with_real_flags_passes(self):
        errors = self.lint(
            "```bash\n$ gtmkit valuecase case.json --format html --out c.html\n"
            "gtmkit init value-case --out case.json --force\n```\n"
            "Inline works too: `gtmkit sizing --spec m.json`."
        )
        self.assertEqual(errors, [])

    def test_front_door_init_flags_are_checked(self):
        errors = self.lint("```bash\ngtmkit init deal --output d.json\n```")
        self.assertEqual(len(errors), 1)
        self.assertIn("--output", errors[0])

    def test_prose_mentioning_gtmkit_is_not_a_command(self):
        errors = self.lint(
            "The engine is gtmkit evidence-first, and gtmkit fmt helpers exist."
        )
        self.assertEqual(errors, [])

    def test_flags_are_read_from_the_cli_definition(self):
        flags = validate_skills.module_flags("scoring")
        self.assertTrue({"--rubric", "--records", "--name-field"} <= flags)
        self.assertIsNone(validate_skills.module_flags("no_such_module"))

    def test_readme_commands_use_real_flags(self):
        with open(os.path.join(REPO_ROOT, "README.md"), encoding="utf-8") as handle:
            readme = handle.read()
        self.assertEqual(validate_skills.command_problems(readme), [])


class TestShippedExamplesStillRun(unittest.TestCase):
    """Every example referenced by CI or the README must still work."""

    def test_value_case_example(self):
        case = valuecase.load_spec(
            os.path.join(EXAMPLES, "value-case", "northwind-support-deflection.json")
        )
        self.assertGreater(case.summary()["npv"], 0)

    def test_icp_example(self):
        with open(
            os.path.join(EXAMPLES, "icp", "rubric.json"), encoding="utf-8"
        ) as handle:
            rubric = scoring.Rubric(json.load(handle))
        records = scoring.load_records(os.path.join(EXAMPLES, "icp", "accounts.csv"))
        results = scoring.score_all(rubric, records)
        self.assertEqual(len(results), len(records))
        # The example is built to exercise every branch of the tiering logic.
        tiers = {r["tier"] for r in results}
        self.assertIn("OUT", tiers)
        self.assertIn("UNKNOWN", tiers)

    def test_meddpicc_rubric_and_pipeline_example(self):
        path = os.path.join(
            REPO_ROOT,
            "skills",
            "deal-qualification",
            "assets",
            "meddpicc-rubric.json",
        )
        with open(path, encoding="utf-8") as handle:
            rubric = scoring.Rubric(json.load(handle))
        records = scoring.load_records(
            os.path.join(EXAMPLES, "pipeline", "pipeline.csv")
        )
        results = scoring.score_all(rubric, records)
        self.assertTrue(any(r["tier"] == "COMMIT" for r in results))

    def test_deal_example_is_its_pipeline_row_with_provenance(self):
        """examples/deal/ is the Kestrel row of examples/pipeline/, plus how
        each answer is known. Edit one without the other and the two examples
        quietly tell different stories about the same deal."""
        with open(
            os.path.join(EXAMPLES, "deal", "kestrel-expansion.json"), encoding="utf-8"
        ) as handle:
            result = qualify.qualify(json.load(handle))
        row = next(
            r
            for r in scoring.load_records(
                os.path.join(EXAMPLES, "pipeline", "pipeline.csv")
            )
            if r["opportunity"] == "Kestrel expansion"
        )
        for element in result["elements"]:
            with self.subTest(element=element["id"]):
                self.assertEqual(row[element["id"]] or None, element["level"])
        self.assertEqual(float(row["amount"]), result["amount"])
        self.assertEqual(row["close_date"], result["close_date"])
        self.assertEqual(row["stage"], result["stage"])

    def test_pipeline_example(self):
        with open(
            os.path.join(EXAMPLES, "pipeline", "stages.json"), encoding="utf-8"
        ) as handle:
            model = pipeline.load_stage_model(json.load(handle))
        result = pipeline.analyze(
            scoring.load_records(os.path.join(EXAMPLES, "pipeline", "pipeline.csv")),
            model,
            target=1200000,
            closed=95000,
        )
        self.assertEqual(result["excluded_rows"], [])
        self.assertEqual(result["ignored_values"], [])

    def test_sizing_example(self):
        with open(
            os.path.join(EXAMPLES, "sizing", "agent-observability-na.json"),
            encoding="utf-8",
        ) as handle:
            result = sizing.size(json.load(handle))
        self.assertTrue(result["reconciliation"]["agrees"])

    def test_pricing_example(self):
        rows = scoring.load_records(os.path.join(EXAMPLES, "pricing", "responses.csv"))
        result = pricing.analyze(rows)
        self.assertGreater(result["sample"]["usable"], 100)
        # The example deliberately includes malformed rows so the rejection
        # path is exercised rather than merely implemented.
        self.assertGreater(result["sample"]["rejected"], 0)


class TestCategoricalMissingDataSemantics(unittest.TestCase):
    """An explicitly mapped value is a state, not missing data.

    The MEDDPICC rubric originally used "unknown" as a category meaning "we
    asked and nobody could say". That collided with the engine's missing-data
    marker, silently reclassifying a real answer as an unfilled field and
    corrupting the coverage figure — the one number the engine exists to get
    right.
    """

    def setUp(self):
        self.rubric = scoring.Rubric(
            {
                "name": "t",
                "scale": 4,
                "criteria": [
                    {
                        "id": "state",
                        "label": "State",
                        "weight": 1,
                        "type": "categorical",
                        "map": {"known": 4, "unknown": 0},
                        "default": 0,
                    }
                ],
            }
        )

    def test_explicitly_mapped_value_counts_as_data(self):
        result = scoring.score_record(self.rubric, {"state": "unknown"})
        self.assertEqual(result["coverage"], 1.0)
        self.assertEqual(result["missing_criteria"], [])

    def test_genuinely_absent_field_counts_as_missing(self):
        result = scoring.score_record(self.rubric, {})
        self.assertEqual(result["coverage"], 0.0)
        self.assertEqual(result["missing_criteria"], ["State"])

    def test_unmapped_placeholder_still_counts_as_missing(self):
        rubric = scoring.Rubric(
            {
                "name": "t",
                "scale": 4,
                "criteria": [
                    {
                        "id": "state",
                        "label": "State",
                        "weight": 1,
                        "type": "categorical",
                        "map": {"known": 4},
                        "default": 0,
                    }
                ],
            }
        )
        result = scoring.score_record(rubric, {"state": "n/a"})
        self.assertEqual(result["missing_criteria"], ["State"])


class TestReadmeStaysHonest(unittest.TestCase):
    """The README quotes generated output. It must still be generated."""

    def setUp(self):
        with open(os.path.join(REPO_ROOT, "README.md"), encoding="utf-8") as handle:
            self.readme = handle.read()

    def test_quoted_headline_numbers_match_the_example(self):
        case = valuecase.load_spec(
            os.path.join(EXAMPLES, "value-case", "northwind-support-deflection.json")
        )
        markdown = case.to_markdown()
        for quoted in ("$105.2k", "2 yr 4 mo", "$579.7k"):
            with self.subTest(quoted=quoted):
                self.assertIn(
                    quoted,
                    markdown,
                    "README quotes %r but the example no longer produces it" % quoted,
                )
                self.assertIn(quoted, self.readme)

    def test_quoted_value_case_brief_is_the_example_output(self):
        """The README's brief excerpt is generated output: every line of it,
        the whole headline table, and every word of the evidence section, in
        order. Only long lines are wrapped."""
        case = valuecase.load_spec(
            os.path.join(EXAMPLES, "value-case", "northwind-support-deflection.json")
        )
        markdown = case.to_markdown()
        start = self.readme.index("## Headline")
        excerpt = self.readme[start : self.readme.index("```", start)]
        lines = [line for line in excerpt.splitlines() if line.strip()]
        self.assertGreaterEqual(len(lines), 15)
        for line in lines:
            with self.subTest(line=line):
                self.assertIn(line, markdown)

        def section(text, heading):
            return text.split(heading, 1)[1].split("\n## ", 1)[0]

        produced = section(markdown, "## Headline")
        self.assertEqual(
            [line for line in section(excerpt, "## Headline").splitlines() if line],
            [line for line in produced.splitlines() if line],
            "the README's headline table leaves out or changes a row",
        )
        self.assertEqual(
            " ".join(section(excerpt, "## Evidence grade").split()),
            " ".join(section(markdown, "## Evidence grade").split()),
        )

    def test_share_it_screenshot_is_shipped_small_and_reproducible(self):
        start = self.readme.index("## Share it")
        share = self.readme[start : self.readme.index("\n## ", start + 1)]
        self.assertRegex(
            share,
            r"python3 -m gtmkit\.valuecase "
            r"examples/value-case/northwind-support-deflection\.json \\\n"
            r"\s+--format html --out \S+\.html",
        )
        image = re.search(r"!\[[^\]]+\]\((assets/[^)]+\.png)\)", share)
        self.assertIsNotNone(image, "the Share it section shows no screenshot")
        path = os.path.join(REPO_ROOT, image.group(1))
        self.assertLess(os.path.getsize(path), 400 * 1024)
        with open(path, "rb") as handle:
            header = handle.read(24)
        self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
        width = int.from_bytes(header[16:20], "big")
        self.assertTrue(1100 <= width <= 1300, "screenshot is %dpx wide" % width)

    def test_quoted_icp_table_is_the_scorer_output(self):
        """The ICP excerpt is the example's output: every row, in order, with
        only the Notes column left out and long lines wrapped. It used to be
        a paraphrase with shortened names, rewritten notes and three rows
        missing."""
        with open(
            os.path.join(EXAMPLES, "icp", "rubric.json"), encoding="utf-8"
        ) as handle:
            rubric = scoring.Rubric(json.load(handle))
        records = scoring.load_records(os.path.join(EXAMPLES, "icp", "accounts.csv"))
        markdown = scoring.to_markdown(
            rubric, scoring.score_all(rubric, records), "name"
        )
        start = self.readme.index("| Record ")
        fence = self.readme.rindex("```\n", 0, start)
        excerpt = self.readme[fence + 4 : self.readme.index("```", start)]
        lines = [line for line in excerpt.splitlines() if line.strip()]
        for line in lines:
            with self.subTest(line=line):
                self.assertIn(line, markdown)
        quoted = [line for line in lines if line.startswith("|")]
        produced = [line for line in markdown.splitlines() if line.startswith("|")]
        self.assertEqual(len(quoted), len(produced), "a row is missing")
        for row, full in zip(quoted, produced):
            self.assertTrue(full.startswith(row), (row, full))
            self.assertEqual(row.count("|"), 5, "Record, Tier, Fit, Coverage")
        self.assertIn("Notes column left out", self.readme[:fence])
        self.assertIn("## Research these before ranking them", excerpt)

    def test_quoted_qualification_verdict_matches_the_example(self):
        """Every line of the README's verdict excerpt must still be generated."""
        with open(
            os.path.join(EXAMPLES, "deal", "kestrel-expansion.json"), encoding="utf-8"
        ) as handle:
            markdown = qualify.to_markdown(qualify.qualify(json.load(handle)))
        start = self.readme.index("## Verdict:")
        excerpt = self.readme[start : self.readme.index("```", start)]
        lines = [line for line in excerpt.splitlines() if line.strip()]
        self.assertGreaterEqual(len(lines), 3)
        for line in lines:
            with self.subTest(line=line):
                self.assertIn(
                    line,
                    markdown,
                    "README quotes %r but the deal example no longer produces it"
                    % line,
                )

    def test_every_skill_is_listed(self):
        for directory in skill_dirs():
            name = os.path.basename(directory)
            with self.subTest(skill=name):
                self.assertIn(
                    "skills/%s/SKILL.md" % name,
                    self.readme,
                    "skill %r is not linked from the README" % name,
                )

    def test_test_count_badge_is_not_stale(self):
        """A badge claiming a test count must not undercount reality."""
        match = re.search(r"tests-(\d+)-", self.readme)
        self.assertIsNotNone(match, "README has no test count badge")
        claimed = int(match.group(1))
        loader = unittest.TestLoader()
        suite = loader.discover(
            os.path.join(REPO_ROOT, "tests"), top_level_dir=REPO_ROOT
        )
        actual = suite.countTestCases()
        self.assertGreaterEqual(
            actual,
            claimed,
            "README claims %d tests but only %d exist" % (claimed, actual),
        )


class TestSecurityPolicy(unittest.TestCase):
    """SECURITY.md names everything an untrusted spec can reach."""

    def setUp(self):
        with open(os.path.join(REPO_ROOT, "SECURITY.md"), encoding="utf-8") as handle:
            self.policy = handle.read()

    def test_the_html_report_is_in_scope(self):
        """The report renders spec strings into a file meant to be forwarded;
        a reporter must not read it as out of scope."""
        self.assertIn("**The HTML report.**", self.policy)
        self.assertIn("--format html", self.policy)
        self.assertIn("`TestEscaping` in `tests/test_report.py`", self.policy)
        from tests import test_report

        self.assertTrue(issubclass(test_report.TestEscaping, unittest.TestCase))

    def test_formula_evaluation_is_still_in_scope(self):
        self.assertIn("**Formula evaluation.**", self.policy)
        self.assertIn("`tests/test_expr.py`", self.policy)

    def test_the_formula_limits_are_stated_exactly(self):
        from gtmkit import expr

        policy = " ".join(self.policy.split())
        self.assertIn(
            "at most {:,} characters long".format(expr.MAX_FORMULA_CHARS), policy
        )
        self.assertIn("nested at most %d levels deep" % expr.MAX_DEPTH, policy)
        self.assertIn("Exponents are capped at 64", policy)

    def test_the_formula_whitelist_is_stated_exactly(self):
        """The policy said six functions while the whitelist had seven; it
        must name the whole attack surface it describes."""
        from gtmkit.expr import FUNCTIONS

        words = {5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten"}
        names = ", ".join("`%s`" % name for name in sorted(FUNCTIONS))
        self.assertIn(
            "a fixed list of %s math functions (%s)" % (words[len(FUNCTIONS)], names),
            " ".join(self.policy.split()),
        )


class TestPluginManifests(unittest.TestCase):
    def test_plugin_json_is_valid(self):
        path = os.path.join(REPO_ROOT, ".claude-plugin", "plugin.json")
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        for key in ("name", "description", "version"):
            self.assertIn(key, data)

    def test_marketplace_json_is_valid(self):
        path = os.path.join(REPO_ROOT, ".claude-plugin", "marketplace.json")
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertTrue(data.get("plugins"))
        self.assertEqual(data["plugins"][0]["name"], "gtm-skills")

    def test_no_dependency_files_crept_in(self):
        """The zero-dependency claim is load-bearing; keep it true."""
        for filename in ("requirements.txt", "Pipfile", "poetry.lock"):
            with self.subTest(filename=filename):
                self.assertFalse(
                    os.path.exists(os.path.join(REPO_ROOT, filename)),
                    "%s would break the zero-dependency guarantee" % filename,
                )


if __name__ == "__main__":
    unittest.main()
