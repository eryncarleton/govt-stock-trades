"""Daily prices for every traded ticker, and each trade's return before and after it vs. the S&P 500.

  fetch_prices()    Yahoo Finance (yfinance) -> `prices` table, dividend-adjusted closes,
                    from 180 days before the first trade to 180 days after the last (or today).
  compute_returns() -> `trade_returns` table: one row per trade with a ticker.

Returns use calendar days. The price "on" a day is the last close on or before it, so a trade on a
weekend uses Friday's close. A window that hasn't finished yet (e.g. +180 days for a trade last month)
is left empty. The benchmark is SPY with dividends reinvested, matching the dividend-adjusted stock prices.
"""
from __future__ import annotations

import bisect
from datetime import date, timedelta

from . import db

BENCHMARK = "SPY"
OFFSETS = (-180, -90, 90, 180)        # calendar days from the trade date
EARLIEST = "2000-01-01"               # anything before or after today is a typo in the filing
# Filing spelling -> Yahoo Finance symbol, where they differ.
YAHOO = {"BRKB": "BRK-B", "BRKA": "BRK-A", "BFB": "BF-B", "BFA": "BF-A",
         "SQ": "XYZ",    # Block renamed its ticker in 2025
         "MMC": "MRSH",  # Marsh & McLennan, now "Marsh"
         "TMTG": "DJT",  # Trump Media's ticker before its listing
         "APPL": "AAPL"} # misspelled in a filing
