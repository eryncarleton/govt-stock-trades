"""SQLite storage. One file (data/disclosures.db) the app, Datasette or pandas can read."""
from __future__ import annotations

import os
import sqlite3
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# GOVT_STOCK_TRADES_DB points the hosted app (deploy/Dockerfile.cloudrun) at its baked-in copy.
DB_PATH = Path(os.environ.get("GOVT_STOCK_TRADES_DB") or ROOT / "data" / "disclosures.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS filings (
    id            INTEGER PRIMARY KEY,
    source        TEXT NOT NULL,          -- oge_pas | oge_collection | whitehouse
    filer_name    TEXT NOT NULL,          -- "Last, First"
    agency        TEXT,
    position      TEXT,
    level         TEXT,
    role_group    TEXT,                   -- from config/subjects.yaml; NULL = not a subject
    label         TEXT,
    report_type   TEXT,                   -- 278-T | Annual 278 | Nominee 278 | ...
    url           TEXT,
    doc_date      TEXT,                   -- ISO date from file name or index
    request_only  INTEGER DEFAULT 0,      -- listed by OGE but needs a Form 201 request
    local_path    TEXT,
    sha256        TEXT,
    downloaded_at TEXT,
    parse_status  TEXT,                   -- ok | no_rows | needs_ocr | error:...
    n_pages       INTEGER,
    ocr_used      INTEGER DEFAULT 0,
    parsed_at     TEXT,
    signed_date   TEXT,                   -- e-signature date in the report = date filed (electronic reports)
    extension_days INTEGER,               -- "Filer received a N day filing extension"
    prior_admin   INTEGER DEFAULT 0,      -- 1 = prior administration's official, not a subject (roles.py)
    UNIQUE (source, url, filer_name, label)
);

CREATE TABLE IF NOT EXISTS transactions (
    id                 INTEGER PRIMARY KEY,
    filing_id          INTEGER NOT NULL REFERENCES filings(id) ON DELETE CASCADE,
    line_no            INTEGER,
    filer_name         TEXT,
    description        TEXT,
    ticker             TEXT,
    ticker_source      TEXT,              -- filing | name | override (see tickers.py)
    txn_type           TEXT,              -- Purchase | Sale | Sale (Partial) | Exchange
    txn_date           TEXT,              -- ISO
    late_notification  INTEGER,           -- "notification received over 30 days ago" = Yes
    amount_label       TEXT,
    amount_low         INTEGER,
    amount_high        INTEGER,
    filed_date         TEXT,              -- filing's signed_date, else its index date (doc_date)
    filed_date_source  TEXT,              -- signature | index
    days_to_report     INTEGER,           -- filed_date - txn_date when both known (and not negative)
    extension_days     INTEGER,           -- filing extension granted, for the report or this row
    late_filing        INTEGER,           -- 1 = filed more than 45 days (+ extension) after the trade; NULL = dates unknown
    days_late          INTEGER,           -- days past that deadline; NULL when not late
    raw_text           TEXT
);

CREATE INDEX IF NOT EXISTS ix_txn_date   ON transactions(txn_date);
CREATE INDEX IF NOT EXISTS ix_txn_ticker ON transactions(ticker);
CREATE INDEX IF NOT EXISTS ix_txn_filer  ON transactions(filer_name);

CREATE VIRTUAL TABLE IF NOT EXISTS transactions_fts USING fts5(
    description, filer_name, ticker, content='transactions', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS txn_ai AFTER INSERT ON transactions BEGIN
  INSERT INTO transactions_fts(rowid, description, filer_name, ticker)
  VALUES (new.id, new.description, new.filer_name, new.ticker);
END;
CREATE TRIGGER IF NOT EXISTS txn_ad AFTER DELETE ON transactions BEGIN
  INSERT INTO transactions_fts(transactions_fts, rowid, description, filer_name, ticker)
  VALUES ('delete', old.id, old.description, old.filer_name, old.ticker);
END;
"""


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    for table, cols in ADDED_COLUMNS.items():   # databases created before these columns existed
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols:
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    return con


ADDED_COLUMNS = {
    "filings": [("signed_date", "TEXT"), ("extension_days", "INTEGER"), ("prior_admin", "INTEGER DEFAULT 0")],
    "transactions": [("ticker_source", "TEXT"), ("filed_date", "TEXT"), ("filed_date_source", "TEXT"),
                     ("extension_days", "INTEGER"), ("late_filing", "INTEGER"), ("days_late", "INTEGER")],
}


def upsert_filing(con: sqlite3.Connection, f, role_group: str | None) -> None:
    d = asdict(f)
    d["role_group"] = role_group
    d["request_only"] = int(d["request_only"])
    d.pop("doc_year", None)
    con.execute(
        """INSERT INTO filings (source, filer_name, agency, position, level, role_group, label,
                                report_type, url, doc_date, request_only)
           VALUES (:source, :filer_name, :agency, :position, :level, :role_group, :label,
                   :report_type, :url, :doc_date, :request_only)
           ON CONFLICT (source, url, filer_name, label) DO UPDATE SET
               agency=excluded.agency, position=excluded.position, level=excluded.level,
               role_group=excluded.role_group, report_type=excluded.report_type,
               doc_date=COALESCE(excluded.doc_date, filings.doc_date)""",
        d,
    )
