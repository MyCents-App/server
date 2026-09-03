"""Unit tests for the stage 3-4 matching primitives.

No database needed — this is pure string logic, and it is the logic most
likely to be "simplified" later by someone who reaches for `\\b` and does not
test it against Thai.
"""

from __future__ import annotations

import pytest

from app.services.categorization.matcher import (
    contains_token,
    is_tax_line,
    is_thai,
    normalize,
)


class TestNormalize:
    def test_lowercases_and_collapses_whitespace(self):
        assert normalize("  Big   Mac \n") == "big mac"

    def test_non_breaking_space_is_collapsed(self):
        # 7-Eleven product names contain U+00A0; OCR emits an ordinary space.
        # If these did not normalize to the same string, those products would
        # silently never match.
        assert normalize("Coke Zero") == normalize("Coke Zero")


class TestLatinBoundaries:
    """Latin tokens must not match inside a longer word."""

    def test_matches_a_standalone_word(self):
        assert contains_token("ais 300 topup", "ais")

    def test_does_not_match_inside_another_word(self):
        # The canonical example: the telco AIS vs a bag of raisins. Without
        # the boundary check this files raisins under Bills & Utilities.
        assert not contains_token("raisin pack", "ais")

    @pytest.mark.parametrize("haystack", ["raisins", "praise", "chaise longue"])
    def test_more_embedded_cases(self, haystack):
        assert not contains_token(normalize(haystack), "ais")

    def test_punctuation_counts_as_a_boundary(self):
        assert contains_token("grab-ride 240", "grab")
        assert contains_token("(mcd) big mac", "mcd")

    def test_digits_are_not_a_boundary(self):
        # "bus" must not match inside a product code like "abus123".
        assert not contains_token("abus123", "bus")


class TestThaiSubstring:
    """Thai has no inter-word spaces, so tokens match as plain substrings.

    Python's \\b cannot express this: Thai combining marks (์, ิ) are not word
    characters, so a \\b-anchored pattern fails to match inside real Thai
    text. test/SESSION_PROGRESS.md records that NO Thai brand or keyword
    matched at all until this was handled explicitly.
    """

    def test_thai_token_matches_without_spaces(self):
        assert contains_token("หมูล้วนใหญ่", "หมูล้วน")

    def test_thai_token_with_combining_marks(self):
        # ผงซักฟอก (detergent) — carries no marks; น้ำยาล้างจาน does.
        assert contains_token("น้ำยาล้างจานสูตรเข้มข้น", "น้ำยาล้างจาน")

    def test_thai_brand_inside_a_longer_string(self):
        assert contains_token("ร้านแมคโดนัลด์ สาขาสยาม", "แมคโดนัลด์")

    def test_absent_thai_token_does_not_match(self):
        assert not contains_token("ข้าวสวย", "ก๋วยเตี๋ยว")

    def test_is_thai_detects_script(self):
        assert is_thai("มาม่า")
        assert not is_thai("Big Mac")
        assert is_thai("Coke โค้ก")  # mixed counts as Thai


class TestEmptyInputs:
    @pytest.mark.parametrize(
        "haystack,needle", [("", "ais"), ("ais", ""), ("", "")]
    )
    def test_empty_never_matches(self, haystack, needle):
        assert not contains_token(haystack, needle)


class TestTaxLines:
    """The engine emits VAT as an item (engine/task.md rule 3). It must never
    be categorized — the amount belongs in receipts.tax_amount."""

    @pytest.mark.parametrize(
        "line", ["VAT 7%", "vat", "Tax", "ภาษีการขาย 7%", "ภาษีมูลค่าเพิ่ม"]
    )
    def test_detects_tax_lines(self, line):
        assert is_tax_line(line)

    @pytest.mark.parametrize(
        "line",
        [
            "Big Mac",
            "มาม่า",
            # Must not fire on a product that merely contains the letters.
            "Taxi fare",
            "Syntax book",
        ],
    )
    def test_does_not_flag_real_products(self, line):
        assert not is_tax_line(line)
