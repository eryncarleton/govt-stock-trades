"""Index -> download -> parse. Every step is resumable and skips work already done."""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timezone
from pathlib import Path

from . import db, http, roles
from .parse import transactions

RAW = db.ROOT / "data" / "raw"
SOURCES = ("pas", "whitehouse", "collection")
# Reports with a transactions table. Termination reports (278e) recap the final period's trades;
# only 278-Ts have a filing deadline per trade, so only they get late-filing fields.
TXN_REPORTS = ("278-T", "Termination 278")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def index(sources=("pas", "whitehouse")) -> None:
    con = db.connect()
    cfg = roles.load()
    for name in sources:
        if name == "pas":
            from .sources import oge_pas as mod
        elif name == "whitehouse":
            from .sources import whitehouse as mod
        elif name == "collection":
            from .sources import oge_collection as mod
        else:
            raise SystemExit(f"unknown source {name!r}; choose from {SOURCES}")
        print(f"Indexing {name} ...")
        n = 0
        for f in mod.fetch():
            if not roles.in_window(f.doc_date, cfg, f.doc_year):
                continue
            grp = roles.role_group(f.position, f.agency, f.level, f.filer_name, cfg)
            db.upsert_filing(con, f, grp)
            n += 1
        con.commit()
        print(f"  {n} filings stored from {name}")
    _mark_prior_admin(con, cfg)


def _mark_prior_admin(con, cfg) -> None:
    names = roles.mark_prior_admin(con, cfg)
    print(f"  {len(names)} prior-administration officials excluded (`roles --prior` lists them)")


def apply_roles() -> None:
    con = db.connect()
    cfg = roles.load()
    rows = con.execute("SELECT id, position, agency, level, filer_name FROM filings").fetchall()
    for r in rows:
        con.execute("UPDATE filings SET role_group=? WHERE id=?",
                    (roles.role_group(r["position"], r["agency"], r["level"], r["filer_name"], cfg), r["id"]))
    con.commit()
    print(f"Re-applied roles to {len(rows)} filings")
    _mark_prior_admin(con, cfg)


def prior_admin_list() -> list:
    con = db.connect()
    return con.execute(
        """SELECT f.filer_name, MAX(f.position) position, MAX(f.agency) agency,
                  MAX(CASE WHEN f.report_type='Termination 278' THEN COALESCE(f.signed_date, f.doc_date) END) "left",
                  (SELECT COUNT(*) FROM transactions t WHERE t.filer_name = f.filer_name) n
           FROM filings f WHERE f.prior_admin = 1 GROUP BY f.filer_name ORDER BY "left", f.filer_name""").fetchall()


def unmatched() -> list[tuple]:
    con = db.connect()
    return con.execute(
        """SELECT position, agency, COUNT(*) n FROM filings WHERE role_group IS NULL
           GROUP BY position, agency ORDER BY n DESC""").fetchall()


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("_")[:150]


def download(report_types=TXN_REPORTS, all_filers=False, limit: int | None = None) -> None:
    con = db.connect()
    q = "SELECT * FROM filings WHERE url != '' AND request_only = 0 AND local_path IS NULL"
    params: list = []
    if report_types:
        q += f" AND report_type IN ({','.join('?' * len(report_types))})"
        params += list(report_types)
    if not all_filers:
        q += " AND role_group IS NOT NULL"
    rows = con.execute(q, params).fetchall()[:limit]
    print(f"Downloading {len(rows)} PDFs ...")
    s = http.session()
    for i, r in enumerate(rows, 1):
        dest = RAW / r["source"] / (_slug(r["filer_name"]) + "__" + _slug(r["url"].rsplit("/", 1)[-1]))
        if not dest.name.lower().endswith(".pdf"):
            dest = dest.with_suffix(".pdf")
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = http.get(s, r["url"]).content
        except Exception as e:  # keep going; record the failure
            print(f"  [{i}/{len(rows)}] FAILED {r['url']}: {e}")
            con.execute("UPDATE filings SET parse_status=? WHERE id=?", (f"error:download {e}"[:200], r["id"]))
            continue
        if not data.startswith(b"%PDF"):
            print(f"  [{i}/{len(rows)}] not a PDF: {r['url']}")
            con.execute("UPDATE filings SET parse_status='error:not_pdf' WHERE id=?", (r["id"],))
            continue
        dest.write_bytes(data)
        con.execute("UPDATE filings SET local_path=?, sha256=?, downloaded_at=? WHERE id=?",
                    (str(dest.relative_to(db.ROOT)), hashlib.sha256(data).hexdigest(), _now(), r["id"]))
        con.commit()
        print(f"  [{i}/{len(rows)}] {r['filer_name']}: {dest.name}")
    con.commit()


