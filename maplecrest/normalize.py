"""Normalization so that '3485 West Northgate Street' and '3485 W Northgate St' compare equal."""
import re
from difflib import SequenceMatcher

_ABBREV = {
    "street": "st", "avenue": "ave", "av": "ave", "road": "rd", "drive": "dr", "boulevard": "blvd",
    "lane": "ln", "pk": "pike", "pke": "pike", "court": "ct", "place": "pl", "parkway": "pkwy",
    "highway": "hwy", "circle": "cir", "terrace": "ter", "square": "sq", "trail": "trl",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northwest": "nw", "northeast": "ne", "southwest": "sw", "southeast": "se",
    "saint": "st",
}


def norm_street(s):
    toks = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower()).split()
    return " ".join(_ABBREV.get(t, t) for t in toks)


def street_number(s):
    m = re.match(r"\s*(\d+)", s or "")
    return m.group(1) if m else ""


def zip5(z):
    return re.sub(r"\D", "", z or "")[:5]


def is_po_box(s):
    return bool(re.match(r"\s*p\.?\s*o\.?\s*box\b", (s or "").lower()))


def digits(s):
    return re.sub(r"\D", "", s or "")


def us_phone(s):
    """A phone in the CRM's format, (555) 123-4567; '' if it is not a 10-digit US number (a leading 1 is dropped)."""
    d = digits(s)
    d = d[1:] if len(d) == 11 and d.startswith("1") else d
    return f"({d[:3]}) {d[3:6]}-{d[6:]}" if len(d) == 10 else ""


def collapse(s):
    return " ".join((s or "").split())


_NAME_SWAPS = [("&", " and "), ("centre", "center"), ("rehab ", "rehabilitation "), ("health care", "healthcare")]


def norm_name(s):
    s = (s or "").lower()
    for a, b in _NAME_SWAPS:
        s = s.replace(a, b)
    toks = re.sub(r"[^a-z0-9 ]", " ", s).split()
    return " ".join(t for t in toks if t not in {"the", "of", "at", "and"})


def name_similarity(a, b):
    return SequenceMatcher(None, norm_name(a), norm_name(b)).ratio()
