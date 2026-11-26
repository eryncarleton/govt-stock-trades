"""Disclosure explorer.   Run:  streamlit run app/explorer.py"""
from __future__ import annotations

import os
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from govt_stock_trades import prices  # noqa: E402
from govt_stock_trades.db import DB_PATH  # noqa: E402

st.set_page_config(page_title="Disclosure Tracker", layout="wide")


@st.cache_resource
def con() -> sqlite3.Connection:
    if not DB_PATH.exists():
        st.error("No database yet. Run `python -m govt_stock_trades run` first.")
        st.stop()
    if os.environ.get("GOVT_STOCK_TRADES_READONLY"):
        # Hosted: the file is read-only and never changes, so skip locking and journal files.
        return sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro&immutable=1", uri=True, check_same_thread=False)
    return sqlite3.connect(DB_PATH, check_same_thread=False)


def q(sql: str, params=()) -> pd.DataFrame:
    return pd.read_sql_query(sql, con(), params=params)


TXN_SQL = """
SELECT t.txn_date, t.filer_name, f.role_group, f.agency, t.txn_type, t.ticker, t.description,
       t.amount_label, t.amount_low, t.amount_high, t.filed_date, t.days_to_report,
       t.late_filing, t.days_late, t.extension_days, t.late_notification,
       f.url AS source_pdf, t.id
FROM transactions t JOIN filings f ON f.id = t.filing_id
"""

# ---------- sidebar filters ----------
st.sidebar.title("Filters")
groups = q("SELECT DISTINCT role_group FROM filings WHERE role_group IS NOT NULL ORDER BY 1")["role_group"].tolist()
sel_groups = st.sidebar.multiselect("Role group", groups, default=groups)
filers = q("SELECT DISTINCT filer_name FROM transactions ORDER BY 1")["filer_name"].tolist()
sel_filers = st.sidebar.multiselect("Filer", filers)
types = ["Purchase", "Sale", "Sale (Partial)", "Exchange"]
sel_types = st.sidebar.multiselect("Type", types, default=types)
today = date.today()
d_from, d_to = st.sidebar.date_input("Transaction date", (date(2025, 1, 20), today))
min_amt = st.sidebar.select_slider(
    "Minimum amount (range low end)",
    options=[0, 1_001, 15_001, 50_001, 100_001, 250_001, 500_001, 1_000_001, 5_000_001],
    value=0, format_func=lambda v: f"${v:,}")


def filtered(extra_where: str = "", extra_params: tuple = ()) -> pd.DataFrame:
    where, params = ["f.role_group IS NOT NULL", "t.txn_date BETWEEN ? AND ?", "COALESCE(t.amount_low,0) >= ?"], [str(d_from), str(d_to), min_amt]
    if sel_groups:
        where.append(f"f.role_group IN ({','.join('?' * len(sel_groups))})"); params += sel_groups
    if sel_filers:
        where.append(f"t.filer_name IN ({','.join('?' * len(sel_filers))})"); params += sel_filers
    if sel_types:
        where.append(f"t.txn_type IN ({','.join('?' * len(sel_types))})"); params += sel_types
    if extra_where:
        where.append(extra_where); params += list(extra_params)
    return q(TXN_SQL + " WHERE " + " AND ".join(where) + " ORDER BY t.txn_date DESC", params)


LINK = {"source_pdf": st.column_config.LinkColumn("Source PDF", display_text="open"),
        "amount_low": st.column_config.NumberColumn(format="$%d"),
        "amount_high": st.column_config.NumberColumn(format="$%d"),
        "id": None}

tab_search, tab_time, tab_returns, tab_event, tab_gaps = st.tabs(
    ["🔎 Search trades", "📈 Activity over time", "📉 Returns vs. S&P 500", "🎯 Event window",
     "🕳️ Filing gaps & late reports"])

# ---------- search ----------
with tab_search:
    text = st.text_input("Search descriptions, tickers, names (full-text; e.g. `nvidia OR NVDA`, `bond*`)")
    if text:
        try:
            df = filtered("t.id IN (SELECT rowid FROM transactions_fts WHERE transactions_fts MATCH ?)", (text,))
        except Exception:
            st.warning("Search syntax not understood; using a plain substring match.")
            df = filtered("(t.description LIKE ? OR t.ticker LIKE ?)", (f"%{text}%", f"%{text}%"))
    else:
        df = filtered()
    c1, c2, c3 = st.columns(3)
    c1.metric("Trades", f"{len(df):,}")
    c2.metric("Filers", df["filer_name"].nunique())
    c3.metric("Min. value (sum of range lows)", f"${int(df['amount_low'].fillna(0).sum()):,}")
    st.dataframe(df, column_config=LINK, width="stretch", hide_index=True)
    st.download_button("Download CSV", df.to_csv(index=False), "trades.csv", "text/csv")

