"""Which state a United States zip code belongs to, from its first three digits (the standard prefix ranges).

Offline and small on purpose: it answers only "is this zip plausible for this state?". A prefix not in the
table answers None (unknown), so it never raises a false alarm. City is not checked: that needs a full zip
database.
"""
_RANGES = {
    "AL": [(350, 369)], "AK": [(995, 999)], "AZ": [(850, 865)], "AR": [(716, 729)], "CA": [(900, 961)],
    "CO": [(800, 816)], "CT": [(60, 69)], "DE": [(197, 199)], "DC": [(200, 200), (202, 205), (569, 569)],
    "FL": [(320, 349)], "GA": [(300, 319), (398, 399)], "HI": [(967, 968)], "ID": [(832, 838)],
    "IL": [(600, 629)], "IN": [(460, 479)], "IA": [(500, 528)], "KS": [(660, 679)], "KY": [(400, 427)],
    "LA": [(700, 714)], "ME": [(39, 49)], "MD": [(206, 219)], "MA": [(10, 27), (55, 55)], "MI": [(480, 499)],
    "MN": [(550, 567)], "MS": [(386, 397)], "MO": [(630, 658)], "MT": [(590, 599)], "NE": [(680, 693)],
    "NV": [(889, 898)], "NH": [(30, 38)], "NJ": [(70, 89)], "NM": [(870, 884)], "NY": [(5, 5), (100, 149)],
    "NC": [(270, 289)], "ND": [(580, 588)], "OH": [(430, 459)], "OK": [(730, 749)], "OR": [(970, 979)],
    "PA": [(150, 196)], "RI": [(28, 29)], "SC": [(290, 299)], "SD": [(570, 577)], "TN": [(370, 385)],
    "TX": [(750, 799), (733, 733), (885, 885)], "UT": [(840, 847)], "VT": [(50, 54), (56, 59)],
    "VA": [(201, 201), (220, 246)], "WA": [(980, 994)], "WV": [(247, 268)], "WI": [(530, 549)],
    "WY": [(820, 831)],
}
_BY_PREFIX = {}
for _state, _ranges in _RANGES.items():
    for _lo, _hi in _ranges:
        for _p in range(_lo, _hi + 1):
            _BY_PREFIX.setdefault(_p, _state)


def state_of_zip(zip_code):
    """The state a 5-digit zip belongs to, or None when unknown."""
    z = (zip_code or "").strip()[:5]
    return _BY_PREFIX.get(int(z[:3])) if len(z) == 5 and z.isdigit() else None


def plausible(zip_code, state):
    """False only when the zip clearly belongs to another state."""
    s = state_of_zip(zip_code)
    return s is None or not state or s == state.upper()
