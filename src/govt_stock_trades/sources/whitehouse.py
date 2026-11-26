"""whitehouse.gov/disclosures: White House Office staff reports, posted as PDF links
inside collapsible sections ("Financial Disclosure Reports", "Transaction Reports", ...).

Link text looks like "Lyon, Andrew – Periodic Transaction Report – 07.07.25" or
"President Donald J. Trump Periodic Transaction Report 09.17.26".
"""
from __future__ import annotations

import re
from typing import Iterator

from bs4 import BeautifulSoup

from .. import http
from .oge_pas import Filing

URL = "https://www.whitehouse.gov/disclosures/"
_DATE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{2,4})")
_TRUMP = re.compile(r"President Donald J\. Trump", re.I)


def _iso(text: str) -> str | None:
    m = _DATE.search(text)
    if not m:
        return None
    mo, d, y = m.groups()
    y = int(y)
    y = y + 2000 if y < 100 else y
    try:
        return f"{y:04d}-{int(mo):02d}-{int(d):02d}"
    except ValueError:
        return None


def parse_label(text: str) -> tuple[str, str]:
    """Return (filer_name, report_label)."""
    text = re.sub(r"\s+", " ", text).strip()
    if _TRUMP.search(text):
        return "Trump, Donald J", _TRUMP.sub("", text).strip()
    parts = re.split(r"\s*[–—-]\s+|\s+[–—-]\s*", text, maxsplit=1)
    name = parts[0].strip()
    if "," not in name:  # "Bresso Gineen – ..." -> "Bresso, Gineen"
        bits = name.split()
        if len(bits) == 2:
            name = f"{bits[0]}, {bits[1]}"
    return name, (parts[1].strip() if len(parts) > 1 else text)


def _section_type(heading: str, label: str) -> str:
    h = (heading + " " + label).lower()
    if "transaction" in h:
        return "278-T"
    if "waiver" in h:
        return "Waiver"
    if "termination" in h:
        return "Termination 278"
    if "new entrant" in h:
        return "New Entrant 278"
    if "annual" in h:
        return "Annual 278"
    if "financial disclosure" in h:
        return "278e (unspecified)"
    return "Other"


def fetch() -> Iterator[Filing]:
    s = http.session()
    soup = BeautifulSoup(http.get(s, URL).text, "html.parser")
    seen = set()
    for details in soup.find_all("details"):
        summary = details.find("summary")
        heading = summary.get_text(" ", strip=True) if summary else ""
        for a in details.find_all("a", href=True):
            href = a["href"]
            if not href.lower().endswith(".pdf") or href in seen:
                continue
            seen.add(href)
            text = a.get_text(" ", strip=True)
            name, label = parse_label(text)
            yield Filing("whitehouse", name, "White House Office", "", label,
                         _section_type(heading, label), href, _iso(text))
    if not seen:
        # Page layout changed: fall back to every PDF link on the page.
        for a in soup.find_all("a", href=True):
            if a["href"].lower().endswith(".pdf"):
                name, label = parse_label(a.get_text(" ", strip=True))
                yield Filing("whitehouse", name, "White House Office", "", label,
                             _section_type("", label), a["href"], _iso(label))
