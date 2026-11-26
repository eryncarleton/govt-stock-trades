"""OGE "Officials' Individual Disclosures Search Collection" — the full index.

This table lists every filing OGE knows about, including the many that are NOT posted
as PDFs ("Request this Document" means you must file OGE Form 201 to get it). It is
rendered client-side with DataTables, so we drive a real browser with Playwright.

Use it to see what exists and what's missing, and to generate Form 201 request lists.

Requires:  pip install playwright && playwright install chromium

NOTE: the page shows a legal notice (5 U.S.C. § 13107(c)) that you must accept. Running
this script clicks it on your behalf, so only run it if you accept those terms.
"""
from __future__ import annotations

import re
from typing import Iterator

from .oge_pas import BASE, Filing, classify

URL = BASE + "/web/oge.nsf/Officials%20Individual%20Disclosures%20Search%20Collection?OpenForm"

_JS_ALL_ROWS = """
() => {
  const out = [];
  try {
    const dt = window.jQuery && jQuery('table').DataTable();
    if (dt && dt.rows) {
      dt.rows().nodes().toArray().forEach(tr => out.push(tr.innerHTML));
      return out;
    }
  } catch (e) {}
  document.querySelectorAll('table tbody tr').forEach(tr => out.push(tr.innerHTML));
  return out;
}
"""


def _cells(row_html: str) -> list[tuple[str, str | None]]:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup("<table><tr>" + row_html + "</tr></table>", "html.parser")
    cells = []
    for td in soup.find_all("td"):
        a = td.find("a", href=True)
        cells.append((td.get_text(" ", strip=True), a["href"] if a else None))
    return cells


def _iso(mdy: str) -> str | None:
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", mdy)
    return f"{m[3]}-{int(m[1]):02d}-{int(m[2]):02d}" if m else None


def fetch(headless: bool = True) -> Iterator[Filing]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        page = browser.new_page()
        page.goto(URL, wait_until="domcontentloaded", timeout=120_000)
        banner = page.get_by_text("By clicking this banner, I affirm", exact=False)
        if banner.count():
            banner.first.click()
        page.wait_for_function(
            "() => !document.body.innerText.includes('Loading disclosure records')",
            timeout=180_000,
        )
        rows = page.evaluate(_JS_ALL_ROWS)
        browser.close()

    for row in rows:
        c = _cells(row)
        if len(c) < 6:
            continue
        (date_added, _), (position, _), (doc_text, href), (name, _), (agency, _), (level, _) = c[:6]
        direct = href if href and "$FILE" in href else None
        url = (BASE + direct) if direct and direct.startswith("/") else (direct or "")
        label = re.sub(r"\(\s*(Request this Document|Contact agency to request)\s*\)", "", doc_text)
        label = re.sub(r"\s+", " ", label).strip()
        yield Filing("oge_collection", name, agency, position, label, classify(label, url), url,
                     _iso(date_added), level=level, request_only=not direct)
