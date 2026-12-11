"""Scrape every location from the operator's website.

Discovery takes the union of community links on the homepage, the About page and every directory page,
because some communities (e.g. Findlay) are linked only from the homepage. Everything specific to this
website (paths, page layout, paging) is in site.py; this module only fetches and walks.
Pages are fetched with plain HTTP requests.
"""
from dataclasses import asdict, dataclass, field
from pathlib import Path

import requests

from . import config, site
from .crm import LiveAccessBlocked

find_slugs, page_info = site.find_slugs, site.page_info


@dataclass
class Location:
    slug: str
    url: str
    name: str
    street: str
    city: str
    state: str
    zip: str
    care_offerings: list = field(default_factory=list)
    phone: str = ""
    administrator: str = ""

    def to_dict(self):
        return asdict(self)


class Locations(list):
    """The locations, plus what the website says about the operator as a whole (site.site_facts)."""
    def __init__(self, items=(), facts=None):
        super().__init__(items)
        self.facts = facts or {}


def parse_detail(html, slug, url=""):
    return Location(slug=slug, url=url, **site.parse_community(html, slug))


def load_snapshot(snapshot_dir):
    """Locations parsed from a saved website snapshot (offline)."""
    web = Path(snapshot_dir, "website")
    pages = sorted((web / "communities").glob("*.html"))
    read = lambda name: (web / name).read_text(encoding="utf-8") if (web / name).exists() else ""
    return Locations([parse_detail(p.read_text(encoding="utf-8"), p.stem, config.SITE_URL + site.COMMUNITY_PAGE.format(slug=p.stem))
                      for p in pages], site.site_facts(read("home.html"), read("about.html")))


def _blocked(url):
    if config.ISOLATED:
        raise LiveAccessBlocked(f"Isolated: no requests to the live website ({url}). Use load_snapshot().")


def _fetch(session, url):
    """One page with plain HTTP requests."""
    _blocked(url)
    r = session.get(url, timeout=config.HTTP_TIMEOUT)
    r.raise_for_status()
    return r.text


def _walk(get, base, out):
    """Every location, reading pages with get(url). With out, saves each page as read."""
    def page(path, name=None):
        html = get(base + path)
        if out and name:
            (out / name).write_text(html, encoding="utf-8")
        return html

    slugs, linking = set(), {}
    for path, name in site.LINK_PAGES:
        linking[name] = page(path, name)
        slugs |= site.find_slugs(linking[name])
    n, last = 1, 1
    while n <= last:    # out-of-range pages return the last page, so stop on "Page N of N"
        html = page(site.DIRECTORY_PAGE.format(n=n), site.DIRECTORY_FILE.format(n=n))
        slugs |= site.find_slugs(html)
        cur, last = site.page_info(html)
        if cur >= last:
            break
        n += 1
    return Locations([parse_detail(page(site.COMMUNITY_PAGE.format(slug=s), f"communities/{s}.html"), s,
                                   base + site.COMMUNITY_PAGE.format(slug=s)) for s in sorted(slugs)],
                     site.site_facts(linking.get("home.html"), linking.get("about.html")))


def scrape(base=None, save_dir=None):
    """Every location on the website. With save_dir, also saves each page as read (a website snapshot in the
    layout load_snapshot() reads)."""
    base = (base or config.SITE_URL).rstrip("/")
    out = Path(save_dir) if save_dir else None
    if out:
        (out / "communities").mkdir(parents=True, exist_ok=True)
    s = requests.Session()
    return _walk(lambda url: _fetch(s, url), base, out)
