"""Held-out annotations and pure matching helpers; importing performs no evaluation."""

import json
import re
from pathlib import Path

GROUND_TRUTH = json.loads((Path(__file__).resolve().parents[1] / "fixtures/ground_truth/held_out.json").read_text(encoding="utf-8"))

EVAL_FIELDS = [
    "recruiting_authority",
    "notice_number",
    "application_start_date",
    "application_end_date",
    "total_vacancies",
    "exam_date",
    "application_fee",
    "age_limit",
    "eligibility",
]

MONTH_MAP = {
    "january": "01", "jan": "01",
    "february": "02", "feb": "02",
    "march": "03", "mar": "03",
    "april": "04", "apr": "04",
    "may": "05",
    "june": "06", "jun": "06",
    "july": "07", "jul": "07",
    "august": "08", "aug": "08",
    "september": "09", "sep": "09", "sept": "09",
    "october": "10", "oct": "10",
    "november": "11", "nov": "11",
    "december": "12", "dec": "12",
}

def canonicalize_single_date(s: str) -> str:
    s = s.strip()
    # Match DD.MM.YYYY or DD/MM/YYYY or DD-MM-YYYY
    m = re.match(r"^(\d{1,2})[\/\.\-](\d{1,2})[\/\.\-](\d{4})$", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"
    # Match DDth Month YYYY
    m = re.match(r"^(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(\d{4})$", s)
    if m:
        d = int(m.group(1))
        mo_str = m.group(2).lower()
        y = int(m.group(3))
        if mo_str in MONTH_MAP:
            return f"{y:04d}-{MONTH_MAP[mo_str]}-{d:02d}"
    return s.lower()

def canonicalize_date_str(val: str) -> str:
    if " to " in val:
        parts = val.split(" to ")
        return f"{canonicalize_single_date(parts[0])} to {canonicalize_single_date(parts[1])}"
    return canonicalize_single_date(val)

def normalize_val(val: str) -> str:
    if not val or val.strip() in ("", "N/A", "None", "null"):
        return "N/A"
    # normalize whitespace, currency spacing, quotes, slashes and lowercase
    v = val.strip().replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    v = re.sub(r"\s+", " ", v).lower()
    v = re.sub(r"\s*/\s*", "/", v)
    v = re.sub(r"(₹|rs\.?|inr)\s*", r"\1 ", v)
    return v

def is_exact_match(gt: str, ext: str) -> bool:
    ngt = normalize_val(gt)
    next_ = normalize_val(ext)
    if ngt == "N/A" and next_ == "N/A":
        return True
    if ngt == "N/A" or next_ == "N/A":
        return False
    # Check date canonicalization
    c_gt = canonicalize_date_str(gt)
    c_ext = canonicalize_date_str(ext)
    if c_gt == c_ext:
        return True
    # Check exact equality or direct sub-string token match
    return ngt == next_ or ngt in next_ or next_ in ngt
