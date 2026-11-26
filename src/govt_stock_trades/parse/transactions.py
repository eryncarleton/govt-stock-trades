"""Parse OGE Form 278-T (Periodic Transaction Report) PDFs into rows.

Electronic (Integrity.gov) 278-Ts have a text layer with a table:
    #  DESCRIPTION  TYPE  DATE  NOTIFICATION RECEIVED OVER 30 DAYS AGO  AMOUNT
Scanned reports (e.g. some presidential filings) need OCR first; OCR text is noisier,
so type matching is fuzzy and every row keeps its raw text for checking.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber

AMOUNT = r"(?:Over\s+\$[\d,]+|\$[\d,]+\s*[-–—]\s*\$[\d,]+|None\s*\(or less than \$[\d,]+\))"
TYPE = r"(?:Purch\w*|Sa[l1]e?\w*(?:\s*\(\s*partial\s*\))?|Exch\w*)"
DATE = r"\d{1,2}/\d{1,2}/\d{2,4}"

ROW = re.compile(
    rf"^\s*(?P<num>\d{{1,4}})\s+(?P<desc>.*?)\s*(?P<type>{TYPE})\s+(?P<date>{DATE})"
    rf"\s+(?:(?P<late>Yes|No)\s+)?(?P<amount>{AMOUNT})\s*$",
    re.I,
)
# Row whose description sits on other lines: "12 Sale 03/04/2025 No $1,001 - $15,000"
NOISE = re.compile(
    r"(\bpage \d+( of \d+)?\s*$|filer'?s name|^over 30 days ago$|^#?\s*description\b|notification|^transactions?$|data revised|"
    r"office of government ethics|certification|summary of contents|^comments?$|"
    r"^\s*\d+\s+of\s+\d+\s*$|electronically signed|^part \d|endnotes?)",
    re.I,
)
NOT_TICKERS = {"IRA", "LLC", "LP", "INC", "USD", "ETF", "REIT", "SEP", "UTMA", "UGMA", "HSA",
               "TSP", "DC", "SP", "FKA", "AKA", "NA", "II", "III", "IV", "LTD", "PLC",
               "EIF",                       # "excepted investment fund" column on the form
               "I", "DE", "DEL", "NEW", "NY", "NJ", "CA", "TX", "FL",   # state-of-incorporation / location tags
               "ADR", "ADS", "CL", "COM", "GO", "MTG", "REV", "BDS"}
# "(AVGO)" or, when the closing parenthesis was cut off, "(AVGO" at the end of the description.
TICKER = re.compile(r"\(([A-Z][A-Z0-9.\-]{0,6})(?:\)|\s*$)")

# Text that isn't part of the asset name: form boilerplate, endnotes, the next section of the form.
TRAILING_JUNK = re.compile(
    r"\s*(?:RECEIVED OVER 30 DAYS AGO|The 278-T discloses|\bTransactions \d+\s|\b\d\.\s*(?:Liabilities|Gifts|Filer'?s Positions)"
    r"|OGE Fo\w+ 278).*$", re.I | re.S)
# An individual bond, note or bill: no ticker, no stock price. Bond *funds* and ETFs do have tickers.
BOND = re.compile(
    r"\b(?:BONDS?|BDS|NOTES?|DEBENTURES?|CUSIP|T-?BILLS?|TREASURY BILLS?|MUNI|GO BOS|DUE)\b|\d\s*%", re.I)
FUND = re.compile(r"\b(?:ETFs?|FUNDS?|FD|PORTFOLIO|INDEX|ADMIRAL|INVESTOR|INSTITUTIONAL|TRUST)\b|Exchange-?\s*Traded",
                  re.I)


@dataclass
class Txn:
    line_no: int
    description: str
    txn_type: str
    txn_date: str | None
    late_notification: int | None
    amount_label: str
    amount_low: int | None
    amount_high: int | None
    ticker: str | None
    raw_text: str
    extra_lines: list[str] = field(default_factory=list, repr=False)
    extension_days: int | None = None     # from an endnote: "Transactions 3  30-day extension received"


# Filing date and extensions, from the signature block and endnotes of electronic (Integrity.gov) reports.
SIGNED = re.compile(r"electronically signed on (\d{1,2}/\d{1,2}/\d{4})", re.I)
FILING_EXTENSION = re.compile(r"received an? (\d+)[\s-]*day filing extension", re.I)
ROW_EXTENSION = re.compile(r"Transactions?\s+(\d+)\s+(\d+)[\s-]*day extension", re.I)


def filing_dates(text: str) -> tuple[str | None, int | None]:
    """(date the filer signed = filed the report, days of filing extension granted) from the report text."""
    m = SIGNED.search(text)
    e = FILING_EXTENSION.search(text)
    return (iso_date(m.group(1)) if m else None), (int(e.group(1)) if e else None)


def normalize_type(t: str) -> str:
    t = t.lower().replace("1", "l")
    if t.startswith("purch"):
        return "Purchase"
    if t.startswith("exch"):
        return "Exchange"
    if "partial" in t:
        return "Sale (Partial)"
    return "Sale"


def iso_date(mdy: str) -> str | None:
    try:
        m, d, y = (int(x) for x in mdy.split("/"))
    except ValueError:
        return None
    y = y + 2000 if y < 100 else y
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return None
    return f"{y:04d}-{m:02d}-{d:02d}"


def parse_amount(label: str) -> tuple[int | None, int | None]:
    nums = [int(n.replace(",", "")) for n in re.findall(r"\$([\d,]+)", label)]
    low_label = label.lower()
    if low_label.startswith("over") and nums:
        return nums[0] + 1, None
    if low_label.startswith("none") and nums:
        return 0, nums[0] - 1
    if len(nums) >= 2:
        return nums[0], nums[1]
    return None, None


def clean_description(desc: str) -> str:
    return TRAILING_JUNK.sub("", desc).strip()


def is_bond(desc: str) -> bool:
    return bool(BOND.search(desc)) and not FUND.search(desc)


def find_ticker(desc: str) -> str | None:
    desc = clean_description(desc)
    if is_bond(desc):
        return None
    for t in reversed(TICKER.findall(desc)):
        if t not in NOT_TICKERS and not t.isdigit():
            return t
    return None


WRAPPED = re.compile(r"\$[\d,]+\s*[-–—]\s*$")      # "... $250,001 -" with the top of the range on the next line
RANGE_END = re.compile(r"^(?P<text>.*?)\s*(?P<amt>\$[\d,]+)\s*$")


def join_wrapped_amounts(lines: list[str]) -> list[str]:
    """Rejoin amount ranges split over two lines. The next line can also carry the rest of the
    description ("ETF (USHY) $500,000"); that text is kept as its own line, after the row."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        m = RANGE_END.match(lines[i + 1]) if i + 1 < len(lines) and WRAPPED.search(line) else None
        if m and not ROW.match(lines[i + 1]):
            out.append(f"{line} {m['amt']}")
            if m["text"]:
                out.append(m["text"])
            i += 2
            continue
        out.append(line)
        i += 1
    return out