# ---------- time ----------
with tab_time:
    df = filtered()
    if df.empty:
        st.info("No trades match the filters.")
    else:
        df["week"] = pd.to_datetime(df["txn_date"]).dt.to_period("W").dt.start_time
        by = st.radio("Split by", ["role_group", "filer_name", "txn_type"], horizontal=True)
        pivot = df.pivot_table(index="week", columns=by, values="id", aggfunc="count", fill_value=0)
        st.bar_chart(pivot)
        st.subheader("Most-traded assets")
        top = (df.assign(asset=df["ticker"].fillna(df["description"].str[:60]))
                 .groupby("asset").agg(trades=("id", "count"), filers=("filer_name", "nunique"),
                                       min_value=("amount_low", "sum"))
                 .sort_values("trades", ascending=False).head(50))
        st.dataframe(top, width="stretch")

# ---------- returns vs. S&P 500 ----------
@st.cache_data
def trade_returns(kind: str) -> pd.DataFrame:
    types = prices.SALE_TYPES if kind == "Sales" else ("Purchase",)
    try:
        return prices.trade_detail(con(), types)
    except Exception:          # no `trade_returns` table yet
        return pd.DataFrame()


with tab_returns:
    st.caption(
        "How each stock did in the days after the trade, compared with the S&P 500 over the same days "
        "(SPY, dividends reinvested; stock prices are dividend-adjusted too). **Excess** = stock return − S&P 500 return. "
        "For a **sale**, a negative excess means the stock lagged the market after it was sold. "
        "Trades too recent for the full window, and assets without a market price (bonds, private funds), are left out. "
        "Filers often don't control the timing (managed accounts, divestitures required by an ethics agreement), "
        "so a pattern here is a reason to look closer, not evidence of anything.")
    c1, c2, c3 = st.columns(3)
    kind = c1.radio("Trades", ["Sales", "Purchases"], horizontal=True)
    horizon = c2.radio("Days after the trade", [90, 180], horizontal=True)
    skip_mm = c3.checkbox("Leave out money-market funds", True,
                          help="Their price barely moves, so they always 'lag' the market.")
    df = trade_returns(kind)
    if df.empty:
        st.info("No return data yet. Run `python -m govt_stock_trades prices`.")
    else:
        df = df[(df["txn_date"] >= str(d_from)) & (df["txn_date"] <= str(d_to))
                & (df["amount_low"].fillna(0) >= min_amt)]
        df = df[df["role_group"].notna()]          # subjects only (not the prior administration)
        if sel_groups:
            df = df[df["role_group"].isin(sel_groups)]
        if sel_filers:
            df = df[df["filer_name"].isin(sel_filers)]
        if skip_mm:
            df = df[~df["money_market"]]
        summary = prices.person_summary(df, horizon)
        if summary.empty:
            st.info("No trades with a full window match the filters.")
        else:
            labels = {"stock_return": f"Avg. stock return, {horizon}d", "sp500_return": f"Avg. S&P 500, {horizon}d",
                      "excess_mean": "Avg. excess", "excess_median": "Median excess",
                      "excess_weighted": "Excess, weighted by amount", "share_lagged_sp500": "Share that lagged S&P 500"}
            st.dataframe(summary, width="stretch",
                         column_config={k: st.column_config.NumberColumn(v, format="percent") for k, v in labels.items()})
            st.caption("Weighted by the midpoint of each trade's reported amount range. "
                       "Look at the trade count before reading much into any one person's numbers.")
            st.download_button("Download summary CSV", summary.to_csv(), f"{kind.lower()}_{horizon}d_vs_sp500.csv")

            who = st.selectbox("Trades for one person", summary.index.tolist())
            c = prices.COLS[horizon]
            detail = df[df["filer_name"] == who].sort_values("txn_date")[
                ["txn_date", "ticker", "description", "txn_type", "amount_label", "late_filing", "days_late", "price",
                 "ret_m180", "ret_m90", "ret_p90", "ret_p180", f"spx_{c}", f"excess_{c}", "source_pdf"]]
            st.dataframe(detail, width="stretch", hide_index=True, column_config={
                "price": st.column_config.NumberColumn("Price on trade date", format="$%.2f"),
                "ret_m180": st.column_config.NumberColumn("180d before", format="percent"),
                "ret_m90": st.column_config.NumberColumn("90d before", format="percent"),
                "ret_p90": st.column_config.NumberColumn("90d after", format="percent"),
                "ret_p180": st.column_config.NumberColumn("180d after", format="percent"),
                f"spx_{c}": st.column_config.NumberColumn(f"S&P 500, {horizon}d after", format="percent"),
                f"excess_{c}": st.column_config.NumberColumn(f"Excess, {horizon}d after", format="percent"),
                "source_pdf": st.column_config.LinkColumn("Source PDF", display_text="open")})

