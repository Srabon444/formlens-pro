import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from .forms import Form

BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
MONTH_NAMES = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
MONTHS = {name: n for n, full in enumerate(MONTH_NAMES, start=1) for name in (full, full[:3])} | {"sept": 9}
NUMERIC_DATE = re.compile(r"^(\d{1,2})([/.\-])(\d{1,2})\2(\d+)$", re.ASCII)
ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$", re.ASCII)
NAMED_DATE = re.compile(r"^(\d{1,2})[\s\-]+([A-Za-z]{3,9})\.?[\s\-,]+(\d+)$", re.ASCII)
MONEY_AFFIX = re.compile(r"(?i)^(?:taka|bdt|tk\.?|৳)?\s*(.*?)\s*(?:/-|taka|bdt|tk\.?|৳)?$")
MONEY = re.compile(r"^(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,2})?$", re.ASCII)
MAX_MONEY = Decimal("999999999.99")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
PHONE = re.compile(r"^01[3-9]\d{8}$", re.ASCII)
DHAKA = timedelta(hours=6)
AGE_LIMITS = {"credit_card": (21, 65), "account_opening": (18, 100)}


def dhaka_today() -> date:
    return (datetime.now(UTC) + DHAKA).date()


class Invalid(ValueError):
    pass


@dataclass
class Result:
    values: dict[str, str | None] = field(default_factory=dict)
    errors: dict[str, list[str]] = field(default_factory=dict)
    warnings: dict[str, list[str]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, key: str, message: str) -> None:
        self.errors.setdefault(key, []).append(message)

    def warn(self, key: str, message: str) -> None:
        self.warnings.setdefault(key, []).append(message)


def clean(value: str | None) -> str:
    return " ".join((value or "").translate(BANGLA_DIGITS).split())


def parse_date(text: str) -> date:
    text = text.strip()
    if m := ISO_DATE.match(text):
        y, mo, d = int(m[1]), int(m[2]), int(m[3])
    elif m := NUMERIC_DATE.match(text):
        d, mo, y = int(m[1]), int(m[3]), m[4]
        if len(y) != 4:
            raise Invalid("Write the year with four digits")
        y = int(y)
    elif m := NAMED_DATE.match(text):
        d, mo, y = int(m[1]), MONTHS.get(m[2].lower()), m[3]
        if mo is None:
            raise Invalid("Unknown month")
        if len(y) != 4:
            raise Invalid("Write the year with four digits")
        y = int(y)
    else:
        raise Invalid("Use dd/mm/yyyy")
    try:
        return date(y, mo, d)
    except ValueError as exc:
        raise Invalid("Not a real date") from exc


def age_on(born: date, today: date) -> int:
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def parse_money(text: str) -> Decimal:
    number = MONEY_AFFIX.match(text.strip())[1]
    if not MONEY.match(number):
        raise Invalid("Not an amount")
    amount = Decimal(number.replace(",", ""))
    if amount <= 0 or amount > MAX_MONEY:
        raise Invalid("Amount out of range")
    return amount


def money_text(amount: Decimal) -> str:
    return str(amount.quantize(Decimal(1))) if amount == amount.to_integral() else str(amount.quantize(Decimal("0.01")))


def parse_phone(text: str) -> str:
    digits = re.sub(r"[\s\-.()]", "", text).lstrip("+")
    if not (digits.isascii() and digits.isdigit()):
        raise Invalid("Digits only")
    if digits.startswith("00880"):
        digits = digits[2:]
    if digits.startswith("880"):
        rest = digits[3:]
        if len(rest) == 10:
            digits = "0" + rest
        elif len(rest) == 11 and rest.startswith("0"):
            digits = rest
    if not PHONE.match(digits):
        raise Invalid("Mobile must be 11 digits starting 013-019")
    return digits


def parse_nid(text: str) -> str:
    digits = re.sub(r"[\s\-]", "", text)
    if not (digits.isascii() and digits.isdigit()) or len(digits) not in (10, 13, 17):
        raise Invalid("NID must be 10, 13 or 17 digits")
    return digits


def normalise(kind: str, text: str, choices: tuple[str, ...] = ()) -> str:
    match kind:
        case "date":
            return parse_date(text).isoformat()
        case "money":
            return money_text(parse_money(text))
        case "phone":
            return parse_phone(text)
        case "nid":
            return parse_nid(text)
        case "email":
            if not EMAIL.match(text):
                raise Invalid("Not an email address")
            return text.lower()
        case "choice":
            for choice in choices:
                if choice.casefold() == text.casefold():
                    return choice
            raise Invalid("Must be one of " + ", ".join(choices))
        case "name":
            if not any(c.isalpha() for c in text):
                raise Invalid("Must contain letters")
            return text
        case _:
            return text


def check(form: Form, raw: dict[str, str | None], today: date) -> Result:
    result = Result()
    for f in form.fields:
        text = clean(raw.get(f.key))
        if not text:
            result.values[f.key] = None
            if f.required:
                result.error(f.key, "Required")
            continue
        if len(text) > f.max_len:
            result.error(f.key, f"Longer than {f.max_len} characters")
            result.values[f.key] = None
            continue
        try:
            result.values[f.key] = normalise(f.kind, text, f.choices)
        except Invalid as exc:
            result.values[f.key] = None
            result.error(f.key, str(exc))
    cross_check(form, result, today)
    return result


def cross_check(form: Form, result: Result, today: date) -> None:
    v = result.values
    if v.get("date_of_birth"):
        born = date.fromisoformat(v["date_of_birth"])
        low, high = AGE_LIMITS[form.key]
        if born > today:
            result.error("date_of_birth", "Date is in the future")
        elif not low <= age_on(born, today) <= high:
            result.error("date_of_birth", f"Applicant must be {low} to {high} years old")
        if v.get("nid_number") and len(v["nid_number"]) == 17 and v["nid_number"][:4] != str(born.year):
            result.warn("nid_number", "17-digit NID should start with the birth year")
    income, limit = v.get("monthly_income"), v.get("requested_limit")
    if form.key == "credit_card" and income and limit and Decimal(limit) > 5 * Decimal(income):
        result.error("requested_limit", "Limit cannot exceed 5 x monthly income")
    if form.key == "account_opening":
        minimum = {"Savings": Decimal(500), "Current": Decimal(10000)}.get(v.get("account_type") or "")
        if minimum and v.get("initial_deposit") and Decimal(v["initial_deposit"]) < minimum:
            result.error("initial_deposit", f"{v['account_type']} accounts need at least {money_text(minimum)}")
        if v.get("nominee_name") and v.get("full_name") and v["nominee_name"].casefold() == v["full_name"].casefold():
            result.error("nominee_name", "Nominee cannot be the applicant")
