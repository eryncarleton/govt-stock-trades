"""Fill in tickers the filings leave out, by matching the asset name to a list of US-listed securities.

Many 278-Ts name a stock without its ticker ("LILLY ELI & CO", "Dow Inc."). This matches those names
against Nasdaq Trader's symbol directory (every stock and ETF listed on a US exchange), cached in
data/ref/. Individual bonds are never matched (see parse.transactions.is_bond).

Every transaction records where its ticker came from in `ticker_source`:
    filing    the ticker was printed in the filing
    name      matched by name here (check these; `tickers --matched` lists them)
    override  from config/ticker_overrides.yaml, which always wins
Matching is deliberately strict: the words of the name must match a listing's words exactly
(ignoring order and words like INC, CORP, CL), or be contained in exactly one listing's name.
Anything else is left blank and listed by `tickers --unmatched`.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict
from pathlib import Path

import yaml

from . import db
from .parse.transactions import clean_description, is_bond

REF = db.ROOT / "data" / "ref"
OVERRIDES = db.ROOT / "config" / "ticker_overrides.yaml"
LISTS = {
    "nasdaqlisted.txt": "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
    "otherlisted.txt": "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt",
}
MAX_AGE_DAYS = 7

# Words that don't identify a company. Removed from both sides before comparing.
STOP = {"INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "COS", "COMPANIES", "THE", "NEW",
        "CL", "CLASS", "COM", "COMMON", "STOCK", "SHARES", "SHARE", "SHS", "ORDINARY", "ORD", "PLC", "LTD",
        "LIMITED", "NV", "SA", "AG", "LP", "LLC", "L", "P", "AND", "OF", "HOLDINGS", "HLDGS", "HOLDING",
        "GROUP", "GRP", "DEL", "DE", "AMERICAN", "DEPOSITARY", "ADR", "ADS", "UNITS", "REPRESENTING",
        "PAR", "VALUE", "USD", "US", "ETF", "FUND", "TRUST", "SER", "SERIES", "CAPITAL", "STK"}
SHARE_CLASS = re.compile(r"\b(?:CL|CLASS)\s+([A-C])\b")
# Filing / broker abbreviations -> the word used in listing names.
ABBREV = {"INTL": "INTERNATIONAL", "FINL": "FINANCIAL", "SVCS": "SERVICES", "SVC": "SERVICE",
          "MATLS": "MATERIALS", "MGMT": "MANAGEMENT", "BANCSHS": "BANCSHARES", "CTLS": "CONTROLS",
          "ASSOC": "ASSOCIATES", "TECHS": "TECHNOLOGIES", "TECHNOLOGY": "TECHNOLOGIES", "MTRS": "MOTORS",
          "SYS": "SYSTEMS", "PHARMA": "PHARMACEUTICALS", "PHARMACEUTICAL": "PHARMACEUTICALS", "LABS": "LABORATORIES",
          "WHSL": "WHOLESALE", "COMMUNICATIONS": "COMMUNICATION", "INDS": "INDUSTRIES", "RES": "RESOURCES",
          "ENTMT": "ENTERTAINMENT", "PPTYS": "PROPERTIES", "BK": "BANK", "AMER": "AMERICA", "MFG": "MANUFACTURING"}
# Listings that aren't the company's common shares or an ETF.
NOT_COMMON = re.compile(r"warrant|(?<!common )\bunits?\b|\bright|preferred|depositary shares? each|\bnotes?\b|\bdebentures?\b|%"
                        r"|subordinated|\btest\b", re.I)
# Account / owner prefixes on a description: "Spouse's IRA #1: ", "U.S. Brokerage Account: "
PREFIX = re.compile(r"^[^:]{0,60}:\s*")
NOT_COMPANIES = re.compile(r"\bcrypto\b|bitcoin|ethereum|solana|polkadot|polygon|\bLP\b.*\bfund\b|\bfund\b.*\bLP\b"
                           r"|L\.P\.|limited partner|\b529\b|401\(k\)|403\(b\)|457\(b\)|deferred comp|TIAA|CREF"
                           r"|separate acc|savings plan|college invest", re.I)


def _download_lists() -> None:
    import requests
    REF.mkdir(parents=True, exist_ok=True)
    for name, url in LISTS.items():
        path = REF / name
        if path.exists() and time.time() - path.stat().st_mtime < MAX_AGE_DAYS * 86400:
            continue
        print(f"Downloading {url} ...")
        # A plain client name: nasdaqtrader.com answers browser-like ones with a bot check page.
        r = requests.get(url, headers={"User-Agent": "govt-stock-trades/0.1"}, timeout=60)
        r.raise_for_status()
        if not r.text.startswith(("Symbol|", "ACT Symbol|")):
            raise RuntimeError(f"{url} did not return the symbol list (got {r.text[:60]!r})")
        path.write_bytes(r.content)


def _words(name: str) -> frozenset[str]:
    name = name.upper().replace("&", " AND ").replace("'", "")
    name = SHARE_CLASS.sub(" ", re.sub(r"\(.*?\)", " ", name))     # share class is compared separately
    words = re.findall(r"[A-Z0-9]+", name)
    out = set()
    for w in words:
        w = ABBREV.get(w, w)
        if w in STOP or len(w) == 1:          # single letters: "N.V.", "S.A."
            continue
        if len(w) > 3 and w.endswith("S") and not w.endswith("SS"):
            w = w[:-1]                       # PRODUCTS ~ PRODUCT
        if w not in STOP:
            out.add(w)
    return frozenset(out)


def _share_class(name: str) -> str | None:
    m = SHARE_CLASS.search(name.upper())
    return m.group(1) if m else None


def load_listings() -> list[dict]:
    _download_lists()
    rows = []
    for name, sym_col in (("nasdaqlisted.txt", "Symbol"), ("otherlisted.txt", "ACT Symbol")):
        lines = (REF / name).read_text(encoding="utf-8", errors="replace").splitlines()
        header = lines[0].split("|")
        for line in lines[1:]:
            if line.startswith("File Creation Time"):
                continue
            rec = dict(zip(header, line.split("|")))
            sec = rec.get("Security Name", "")
            if rec.get("Test Issue") == "Y" or NOT_COMMON.search(sec):
                continue
            rows.append({"symbol": rec[sym_col], "name": sec, "words": _words(sec.split(" - ")[0]),
                         "cls": _share_class(sec.replace(" - ", " "))})
    return rows


def asset_name(description: str) -> str:
    """The asset's name from a transaction description: no account prefix, footnotes or (TICKER)."""
    d = clean_description(description)
    d = PREFIX.sub("", d) if ":" in d[:62] else d
    return re.sub(r"\s+", " ", re.sub(r"\(.*?\)", " ", d)).strip(" -,.")