def _days_between(later: str | None, earlier: str | None) -> int | None:
    try:
        return (date.fromisoformat(later) - date.fromisoformat(earlier)).days  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


# STOCK Act: a 278-T is due within 30 days of the filer being notified of a transaction and no later
# than 45 days after it. "Notification received over 30 days ago" explains a filing 31-45 days out; it
# doesn't move the 45-day limit. Only a granted extension does.
DEADLINE_DAYS = 45


def lateness(txn_date: str | None, filed_date: str | None, extension_days: int | None) -> dict:
    """days_to_report, late_filing (1/0, None when a date is missing or impossible) and days_late."""
    days = _days_between(filed_date, txn_date)
    if days is None or days < 0:          # negative: a typo in a date
        return {"days_to_report": None, "late_filing": None, "days_late": None}
    allowed = DEADLINE_DAYS + (extension_days or 0)
    late = days > allowed
    return {"days_to_report": days, "late_filing": int(late), "days_late": days - allowed if late else None}


def parse(reparse=False, allow_ocr=True) -> None:
    con = db.connect()
    q = f"SELECT * FROM filings WHERE local_path IS NOT NULL AND report_type IN {TXN_REPORTS}"
    if not reparse:
        q += " AND parsed_at IS NULL"
    rows = con.execute(q).fetchall()
    print(f"Parsing {len(rows)} transaction reports ...")
    for r in rows:
        pdf = db.ROOT / r["local_path"]
        try:
            txns, meta = transactions.parse_pdf(pdf, allow_ocr=allow_ocr)
        except Exception as e:
            con.execute("UPDATE filings SET parse_status=?, parsed_at=? WHERE id=?",
                        (f"error:{e}"[:200], _now(), r["id"]))
            continue
        con.execute("DELETE FROM transactions WHERE filing_id=?", (r["id"],))
        # Filing date: the e-signature date in the report; scanned reports have none, so use the index date.
        filed, filed_src = (meta.get("signed_date"), "signature") if meta.get("signed_date") else \
                           (r["doc_date"], "index" if r["doc_date"] else None)
        for t in txns:
            ext = max(meta.get("extension_days") or 0, t.extension_days or 0) or None
            late = lateness(t.txn_date, filed, ext) if r["report_type"] == "278-T" else \
                {"days_to_report": None, "late_filing": None, "days_late": None}
            con.execute(
                """INSERT INTO transactions (filing_id, line_no, filer_name, description, ticker,
                       txn_type, txn_date, late_notification, amount_label, amount_low, amount_high,
                       days_to_report, raw_text, ticker_source,
                       filed_date, filed_date_source, extension_days, late_filing, days_late)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (r["id"], t.line_no, r["filer_name"], t.description, t.ticker, t.txn_type,
                 t.txn_date, t.late_notification, t.amount_label, t.amount_low, t.amount_high,
                 late["days_to_report"], t.raw_text, "filing" if t.ticker else None,
                 filed, filed_src, ext, late["late_filing"], late["days_late"]))
        con.execute("""UPDATE filings SET parse_status=?, n_pages=?, ocr_used=?, parsed_at=?,
                              signed_date=?, extension_days=? WHERE id=?""",
                    (meta["status"], meta["n_pages"], meta["ocr_used"], _now(),
                     meta.get("signed_date"), meta.get("extension_days"), r["id"]))
        con.commit()
        print(f"  {r['filer_name']}: {len(txns)} rows ({meta['status']})")
    _mark_prior_admin(con, roles.load())   # uses the trade dates just parsed


def stats() -> None:
    con = db.connect()
    print("Filings by role group / type:")
    for r in con.execute("""SELECT COALESCE(role_group,'(not a subject)') g, report_type, COUNT(*) n,
                                   SUM(request_only) req, SUM(local_path IS NOT NULL) dl
                            FROM filings GROUP BY g, report_type ORDER BY g, n DESC"""):
        print(f"  {r['g']:<22} {r['report_type']:<22} {r['n']:>5}  downloaded {r['dl']:>4}  request-only {r['req'] or 0:>4}")
    print("\nParse status:")
    for r in con.execute("SELECT parse_status, COUNT(*) n FROM filings WHERE parse_status IS NOT NULL GROUP BY 1"):
        print(f"  {r['parse_status']:<30} {r['n']}")
    n = con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    print(f"\nTransactions parsed: {n}")
