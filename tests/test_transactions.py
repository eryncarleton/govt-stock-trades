from govt_stock_trades.parse.transactions import (
    find_ticker, iso_date, normalize_type, parse_amount, parse_text,
)

INTEGRITY_SAMPLE = """\
Lyon, Andrew - Page 1
Transactions
# DESCRIPTION TYPE DATE NOTIFICATION RECEIVED AMOUNT
OVER 30 DAYS AGO
1 NVIDIA Corporation (NVDA) Purchase 01/06/2025 No $500,001 - $1,000,000
2 Apple Inc. (AAPL) Sale (Partial) 01/15/2025 No $15,001 - $50,000
3 Vanguard Total Stock Market Index Fund Sale 02/03/2025 Yes $1,001 - $15,000
Admiral Shares (VTSAX)
4 MIAMI-DADE CNTY FL WTR & SWR REV BDS 5% Purchase 11/14/2025 No Over $50,000,000
Lyon, Andrew - Page 2
U.S. Office of Government Ethics Certification
"""

OCR_SAMPLE = """\
1 MIAMI-DADE CNTY Fl WTR & SR B 2.610% YIELD Purchose 11/14/2025 No $250,001 - $500,000
2 Broadcom Inc (AVGO) Sa1e 11/20/2025 No $1,001 - $15,000
"""

DESC_BEFORE = """\
Some Fund LP
Class A Units
5 Exchange 03/04/2025 No $15,001 - $50,000
"""


def test_integrity_rows():
    rows = parse_text(INTEGRITY_SAMPLE)
    assert [r.line_no for r in rows] == [1, 2, 3, 4]
    r1, r2, r3, r4 = rows
    assert r1.ticker == "NVDA" and r1.txn_type == "Purchase" and r1.txn_date == "2025-01-06"
    assert (r1.amount_low, r1.amount_high) == (500_001, 1_000_000)
    assert r2.txn_type == "Sale (Partial)" and r2.ticker == "AAPL"
    assert r3.late_notification == 1
    assert "Admiral Shares" in r3.description and r3.ticker == "VTSAX"
    assert r4.amount_low == 50_000_001 and r4.amount_high is None
    assert "Page" not in r4.description


def test_ocr_fuzzy_types():
    rows = parse_text(OCR_SAMPLE)
    assert [r.txn_type for r in rows] == ["Purchase", "Sale"]
    assert rows[1].ticker == "AVGO"


def test_description_on_preceding_lines():
    rows = parse_text(DESC_BEFORE)
    assert len(rows) == 1
    assert rows[0].description == "Some Fund LP Class A Units"
    assert rows[0].txn_type == "Exchange"


def test_helpers():
    assert iso_date("1/6/25") == "2025-01-06"
    assert iso_date("13/40/2025") is None
    assert parse_amount("None (or less than $1,001)") == (0, 1000)
    assert normalize_type("SALE (PARTIAL)") == "Sale (Partial)"
    assert find_ticker("Roth IRA (IRA) holding Tesla (TSLA)") == "TSLA"
    assert find_ticker("Family Trust (LLC)") is None


# Amounts wrapped onto the next line used to merge the following rows into the previous one.
WRAPPED_SAMPLE = """\
1 ALAMOGORDO N MEX MUN SCH DIST NO 001 Sale 05/19/2026 Yes $15,001 - $50,000
GO BDS
2 Alphabet Inc CL A (GOOGL) Sale 06/10/2026 Yes $250,001 -
$500,000
3 Amazon.com (AMZN) Sale 06/10/2026 Yes $250,001 -
$500,000
4 iShares Broad USD High Yield Corporate Bond Purchase 06/18/2025 No $250,001 -
ETF (USHY) $500,000
5 WILLIAMS COS INC (DEL) Sale 04/28/2025 $1,001 - $15,000
6 Broadcom, Inc. (AVGO Sale 02/11/2025 No $1,001 - $15,000
7 Fidelity Government Cash Reserves (FDRXX) Sale 01/10/2025 $1,001 - $15,000
8. Liabilities
1 Bank of America (EIF) credit card
"""


def test_wrapped_amounts_keep_rows_apart():
    rows = parse_text(WRAPPED_SAMPLE)
    assert [r.line_no for r in rows] == [1, 2, 3, 4, 5, 6, 7]
    assert rows[0].description == "ALAMOGORDO N MEX MUN SCH DIST NO 001 GO BDS"
    assert rows[0].ticker is None                           # a municipal bond: no ticker
    assert (rows[1].ticker, rows[1].amount_high) == ("GOOGL", 500_000)
    assert rows[2].ticker == "AMZN"
    assert rows[3].ticker == "USHY"                         # a bond ETF keeps its ticker
    assert rows[3].description.endswith("ETF (USHY)")


def test_not_tickers_and_cut_off_parenthesis():
    rows = {r.line_no: r for r in parse_text(WRAPPED_SAMPLE)}
    assert rows[5].ticker is None                           # (DEL) = incorporated in Delaware
    assert rows[7].ticker == "FDRXX" and "Liabilities" not in rows[7].description
    assert find_ticker("Broadcom, Inc. (AVGO") == "AVGO"


def test_bonds_never_get_tickers():
    for desc in ["Citigroup Inc., bonds (C)", "JPMORGAN CHASE & CO FXD TO 112022 VAR 7.1323% (JPM)",
                 "NEWELL RUBBERMAID INC SENIOR UNSECURED NOTES DUE 09/15/2029 (NWL)",
                 "CUSIP 74514L3F2 PUERTO RICO COM 5.375% GO (PR)", "UNITED STATES TREASURY BILL (T)"]:
        assert find_ticker(desc) is None, desc
    for desc in ["iShares National Muni Bond ETF (MUB)", "PIMCO Active Bond Exchange-Traded Fund (BOND)",
                 "Schwab Short-Term Bond Index Fund (SWSBX)"]:
        assert find_ticker(desc) is not None, desc


def test_filing_dates_from_signature_block():
    from govt_stock_trades.parse.transactions import filing_dates
    text = ("/s/ Bessent, Scott [electronically signed on 07/14/2025 by Bessent, Scott in Integrity.gov] "
            "- Filer received a 30 day filing extension.")
    assert filing_dates(text) == ("2025-07-14", 30)
    assert filing_dates("scanned report, no signature block") == (None, None)


def test_lateness():
    from govt_stock_trades.pipeline import lateness
    assert lateness("2025-01-01", "2025-02-15", None) == {"days_to_report": 45, "late_filing": 0, "days_late": None}
    assert lateness("2025-01-01", "2025-02-16", None) == {"days_to_report": 46, "late_filing": 1, "days_late": 1}
    assert lateness("2025-01-01", "2025-03-01", 30)["late_filing"] == 0          # within 45 + 30 days
    assert lateness("2225-04-04", "2025-05-09", None)["late_filing"] is None     # impossible date: unknown
    assert lateness("2025-01-01", None, None)["late_filing"] is None


def test_termination_reports_are_not_278t():
    from govt_stock_trades.sources.oge_pas import classify
    assert classify("Termination", "https://x/$FILE/David-Turk-2025-278TERM.pdf") == "Termination 278"
    assert classify("278 Transaction (07/14/2025)", "https://x/$FILE/Bessent-07.14.2025-278T.pdf") == "278-T"
