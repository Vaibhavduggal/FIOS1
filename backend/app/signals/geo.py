"""Tiny gazetteer: place names in headlines -> coordinates, for items without GDELT geo."""

from __future__ import annotations

import re

PLACES: dict[str, tuple[float, float, str]] = {
    # chokepoints / regions first (more specific)
    "strait of hormuz": (26.57, 56.25, "IR"), "hormuz": (26.57, 56.25, "IR"),
    "red sea": (20.0, 38.5, "YE"), "bab el-mandeb": (12.6, 43.4, "YE"), "suez": (30.0, 32.55, "EG"),
    "gaza": (31.42, 34.36, "IS"), "kashmir": (34.08, 74.8, "IN"), "ladakh": (34.15, 77.58, "IN"),
    "galwan": (34.75, 78.2, "IN"), "arunachal": (28.2, 94.7, "IN"), "pahalgam": (34.01, 75.31, "IN"),
    # Indian states / cities
    "delhi": (28.61, 77.21, "IN"), "mumbai": (19.08, 72.88, "IN"), "chennai": (13.08, 80.27, "IN"),
    "kolkata": (22.57, 88.36, "IN"), "bengaluru": (12.97, 77.59, "IN"), "bangalore": (12.97, 77.59, "IN"),
    "hyderabad": (17.39, 78.49, "IN"), "ahmedabad": (23.02, 72.57, "IN"), "pune": (18.52, 73.86, "IN"),
    "gujarat": (22.26, 71.19, "IN"), "odisha": (20.95, 85.1, "IN"), "kerala": (10.85, 76.27, "IN"),
    "tamil nadu": (11.13, 78.66, "IN"), "andhra": (15.91, 79.74, "IN"), "west bengal": (22.99, 87.85, "IN"),
    "maharashtra": (19.75, 75.71, "IN"), "assam": (26.2, 92.94, "IN"), "uttarakhand": (30.07, 79.02, "IN"),
    "himachal": (31.1, 77.17, "IN"), "rajasthan": (27.02, 74.22, "IN"), "uttar pradesh": (26.85, 80.95, "IN"),
    "bihar": (25.1, 85.31, "IN"), "punjab": (31.15, 75.34, "IN"), "karnataka": (15.32, 75.71, "IN"),
    "jammu": (32.73, 74.86, "IN"),
    # countries
    "india": (22.0, 79.0, "IN"), "pakistan": (30.38, 69.35, "PK"), "china": (35.86, 104.2, "CH"),
    "united states": (39.8, -98.6, "US"), "u.s.": (39.8, -98.6, "US"),
    "america": (39.8, -98.6, "US"), "washington": (38.9, -77.04, "US"), "trump": (38.9, -77.04, "US"),
    "wall street": (40.71, -74.01, "US"),
    "russia": (61.5, 105.3, "RS"), "moscow": (55.76, 37.62, "RS"), "ukraine": (48.38, 31.17, "UP"),
    "iran": (32.43, 53.69, "IR"), "israel": (31.05, 34.85, "IS"), "saudi": (23.89, 45.08, "SA"),
    "opec": (24.47, 54.37, "AE"), "uae": (23.42, 53.85, "AE"), "dubai": (25.2, 55.27, "AE"),
    "qatar": (25.35, 51.18, "QA"), "iraq": (33.22, 43.68, "IZ"), "yemen": (15.55, 48.52, "YM"),
    "houthi": (15.35, 44.2, "YM"), "lebanon": (33.85, 35.86, "LE"), "syria": (34.8, 38.99, "SY"),
    "turkey": (38.96, 35.24, "TU"), "egypt": (26.82, 30.8, "EG"),
    "japan": (36.2, 138.25, "JA"), "south korea": (35.9, 127.77, "KS"), "taiwan": (23.7, 120.96, "TW"),
    "bangladesh": (23.68, 90.36, "BG"), "sri lanka": (7.87, 80.77, "CE"), "nepal": (28.39, 84.12, "NP"),
    "myanmar": (21.91, 95.96, "BM"), "afghanistan": (33.94, 67.71, "AF"),
    "indonesia": (-0.79, 113.92, "ID"), "malaysia": (4.21, 101.98, "MY"), "singapore": (1.35, 103.82, "SN"),
    "vietnam": (14.06, 108.28, "VM"), "australia": (-25.27, 133.78, "AS"),
    "united kingdom": (55.38, -3.44, "UK"), "britain": (55.38, -3.44, "UK"), "london": (51.51, -0.13, "UK"),
    "europe": (50.11, 8.68, "EU"), "european union": (50.85, 4.35, "EU"), "germany": (51.17, 10.45, "GM"),
    "france": (46.23, 2.21, "FR"), "brazil": (-14.24, -51.93, "BR"), "canada": (56.13, -106.35, "CA"),
    "mexico": (23.63, -102.55, "MX"), "venezuela": (6.42, -66.59, "VE"), "nigeria": (9.08, 8.68, "NI"),
    "south africa": (-30.56, 22.94, "SF"), "libya": (26.34, 17.23, "LY"),
}

_PATTERNS = [
    (re.compile(r"\b" + re.escape(k) + (r"\b" if k[-1].isalnum() else ""), re.I), v) for k, v in PLACES.items()
]


def locate(text: str) -> tuple[float, float, str] | None:
    """Return (lat, lng, country) of the first (most specific) place found."""
    for pat, val in _PATTERNS:
        if pat.search(text):
            return val
    return None