CHUNK = 50                            # tickers per Yahoo request

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    ticker    TEXT NOT NULL,         -- as written in the filings (BENCHMARK for the S&P 500)
    date      TEXT NOT NULL,
    adj_close REAL NOT NULL,         -- dividend- and split-adjusted close
    PRIMARY KEY (ticker, date)
);
CREATE TABLE IF NOT EXISTS price_status (
    ticker     TEXT PRIMARY KEY,
    symbol     TEXT,                 -- the Yahoo Finance symbol used
    n_days     INTEGER,
    first_date TEXT,
    last_date  TEXT,
    fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS trade_returns (
    txn_id         INTEGER PRIMARY KEY REFERENCES transactions(id) ON DELETE CASCADE,
    ticker         TEXT,
    txn_date       TEXT,
    price_date     TEXT,             -- the close used for the trade date
    price          REAL,
    ret_m180 REAL, ret_m90 REAL, ret_p90 REAL, ret_p180 REAL,          -- stock: before = trade-date price vs. then
    spx_m180 REAL, spx_m90 REAL, spx_p90 REAL, spx_p180 REAL,          -- S&P 500 (SPY) over the same days
    excess_m180 REAL, excess_m90 REAL, excess_p90 REAL, excess_p180 REAL  -- stock minus S&P 500
);
"""
COLS = {-180: "m180", -90: "m90", 90: "p90", 180: "p180"}


def _con():
    con = db.connect()
    con.executescript(SCHEMA)
    return con


def _today() -> date:
    return date.today()


def _trades(con):
    return con.execute(
        """SELECT id, ticker, txn_date FROM transactions
           WHERE ticker IS NOT NULL AND txn_date BETWEEN ? AND ?""",
        (EARLIEST, _today().isoformat())).fetchall()


def fetch_prices() -> None:
    import pandas as pd
    import yfinance as yf

    con = _con()
    trades = _trades(con)
    if not trades:
        print("No trades with tickers yet. Run `parse` first.")
        return
    dates = [date.fromisoformat(t["txn_date"]) for t in trades]
    start = min(dates) - timedelta(days=max(-o for o in OFFSETS) + 10)   # margin for weekends/holidays
    end = min(max(dates) + timedelta(days=max(OFFSETS) + 1), _today() + timedelta(days=1))
    tickers = sorted({t["ticker"] for t in trades} | {BENCHMARK})
    print(f"Fetching daily prices for {len(tickers)} tickers, {start} to {end} ...")

    now = pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds")
    missing = []
    for i in range(0, len(tickers), CHUNK):
        chunk = tickers[i:i + CHUNK]
        symbols = {YAHOO.get(t, t.replace('.', '-')): t for t in chunk}   # BRK.B -> BRK-B
        data = yf.download(list(symbols), start=start.isoformat(), end=end.isoformat(),
                           auto_adjust=True, progress=False, group_by="column", threads=True)
        close = data["Close"] if "Close" in data else pd.DataFrame()
        if isinstance(close, pd.Series):   # one symbol comes back as a Series
            close = close.to_frame(next(iter(symbols)))
        for sym, ticker in symbols.items():
            s = close[sym].dropna() if sym in close else pd.Series(dtype=float)
            con.execute("DELETE FROM prices WHERE ticker=?", (ticker,))
            con.executemany("INSERT INTO prices (ticker, date, adj_close) VALUES (?,?,?)",
                            [(ticker, d.date().isoformat(), float(v)) for d, v in s.items()])
            con.execute("INSERT OR REPLACE INTO price_status VALUES (?,?,?,?,?,?)",
                        (ticker, sym, len(s), s.index.min().date().isoformat() if len(s) else None,
                         s.index.max().date().isoformat() if len(s) else None, now))
            if s.empty:
                missing.append(ticker)
        con.commit()
        print(f"  {min(i + CHUNK, len(tickers))}/{len(tickers)}")
    found = len(tickers) - len(missing)
    print(f"Prices found for {found} of {len(tickers)} tickers.")
    if missing:
        print("No prices (delisted, private, or not a real ticker):", ", ".join(missing))


def _series(con, ticker):
    rows = con.execute("SELECT date, adj_close FROM prices WHERE ticker=? ORDER BY date", (ticker,)).fetchall()
    return [r[0] for r in rows], [r[1] for r in rows]


def _price_on(series, day: date):
    """Last close on or before `day`, but not more than 7 days earlier (else the ticker wasn't trading)."""
    dates, closes = series
    i = bisect.bisect_right(dates, day.isoformat()) - 1
    if i < 0 or (day - date.fromisoformat(dates[i])).days > 7:
        return None, None
    return dates[i], closes[i]


def _ret(series, a: date, b: date):
    """Return from day a to day b (a < b), or None if either price is missing."""
    _, pa = _price_on(series, a)
    _, pb = _price_on(series, b)
    return pb / pa - 1 if pa and pb else None


def compute_returns() -> None:
    con = _con()
    today = _today()
    spx = _series(con, BENCHMARK)
    if not spx[0]:
        print("No S&P 500 prices yet. Run `prices` first.")
        return
    cache: dict[str, tuple] = {}
    con.execute("DELETE FROM trade_returns")
    n = 0
    for t in _trades(con):
        s = cache.setdefault(t["ticker"], _series(con, t["ticker"]))
        d0 = date.fromisoformat(t["txn_date"])
        pdate, p0 = _price_on(s, d0)
        if p0 is None:
            continue
        row = {"txn_id": t["id"], "ticker": t["ticker"], "txn_date": t["txn_date"], "price_date": pdate, "price": p0}
        for off, c in COLS.items():
            d1 = d0 + timedelta(days=off)
            if d1 > today:
                stock = bench = None                  # window hasn't finished yet
            else:
                a, b = (d1, d0) if off < 0 else (d0, d1)
                stock, bench = _ret(s, a, b), _ret(spx, a, b)
            row[f"ret_{c}"], row[f"spx_{c}"] = stock, bench
            row[f"excess_{c}"] = stock - bench if stock is not None and bench is not None else None
        con.execute(f"INSERT INTO trade_returns ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                    list(row.values()))
        n += 1
    con.commit()
    print(f"Returns computed for {n} trades.")


def _is_money_market(ticker: str) -> bool:
    """Money-market mutual funds have 5-letter symbols ending in XX (e.g. SWVXX); their price barely moves."""
    return len(ticker) == 5 and ticker.endswith("XX")


SALE_TYPES = ("Sale", "Sale (Partial)")


def trade_detail(con, txn_types=SALE_TYPES):
    """One row per trade with returns, joined to who made it. Used by the app and `person_summary`."""
    import pandas as pd
    q = f"""SELECT r.*, t.filer_name, t.txn_type, t.description, t.amount_label, t.amount_low, t.amount_high,
                   t.filed_date, t.late_filing, t.days_late,
                   f.role_group, f.url AS source_pdf
            FROM trade_returns r JOIN transactions t ON t.id = r.txn_id JOIN filings f ON f.id = t.filing_id
            WHERE t.txn_type IN ({','.join('?' * len(txn_types))})"""
    df = pd.read_sql_query(q, con, params=list(txn_types))
    df["money_market"] = df["ticker"].map(_is_money_market)
    # Amount ranges: weight by the midpoint (the low end when the range is open-ended).
    df["weight"] = (df["amount_low"].fillna(0) + df["amount_high"].fillna(df["amount_low"]).fillna(0)) / 2
    return df


def person_summary(df, horizon: int = 90):
    """Per person: how the stocks they traded did over `horizon` days after the trade, vs. the S&P 500."""
    import pandas as pd
    c = COLS[horizon]
    d = df.dropna(subset=[f"excess_{c}"])
    if d.empty:
        return pd.DataFrame()

    def one(g):
        w = g["weight"]
        return pd.Series({
            "role_group": g["role_group"].mode().iat[0] if g["role_group"].notna().any() else None,
            "trades": len(g),
            "tickers": g["ticker"].nunique(),
            "stock_return": g[f"ret_{c}"].mean(),
            "sp500_return": g[f"spx_{c}"].mean(),
            "excess_mean": g[f"excess_{c}"].mean(),
            "excess_median": g[f"excess_{c}"].median(),
            "excess_weighted": (g[f"excess_{c}"] * w).sum() / w.sum() if w.sum() else None,
            "share_lagged_sp500": (g[f"excess_{c}"] < 0).mean(),
        })
    out = d.groupby("filer_name").apply(one, include_groups=False)
    return out.sort_values("trades", ascending=False)