FUND_WORDS = re.compile(r"\bETF\b", re.I)   # not "Fund": private funds start with words like "MSD", "RCG"
BARE = re.compile(r"[A-Z]{1,5}")
FUND_OR_ADR = re.compile(r"[A-Z]{4}[XY]")   # mutual fund (...X) or OTC ADR (...Y): not on the exchange lists


class Matcher:
    def __init__(self, listings: list[dict]):
        self.symbols = {r["symbol"] for r in listings}
        self.exact: dict[frozenset, list[dict]] = defaultdict(list)
        for r in listings:
            if r["words"]:
                self.exact[r["words"]].append(r)
        self.listings = [r for r in listings if r["words"]]

    def _pick(self, cands: list[dict], cls: str | None) -> str | None:
        if cls:
            same = [c for c in cands if c["cls"] == cls]
            cands = same or cands
        symbols = {c["symbol"] for c in cands}
        return symbols.pop() if len(symbols) == 1 else None

    def match(self, name: str) -> str | None:
        # The description is just a ticker ("SPY", "GAJPX (Goldman Sachs ...)"), or starts with one
        # before a fund name ("IGPT INVESCO AI ... ETF").
        if BARE.fullmatch(name) and (name in self.symbols or FUND_OR_ADR.fullmatch(name)):
            return name
        first = name.split(" ", 1)[0]
        if first in self.symbols and len(first) >= 3 and FUND_WORDS.search(name):
            return first
        words = _words(name)
        if not words:
            return None
        cls = _share_class(name)
        if words in self.exact:
            return self._pick(self.exact[words], cls)
        # Every word of a 2+ word name appears in exactly one listing's name. (One word is too loose:
        # "Quant" the crypto token would match "Royce Quant Small-Cap Value ETF".)
        if len(words) >= 2:
            cands = [r for r in self.listings if words <= r["words"]]
            return self._pick(cands, cls)
        return None


def load_overrides() -> dict[str, str | None]:
    if not OVERRIDES.exists():
        return {}
    data = yaml.safe_load(OVERRIDES.read_text(encoding="utf-8")) or {}
    return {k.strip().upper(): (v.strip().upper() if isinstance(v, str) else None) for k, v in data.items()}


def assign() -> None:
    """Fill blank tickers by name. Re-running redoes the name matches; filing tickers are never changed."""
    con = db.connect()
    con.execute("UPDATE transactions SET ticker_source='filing' WHERE ticker IS NOT NULL AND ticker_source IS NULL")
    con.execute("UPDATE transactions SET ticker=NULL, ticker_source=NULL WHERE ticker_source IN ('name','override')")
    overrides = load_overrides()
    matcher = Matcher(load_listings())
    rows = con.execute("SELECT id, description FROM transactions WHERE ticker IS NULL").fetchall()
    by_source = defaultdict(int)
    for r in rows:
        name = asset_name(r["description"])
        key = name.upper()
        if key in overrides:
            ticker, source = overrides[key], "override"
        elif is_bond(r["description"]) or NOT_COMPANIES.search(r["description"]):
            continue
        else:
            ticker, source = matcher.match(name), "name"
        if ticker:
            con.execute("UPDATE transactions SET ticker=?, ticker_source=? WHERE id=?", (ticker, source, r["id"]))
            by_source[source] += 1
    con.commit()
    left = con.execute("SELECT COUNT(*) FROM transactions WHERE ticker IS NULL").fetchone()[0]
    print(f"Tickers filled: {by_source['name']} by name, {by_source['override']} from overrides; "
          f"{left} trades still have none (bonds, private funds, crypto, unmatched names).")


def report(matched: bool) -> list[tuple]:
    """matched=True: names matched to tickers (to check). False: names left blank (candidates for overrides)."""
    con = db.connect()
    if matched:
        q = """SELECT ticker, description, COUNT(*) n FROM transactions WHERE ticker_source='name'
               GROUP BY ticker, description ORDER BY ticker"""
        return [(r["ticker"], asset_name(r["description"]), r["n"]) for r in con.execute(q)]
    counts: dict[str, int] = defaultdict(int)
    for r in con.execute("SELECT description FROM transactions WHERE ticker IS NULL"):
        if not is_bond(r["description"]):
            counts[asset_name(r["description"])] += 1
    return sorted(((None, k, v) for k, v in counts.items()), key=lambda x: -x[2])
