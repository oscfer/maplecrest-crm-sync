"""Everything specific to the Maplecrest website and its operator, in one place.

To follow another operator, change this module (or set the environment variables below); the scraper,
matcher, classifier and review app stay as they are. Nothing here makes a request.
"""
import os
import re

from bs4 import BeautifulSoup

# ---- the operator ----
SITE_URL = os.environ.get("SITE_URL", "http://127.0.0.1:8001")
# The operator's parent account and the brands it acquired are found in the CRM BY NAME on every run.
OPERATOR_NAME = os.environ.get("MAPLECREST_PARENT_NAME", "Maplecrest Senior Living")
# Brands the operator acquired (About page): Larkspur Care Group (2025), Thistledown Communities (2026).
# ACQUIRED_BRANDS overrides them, separated by ";".
ACQUIRED_BRAND_NAMES = tuple(n.strip() for n in os.environ.get(
    "ACQUIRED_BRANDS", "Larkspur Care Group;Thistledown Communities").split(";") if n.strip())

# The operator's email domain: a contact with it on an account outside the operator hints at a missed link.
EMAIL_DOMAIN = os.environ.get("OPERATOR_EMAIL_DOMAIN", "maplecrestliving.example").lower()

# Website care offering -> CRM care_type value.
CARE_TYPE_MAP = {
    "Short-Term Rehabilitation & Nursing": "Skilled Nursing",
    "Assisted Living": "Assisted Living",
    "Memory Support": "Memory Care",
}

# ---- the website's layout ----
# Pages that link to communities. Directory pages repeat the last page when asked past the end, so paging
# stops on "Page N of N", never on an empty page.
LINK_PAGES = (("/", "home.html"), ("/about", "about.html"))
DIRECTORY_PAGE = "/communities?page={n}"
DIRECTORY_FILE = "communities_page{n}.html"
COMMUNITY_PAGE = "/communities/{slug}"

_SLUG = re.compile(r"^/communities/([^/?#]+)$")


def find_slugs(html):
    """Every community linked from a page."""
    soup = BeautifulSoup(html, "html.parser")
    return {m.group(1) for a in soup.find_all("a", href=True) if (m := _SLUG.match(a["href"]))}


def page_info(html):
    """(this page, last page) of a directory page."""
    m = re.search(r"Page (\d+) of (\d+)", html)
    return (int(m.group(1)), int(m.group(2))) if m else (1, 1)


def parse_community(html, slug):
    """A community page -> its fields (name, street, city, state, zip, care_offerings, phone, administrator)."""
    soup = BeautifulSoup(html, "html.parser")
    fields = {}
    for dt in soup.select("dl.detail dt"):
        fields[dt.get_text(strip=True)] = dt.find_next_sibling("dd")
    if "Address" not in fields or not soup.find("h1"):
        raise ValueError(f"community page for {slug} has no name or address (has the website's layout changed?)")
    addr_lines = [l.strip() for l in fields["Address"].get_text("\n").split("\n") if l.strip()]
    m = re.match(r"(.+),\s*([A-Z]{2})\s+(\d{5})", addr_lines[-1])
    if not m:
        raise ValueError(f"unparseable address for {slug}: {addr_lines}")
    txt = lambda k: fields[k].get_text(strip=True) if k in fields else ""
    return {
        "name": soup.find("h1").get_text(strip=True), "street": addr_lines[0],
        "city": m.group(1).strip(), "state": m.group(2), "zip": m.group(3),
        "care_offerings": [b.get_text(strip=True) for b in fields["Care Offerings"].select(".badge")] if "Care Offerings" in fields else [],
        "phone": txt("Phone"), "administrator": txt("Administrator"),
    }


# ---- what the website says about the operator as a whole (homepage, About page, footer) ----
STATE_CODES = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR", "California": "CA", "Colorado": "CO",
    "Connecticut": "CT", "Delaware": "DE", "Florida": "FL", "Georgia": "GA", "Hawaii": "HI", "Idaho": "ID",
    "Illinois": "IL", "Indiana": "IN", "Iowa": "IA", "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA",
    "Maine": "ME", "Maryland": "MD", "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN",
    "Mississippi": "MS", "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
    "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY", "North Carolina": "NC",
    "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA",
    "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD", "Tennessee": "TN", "Texas": "TX",
    "Utah": "UT", "Vermont": "VT", "Virginia": "VA", "Washington": "WA", "West Virginia": "WV",
    "Wisconsin": "WI", "Wyoming": "WY",
}


def _text(html):
    return BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)


def site_facts(home_html, about_html):
    """What the operator says about itself. Each value is None when the pages do not say it.
      stated_count     homepage: "Today we proudly serve 35 communities"
      states_served    About page: "operates communities across Ohio, Michigan, Indiana, and Pennsylvania" (codes)
      corporate_office footer: "Corporate Office: 400 Maplecrest Way, Columbus, OH" (street, city, state)"""
    home, about = _text(home_html), _text(about_html)
    m = re.search(r"serve (\d+) communities", home)
    count = int(m.group(1)) if m else None
    states = None
    m = re.search(r"communities across ([^.]+)\.", about)
    if m:
        names = [n.strip() for n in re.split(r",|\band\b", m.group(1)) if n.strip()]
        codes = [STATE_CODES.get(n) for n in names]
        states = sorted(c for c in codes if c) if names and all(codes) else None
    office = None
    m = re.search(r"Corporate Office:\s*([^,]+),\s*([^,]+),\s*([A-Z]{2})\b", home or about)
    if m:
        office = {"billing_street": m.group(1).strip(), "billing_city": m.group(2).strip(), "billing_state": m.group(3)}
    return {"stated_count": count, "states_served": states, "corporate_office": office}
