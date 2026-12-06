from formlens.evaluate import comparable, wilson
from formlens.forms import FORMS

CARD = FORMS["credit_card"]


def test_wilson_interval():
    low, high = wilson(95, 100)
    assert 0.88 < low < 0.9 and 0.97 < high < 0.99
    assert wilson(0, 0) == (0.0, 0.0)


def test_comparable_ignores_format_not_content():
    mobile, money, name = CARD.field("mobile"), CARD.field("monthly_income"), CARD.field("full_name")
    assert comparable(mobile, "০১৭১২-৩৪৫৬৭৮") == comparable(mobile, "+880 1712 345678")
    assert comparable(money, "Tk 1,50,000/-") == comparable(money, "150000")
    assert comparable(name, "KARIM  Hossain") == comparable(name, "Karim Hossain")
    assert comparable(name, "Karim Hossain") != comparable(name, "Karim Hossein")
    assert comparable(name, "  ") is None
