"""OGE "PAS Index": filers whose reports OGE posts as direct PDF downloads.

The view is a Lotus Domino database, which answers ?ReadViewEntries&outputformat=JSON.
Top-level entries are categories ("Last, First, Agency, Title"); children are documents
whose only column is an HTML anchor pointing at the PDF.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator

from .. import http

BASE = "https://extapps2.oge.gov"
VIEW = BASE + "/201/Presiden.nsf/PAS+Index"
NAME_SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv"}

_HREF = re.compile(r"href='([^']+)'")
_LABEL = re.compile(r">([^<>]+)</a>")
_DATE_IN_NAME = re.compile(r"(\d{1,2})[.\-](\d{1,2})[.\-](\d{4})")
_YEAR = re.compile(r"(?<!\d)(20\d{2})(?!\d)")


@dataclass
class Filing:
    source: str
    filer_name: str
    agency: str
    position: str
    label: str
    report_type: str
    url: str
    doc_date: str | None  # ISO date parsed from file name / index when present
    level: str = ""  # Executive Schedule level (OGE collection only), e.g. "Level I"
    request_only: bool = False  # True when OGE lists it but you must file Form 201
    doc_year: int | None = None  # fallback when the file name carries only a year


def _text(entry: dict) -> str:
    data = entry.get("entrydata", [{}])[0]
    t = data.get("text", {})
    return t.get("0", "") if isinstance(t, dict) else str(t)


def split_category(cat: str) -> tuple[str, str, str]:
    """'Abizaid, Christine, Office of DNI, Director, NCTC' -> (name, agency, position).

    Position titles can contain commas, agencies rarely do, so: name = first two parts
    (plus a suffix like 'Jr.'), agency = next part, position = the rest.
    """
    parts = [p.strip() for p in cat.split(",")]
    n = 2
    if len(parts) > 2 and parts[2].lower() in NAME_SUFFIXES:
        n = 3
    name = ", ".join(parts[:n])
    agency = parts[n] if len(parts) > n else ""
    position = ", ".join(parts[n + 1:])
    return name, agency, position


def classify(label: str, url: str) -> str:
    s = (label + " " + url).lower()
    if "termination" in s or "278term" in s:      # before the 278-T test: "278TERM" contains "278t"
        return "Termination 278"
    if "278t" in s or "transaction" in s or "278-t" in s:
        return "278-T"
    if "nominee" in s:
        return "Nominee 278"
    if "new entrant" in s:
        return "New Entrant 278"
    if "term" in s:
        return "Termination 278"
    if "annual" in s:
        return "Annual 278"
    if "ethics agreement" in s or "finalea" in s or "ea certification" in s:
        return "Ethics Agreement"
    if "divest" in s:
        return "Certificate of Divestiture"
    return "Other"


def date_from_filename(url: str) -> str | None:
    m = _DATE_IN_NAME.search(url.rsplit("/", 1)[-1])
    if not m:
        return None
    mo, d, y = (int(x) for x in m.groups())
    if 1 <= mo <= 12 and 1 <= d <= 31:
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return None


def fetch() -> Iterator[Filing]:
    s = http.session()
    top = http.get(s, VIEW, params={"ReadViewEntries": "", "outputformat": "JSON", "count": "5000"}).json()
    cats = top.get("viewentry", [])
    for i, cat in enumerate(cats, 1):
        name, agency, position = split_category(_text(cat))
        n_children = int(cat.get("@children", "0"))
        if n_children == 0:
            continue
        r = http.get(s, VIEW, params={
            "ReadViewEntries": "", "outputformat": "JSON", "ExpandView": "",
            "start": cat["@position"], "count": str(n_children + 1),
        }).json()
        for e in r.get("viewentry", []):
            if e.get("@category") or "." not in e.get("@position", ""):
                continue
            html = _text(e)
            href = _HREF.search(html)
            if not href:
                continue
            label_m = _LABEL.search(html)
            label = label_m.group(1).strip() if label_m else ""
            url = BASE + href.group(1) if href.group(1).startswith("/") else href.group(1)
            ym = _YEAR.search(url.rsplit("/", 1)[-1] + " " + label)
            yield Filing("oge_pas", name, agency, position, label, classify(label, url), url,
                         date_from_filename(url), doc_year=int(ym.group(1)) if ym else None)
        print(f"  [{i}/{len(cats)}] {name}", flush=True)