# ---------- event window ----------
with tab_event:
    st.caption("Which officials traded an asset shortly before or after a policy event? "
               "Timing alone is not evidence of wrongdoing; check who managed the account and the base rate.")
    c1, c2, c3 = st.columns(3)
    ev_date = c1.date_input("Event date", today - timedelta(days=30), key="ev")
    window = c2.number_input("± days", 1, 365, 30)
    term = c3.text_input("Ticker or keyword", "NVDA")
    lo, hi = ev_date - timedelta(days=int(window)), ev_date + timedelta(days=int(window))
    df = q(TXN_SQL + """ WHERE t.txn_date BETWEEN ? AND ? AND f.role_group IS NOT NULL
           AND (t.ticker = ? OR t.description LIKE ?) ORDER BY t.txn_date""",
           (str(lo), str(hi), term.upper(), f"%{term}%"))
    if not df.empty:
        df["days_from_event"] = (pd.to_datetime(df["txn_date"]) - pd.Timestamp(ev_date)).dt.days
        before = df[df["days_from_event"] < 0]
        st.metric("Trades before event", len(before), help="Purchases before good news / sales before bad news are the pattern to check.")
        st.scatter_chart(df, x="days_from_event", y="amount_low", color="txn_type")
    st.dataframe(df, column_config=LINK, width="stretch", hide_index=True)

# ---------- gaps ----------
with tab_gaps:
    st.subheader("Late filings")
    st.caption("STOCK Act: a 278-T is due within 30 days of the filer being notified of a trade and no later than "
               "45 days after it, plus any extension the filer was granted. `filed_date` is the e-signature date in "
               "the report; scanned reports have none, so those use the date OGE / the White House lists. "
               "`late_notification` is the filer's own box saying they learned of the trade over 30 days later; "
               "it doesn't extend the 45 days.")
    late = filtered("t.late_filing = 1")
    if late.empty:
        st.info("No late filings match the filters.")
    else:
        c1, c2, c3 = st.columns(3)
        c1.metric("Late trades", f"{len(late):,}")
        c2.metric("People", late["filer_name"].nunique())
        c3.metric("Median days late", int(late["days_late"].median()))
        by_person = (late.groupby("filer_name")
                         .agg(late_trades=("id", "size"), reports=("filed_date", "nunique"),
                              median_days_late=("days_late", "median"), max_days_late=("days_late", "max"))
                         .sort_values("late_trades", ascending=False))
        st.dataframe(by_person, width="stretch")
        st.dataframe(late.sort_values("days_late", ascending=False), column_config=LINK, width="stretch",
                     hide_index=True)

    st.subheader("Reports OGE lists but doesn't post (Form 201 request needed)")
    st.caption("Populated by `python -m govt_stock_trades index --sources collection`.")
    req = q("""SELECT doc_date, filer_name, role_group, agency, position, label FROM filings
               WHERE request_only = 1 AND role_group IS NOT NULL ORDER BY doc_date DESC""")
    st.dataframe(req, width="stretch", hide_index=True)

    st.subheader("Parsing problems")
    st.caption("`needs_ocr`: install ocrmypdf + Tesseract, then `python -m govt_stock_trades parse --reparse`.")
    bad = q("""SELECT filer_name, label, parse_status, n_pages, url FROM filings
               WHERE report_type='278-T' AND parse_status NOT IN ('ok') ORDER BY filer_name""")
    st.dataframe(bad, column_config={"url": st.column_config.LinkColumn(display_text="open")},
                 width="stretch", hide_index=True)