def parse_text(text: str) -> list[Txn]:
    rows: list[Txn] = []
    pending: list[str] = []  # lines seen since the last row (may be continuations)
    lines = [re.sub(r"\s+", " ", raw).strip() for raw in text.splitlines()]
    lines = join_wrapped_amounts([ln for ln in lines if ln and not NOISE.search(ln)])
    for line in lines:
        m = ROW.match(line)
        if not m:
            pending.append(line)
            continue
        # Lines between rows: they continue the previous row's description, unless this
        # row has an empty description, in which case they belong to this row.
        desc = m["desc"].strip()
        if not desc and pending:
            desc = " ".join(pending)
        elif rows and pending:
            rows[-1].extra_lines.extend(pending)
        pending = []
        low, high = parse_amount(m["amount"])
        late = m["late"]
        rows.append(Txn(
            line_no=int(m["num"]), description=desc, txn_type=normalize_type(m["type"]),
            txn_date=iso_date(m["date"]),
            late_notification=None if late is None else int(late.lower() == "yes"),
            amount_label=re.sub(r"\s+", " ", m["amount"]), amount_low=low, amount_high=high,
            ticker=None, raw_text=line,
        ))
    if rows and pending:
        rows[-1].extra_lines.extend(pending)
    for r in rows:
        if r.extra_lines:
            r.description = (r.description + " " + " ".join(r.extra_lines)).strip()
            r.raw_text += "\n" + "\n".join(r.extra_lines)
        r.description = clean_description(r.description) or r.description
        r.ticker = find_ticker(r.description)
    return rows


def extract_text(pdf: Path) -> tuple[str, int]:
    with pdfplumber.open(pdf) as doc:
        pages = [p.extract_text(layout=False) or "" for p in doc.pages]
    return "\n".join(pages), len(pages)


def needs_ocr(text: str, n_pages: int) -> bool:
    return len(text.strip()) < 80 * max(n_pages, 1)


def ocr(pdf: Path) -> Path | None:
    """OCR with ocrmypdf if installed (needs Tesseract). Returns the OCR'd copy."""
    if not shutil.which("ocrmypdf"):
        return None
    out = pdf.with_name(pdf.stem + ".ocr.pdf")
    if not out.exists():
        subprocess.run(["ocrmypdf", "--skip-text", "--quiet", str(pdf), str(out)], check=True)
    return out


def parse_pdf(pdf: Path, allow_ocr: bool = True) -> tuple[list[Txn], dict]:
    text, n = extract_text(pdf)
    meta = {"n_pages": n, "ocr_used": 0}
    if needs_ocr(text, n):
        ocred = ocr(pdf) if allow_ocr else None
        if not ocred:
            meta["status"] = "needs_ocr"
            return [], meta
        text, _ = extract_text(ocred)
        meta["ocr_used"] = 1
    rows = parse_text(text)
    meta["signed_date"], meta["extension_days"] = filing_dates(text)
    row_ext = {int(n): int(d) for n, d in ROW_EXTENSION.findall(text)}
    for r in rows:
        r.extension_days = row_ext.get(r.line_no)
    meta["status"] = "ok" if rows else "no_rows"
    return rows, meta
