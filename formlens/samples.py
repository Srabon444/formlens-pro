import argparse
import json
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .config import ROOT
from .forms import FORMS, Form

FONTS = Path("/usr/share/fonts/truetype")
PRINT = FONTS / "dejavu/DejaVuSans.ttf"
PRINT_BOLD = FONTS / "dejavu/DejaVuSans-Bold.ttf"
INK = FONTS / "liberation/LiberationSans-Italic.ttf"
BANGLA = FONTS / "noto/NotoSansBengali-Regular.ttf"
TO_BANGLA = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")
WIDTH, HEIGHT = 1240, 1754

FIRST = [
    "Rahim",
    "Karim",
    "Nusrat",
    "Farhana",
    "Tanvir",
    "Sabrina",
    "Imran",
    "Ayesha",
    "Mahmud",
    "Sharmin",
    "Arif",
    "Tahmina",
    "Rakib",
    "Jannat",
    "Sajid",
    "Lamia",
]
LAST = ["Uddin", "Hossain", "Ahmed", "Islam", "Rahman", "Chowdhury", "Akter", "Sarkar", "Talukder", "Mia"]
AREAS = [
    "House 12, Road 5, Dhanmondi, Dhaka 1205",
    "Flat 4B, 27 Lake Circus, Kalabagan, Dhaka 1205",
    "House 8, Sector 7, Uttara, Dhaka 1230",
    "14/2 Green Road, Panthapath, Dhaka 1215",
    "Holding 33, Jamal Khan Road, Chattogram 4000",
    "Village Charpara, Mymensingh Sadar 2200",
    "House 41, Block C, Bashundhara R/A, Dhaka 1229",
    "22 Zindabazar, Sylhet 3100",
]
JOBS = [
    ("Software Engineer", "Northwind Tech Ltd"),
    ("Teacher", "Green Valley School"),
    ("Doctor", "City Care Hospital"),
    ("Accountant", "Delta Traders"),
    ("Business Owner", None),
    ("Pharmacist", "Lifeline Pharma"),
    ("Civil Engineer", "Padma Builders"),
]
RELATIONS = ["Wife", "Husband", "Son", "Daughter", "Mother", "Father", "Brother"]


def font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return ImageFont.load_default(size)


def person(rng: random.Random) -> dict[str, str | None]:
    first, last = rng.choice(FIRST), rng.choice(LAST)
    year = rng.randint(1965, 2001)
    born = (rng.randint(1, 28), rng.randint(1, 12), year)
    style = rng.choice(["slash", "dash", "named"])
    if style == "slash":
        dob = f"{born[0]:02d}/{born[1]:02d}/{year}"
    elif style == "dash":
        dob = f"{born[0]:02d}-{born[1]:02d}-{year}"
    else:
        month = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][born[1] - 1]
        dob = f"{born[0]} {month} {year}"
    nid = rng.choice([str(year) + "".join(rng.choices("0123456789", k=13)), "".join(rng.choices("0123456789", k=10))])
    mobile = "01" + rng.choice("3456789") + "".join(rng.choices("0123456789", k=8))
    mobile = rng.choice([mobile, f"+880 {mobile[1:5]}-{mobile[5:]}", f"{mobile[:5]}-{mobile[5:]}"])
    email = rng.choice([f"{first.lower()}.{last.lower()}@example.com", None])
    return {
        "full_name": f"{first} {last}",
        "father_name": f"{rng.choice(FIRST[::2])} {last}",
        "mother_name": f"{rng.choice(FIRST[1::2])} {rng.choice(LAST)}",
        "date_of_birth": dob,
        "nid_number": nid,
        "mobile": mobile,
        "email": email,
        "present_address": rng.choice(AREAS),
    }


def money(rng: random.Random, amount: int) -> str:
    lakh = (
        f"{amount:,}" if amount < 100000 else f"{amount // 100000},{(amount % 100000) // 1000:02d},{amount % 1000:03d}"
    )
    return rng.choice([str(amount), f"Tk {lakh}/-", f"BDT {lakh}", f"{lakh}"])


