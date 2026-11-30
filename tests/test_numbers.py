"""Tests for the strict number reader every CSV-reading analysis shares.

A value written in another convention must be refused, never guessed: one
survey answer written "19,50" and read as 1950 moved a Van Westendorp optimal
price by 18%, and "€5.000,00" entered a pipeline as 5.
"""

import unittest

from gtmkit.numbers import MAX_MAGNITUDE, NumberError, parse_number


class TestReads(unittest.TestCase):
    def test_unambiguous_numbers_are_read(self):
        for text, expected in (
            ("1234.5", 1234.5),
            ("  42 ", 42.0),
            ("+3", 3.0),
            ("-0.25", -0.25),
            (".5", 0.5),
            ("0.125", 0.125),
            ("12.5", 12.5),
            ("12.50", 12.5),
            ("1234.567", 1234.567),
            ("1e6", 1e6),
            ("1,234.5", 1234.5),
            ("1,234,567", 1234567.0),
            ("1 234 567", 1234567.0),
            ("1 234", 1234.0),
            ("1'234.50", 1234.5),
            ("$12,500", 12500.0),
            ("£31,000", 31000.0),
            ("€ 200", 200.0),
            ("200 €", 200.0),
            ("-$1,200", -1200.0),
            ("US$5", 5.0),
            ("CA$5", 5.0),
            (7, 7.0),
            (2.5, 2.5),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_number(text), expected)

    def test_the_analysis_currency_code_is_a_marker(self):
        self.assertEqual(parse_number("GBP 31,000", "GBP"), 31000.0)
        self.assertEqual(parse_number("31,000 gbp", "GBP"), 31000.0)
        with self.assertRaises(NumberError):
            parse_number("GBP 31,000")


class TestRefusals(unittest.TestCase):
    def assert_refused(self, value, fragment):
        with self.assertRaises(NumberError) as ctx:
            parse_number(value)
        self.assertIn(fragment, str(ctx.exception))

    def test_a_decimal_comma_is_refused(self):
        for text in ("19,50", "5.000,00", "€5.000,00", "1,5", "1,2345"):
            with self.subTest(text=text):
                self.assert_refused(text, "comma as the decimal separator")

    def test_a_point_that_could_group_thousands_is_refused(self):
        for text in ("12.500", "1.234", "123.456"):
            with self.subTest(text=text):
                self.assert_refused(text, "could be read two ways")
        self.assert_refused("1.234.567", "groups thousands with points")

    def test_a_percent_sign_is_refused_because_the_unit_is_unstated(self):
        self.assert_refused("13%", "percent sign")

    def test_non_finite_values_are_refused(self):
        for value in ("inf", "NaN", "-Infinity"):
            with self.subTest(value=value):
                self.assert_refused(value, "is not a number")
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(value=value):
                self.assert_refused(value, "not a finite number")

    def test_magnitudes_beyond_any_real_amount_are_refused(self):
        self.assertEqual(parse_number(MAX_MAGNITUDE), MAX_MAGNITUDE)
        for value in ("1e200", "1" + "0" * 400, 10**400, 1e16):
            with self.subTest(value=str(value)[:12]):
                self.assert_refused(value, "is larger than 1,000,000,000,000,000")

    def test_everything_else_is_not_a_number(self):
        for value in ("14k", "#N/A", "(1,200)", "1,23,456", "twelve", "", None, []):
            with self.subTest(value=value):
                self.assert_refused(value, "not a number")
        self.assert_refused(True, "true/false")


if __name__ == "__main__":
    unittest.main()
