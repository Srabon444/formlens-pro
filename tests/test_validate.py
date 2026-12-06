from datetime import date

import pytest

from formlens.forms import FORMS
from formlens.validate import Invalid, age_on, check, normalise, parse_date, parse_money, parse_phone

from .conftest import GOOD_CARD

TODAY = date(2026, 12, 6)
CARD = FORMS["credit_card"]
ACCOUNT = FORMS["account_opening"]


@pytest.mark.parametrize(
    "raw",
    [
        "01712345678",
        "+8801712345678",
        "8801712345678",
        "+880 1712-345678",
        "+880 01712345678",
        "00880 1712 345678",
        "০১৭১২৩৪৫৬৭৮",
    ],
)
def test_phone_forms_normalise(raw):
    assert normalise("phone", raw.translate(str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789"))) == "01712345678"


@pytest.mark.parametrize("raw", ["0171234567", "01212345678", "+88017123456", "017-abc-45678"])
def test_bad_phones(raw):
    with pytest.raises(Invalid):
        parse_phone(raw)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Tk 1,50,000/-", "150000"),
        ("BDT 2,00,000", "200000"),
        ("৳ 5,000", "5000"),
        ("Taka 750.50", "750.50"),
        ("Tk.85000", "85000"),
        ("1,000,000", "1000000"),
        ("50000 Taka", "50000"),
    ],
)
def test_money(raw, expected):
    assert normalise("money", raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "Infinity",
        "NaN",
        "1e5",
        "-500",
        "0",
        "1.5 lakh",
        "12.345",
        "9999999999",
        "1 2",
        "1/-5",
        "5tk0",
        "1,,,000",
        "1,2,3",
    ],
)
def test_bad_money(raw):
    with pytest.raises(Invalid):
        parse_money(raw)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("03/04/1990", date(1990, 4, 3)),
        ("03-04-1990", date(1990, 4, 3)),
        ("3.4.1990", date(1990, 4, 3)),
        ("12 Mar 1990", date(1990, 3, 12)),
        ("12 March 1990", date(1990, 3, 12)),
        ("5 Sept 1990", date(1990, 9, 5)),
        ("1990-04-03", date(1990, 4, 3)),
    ],
)
def test_dates_are_day_first(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize("raw", ["12 Marzipan 1990", "12 Mayhem 1990", "12/03-1985", "１２/03/1985"])
def test_loose_dates_are_refused(raw):
    with pytest.raises(Invalid):
        parse_date(raw)


@pytest.mark.parametrize(
    "kind,raw",
    [("phone", "0171٢٣٤٥٦٧٨"), ("phone", "0171２３４５６７８"), ("nid", "１２３４５６７８９０"), ("nid", "²²²²²²²²²²")],
)
def test_non_ascii_digits_are_refused(kind, raw):
    with pytest.raises(Invalid):
        normalise(kind, raw)


@pytest.mark.parametrize("raw", ["03/04/90", "31/02/1990", "13 Foo 1990", "April 3 1990"])
def test_bad_dates(raw):
    with pytest.raises(Invalid):
        parse_date(raw)


def test_age_counts_birthday_and_leap_day():
    assert age_on(date(2000, 12, 7), TODAY) == 25
    assert age_on(date(2000, 12, 6), TODAY) == 26
    assert age_on(date(2004, 2, 29), date(2025, 2, 28)) == 20
    assert age_on(date(2004, 2, 29), date(2025, 3, 1)) == 21


def test_good_card_passes_and_normalises():
    result = check(CARD, GOOD_CARD, TODAY)
    assert result.ok, result.errors
    assert result.values["mobile"] == "01712345678"
    assert result.values["date_of_birth"] == "1985-03-12"
    assert result.values["monthly_income"] == "120000"
    assert not result.warnings


def test_required_blank_and_choice_and_cross_field():
    values = {**GOOD_CARD, "father_name": None, "card_type": "Titanium", "requested_limit": "Tk 9,00,000"}
    result = check(CARD, values, TODAY)
    assert result.errors["father_name"] == ["Required"]
    assert "Must be one of" in result.errors["card_type"][0]
    assert "5 x monthly income" in result.errors["requested_limit"][0]


def test_cross_field_skips_invalid_side():
    result = check(CARD, {**GOOD_CARD, "monthly_income": "lots"}, TODAY)
    assert "requested_limit" not in result.errors


def test_age_limits_and_nid_year_warning():
    young = check(CARD, {**GOOD_CARD, "date_of_birth": "01/01/2010", "nid_number": "19901234567890123"}, TODAY)
    assert "21 to 65" in young.errors["date_of_birth"][0]
    assert young.warnings["nid_number"]
    future = check(CARD, {**GOOD_CARD, "date_of_birth": "01/01/2030"}, TODAY)
    assert future.errors["date_of_birth"] == ["Date is in the future"]


def test_account_deposit_minimum_and_nominee():
    values = {f.key: GOOD_CARD.get(f.key) for f in ACCOUNT.fields}
    values |= {
        "account_type": "current",
        "initial_deposit": "2,000",
        "nominee_name": "KARIM HOSSAIN",
        "nominee_relation": "Brother",
    }
    result = check(ACCOUNT, values, TODAY)
    assert result.values["account_type"] == "Current"
    assert "at least 10000" in result.errors["initial_deposit"][0]
    assert result.errors["nominee_name"] == ["Nominee cannot be the applicant"]


def test_overlong_value_is_an_error():
    result = check(CARD, {**GOOD_CARD, "full_name": "A" * 500}, TODAY)
    assert "Longer than" in result.errors["full_name"][0]