def make_values(form: Form, rng: random.Random, index: int) -> tuple[dict, list[str], set[str]]:
    values, planted, bangla = person(rng), [], set()
    if form.key == "credit_card":
        job, employer = rng.choice(JOBS)
        income = rng.choice([45000, 60000, 85000, 120000, 150000, 250000])
        limit = rng.choice([income, income * 2, income * 3])
        values |= {
            "profession": job,
            "employer": employer,
            "monthly_income": money(rng, income),
            "card_type": rng.choice(["Classic", "Gold", "Platinum"]),
            "requested_limit": money(rng, limit),
        }
        if index % 6 == 2:
            values["requested_limit"] = money(rng, income * 8)
            planted.append("requested_limit")
    else:
        account = rng.choice(["Savings", "Current"])
        deposit = rng.choice([1000, 5000, 20000, 50000]) if account == "Savings" else rng.choice([10000, 25000, 100000])
        values |= {
            "account_type": account,
            "initial_deposit": money(rng, deposit),
            "nominee_name": f"{rng.choice(FIRST)} {rng.choice(LAST)}",
            "nominee_relation": rng.choice(RELATIONS),
        }
        if index % 6 == 3:
            values["account_type"], values["initial_deposit"] = "Current", money(rng, 2000)
            planted.append("initial_deposit")
    if index % 6 == 1:
        values["mobile"] = values["mobile"].replace("-", "").replace(" ", "")[:-2]
        planted.append("mobile")
    if index % 6 == 4:
        values["father_name"] = None
        planted.append("father_name")
    if index % 4 == 0:
        bangla.add(rng.choice(["mobile", "nid_number"]))
    return values, planted, bangla


def draw_form(form: Form, values: dict, bangla: set[str], rng: random.Random) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), "#fbfaf6")
    d = ImageDraw.Draw(image)
    d.rectangle((0, 0, WIDTH, 130), fill="#1f3a8a")
    d.text((60, 32), "DEMO BANK PLC", font=font(PRINT_BOLD, 44), fill="white")
    d.text((62, 88), "Specimen form · synthetic data for testing only", font=font(PRINT, 20), fill="#c7d2fe")
    d.text((60, 165), form.label.upper(), font=font(PRINT_BOLD, 34), fill="#111827")
    d.text((60, 212), "Please write in BLOCK letters. Dates as DD/MM/YYYY.", font=font(PRINT, 20), fill="#4b5563")
    label_font, ink_font, bangla_font = font(PRINT, 21), font(INK, 30), font(BANGLA, 28)
    y = 270
    step = (HEIGHT - 420 - y) // len(form.fields)
    for f in form.fields:
        d.text((60, y + 8), f.label, font=label_font, fill="#374151")
        if f.choices:
            x = 400
            for choice in f.choices:
                d.rectangle((x, y + 6, x + 30, y + 36), outline="#374151", width=2)
                if values.get(f.key) == choice:
                    d.line((x + 5, y + 11, x + 25, y + 31), fill="#1e3a8a", width=4)
                    d.line((x + 25, y + 11, x + 5, y + 31), fill="#1e3a8a", width=4)
                d.text((x + 42, y + 8), choice, font=label_font, fill="#374151")
                x += 230
        else:
            d.line((400, y + 42, WIDTH - 60, y + 42), fill="#9ca3af", width=2)
            value = values.get(f.key)
            if value:
                if f.key in bangla:
                    d.text((410 + rng.randint(0, 20), y), value.translate(TO_BANGLA), font=bangla_font, fill="#1e3a8a")
                else:
                    d.text((410 + rng.randint(0, 20), y + 4), value, font=ink_font, fill="#1e3a8a")
        y += step
    d.line((60, HEIGHT - 200, 460, HEIGHT - 200), fill="#9ca3af", width=2)
    d.text((60, HEIGHT - 190), "Applicant's signature", font=label_font, fill="#374151")
    d.line((780, HEIGHT - 200, WIDTH - 60, HEIGHT - 200), fill="#9ca3af", width=2)
    d.text((780, HEIGHT - 190), "For bank use only", font=label_font, fill="#374151")
    image = image.rotate(rng.uniform(-1.2, 1.2), resample=Image.BICUBIC, fillcolor="#f3f2ee", expand=False)
    return image.filter(ImageFilter.GaussianBlur(0.6))


def generate(seed: int, out: Path, count: int = 12) -> list[dict]:
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    manifest = []
    for i in range(count):
        form = FORMS["credit_card" if i % 2 == 0 else "account_opening"]
        values, planted, bangla = make_values(form, rng, i)
        image = draw_form(form, values, bangla, rng)
        ext = ["jpg", "png", "pdf"][i % 3]
        name = f"{i + 1:02d}-{form.key}.{ext}"
        if ext == "jpg":
            image.save(out / name, "JPEG", quality=82)
        elif ext == "png":
            image.convert("L").save(out / name, "PNG", optimize=True)
        else:
            image.save(out / name, "PDF", resolution=150)
        truth = {
            "file": name,
            "form_type": form.key,
            "fields": values,
            "planted_errors": planted,
            "bangla_digits": sorted(bangla),
        }
        manifest.append(truth)
    (out / "truth.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m formlens.samples")
    parser.add_argument("--seed", type=int, default=2)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    out = args.out or ROOT / "samples" / f"seed-{args.seed}"
    generate(args.seed, out)
    print(f"wrote 12 forms to {out}")


if __name__ == "__main__":
    main()
