"""Country centre points and names for the default country (#5), from countries.csv (countryinfo data, MIT)."""

from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path

EXTRA_NAMES = {"aotearoa": "NZ", "nz": "NZ", "uk": "GB", "england": "GB", "scotland": "GB", "wales": "GB",
               "usa": "US", "united states of america": "US", "america": "US"}


@lru_cache(maxsize=1)
def table() -> dict[str, tuple[str, float, float]]:
    """{code: (name, lat, lon)}."""
    out = {}
    with open(Path(__file__).with_name("countries.csv"), encoding="utf-8") as fh:
        for r in csv.DictReader(line for line in fh if not line.startswith("#")):
            out[r["code"]] = (r["name"], float(r["lat"]), float(r["lon"]))
    return out


def code_of(text: str | None) -> str | None:
    """'NZ', 'nz', 'New Zealand', 'Aotearoa' -> 'NZ'; None when unknown or blank."""
    t = str(text or "").strip()
    if not t:
        return None
    if t.upper() in table():
        return t.upper()
    low = t.lower()
    if low in EXTRA_NAMES:
        return EXTRA_NAMES[low]
    for code, (name, _, _) in table().items():
        if name.lower() == low:
            return code
    return None


def name_of(code: str | None) -> str:
    return table()[code][0] if code in table() else ""


def centre(code: str) -> tuple[float, float]:
    _, lat, lon = table()[code]
    return lat, lon


def labels() -> dict[str, str]:
    """For the settings form: {code: 'New Zealand (NZ)'}, sorted by name."""
    return {c: f"{n} ({c})" for c, (n, _, _) in sorted(table().items(), key=lambda kv: kv[1][0])}
