"""Offline end-to-end test: fake HTTP responses shaped like the live sites (Nov 2026)."""
import json
from pathlib import Path

import pytest

from govt_stock_trades import db, http, pipeline, roles
from govt_stock_trades.sources import oge_pas, whitehouse

CATS = {"viewentry": [
    {"@position": "1", "@children": "2", "@category": "true",
     "entrydata": [{"text": {"0": "Zeldin, Lee, Environmental Protection Agency, Administrator"}}]},
    {"@position": "2", "@children": "1", "@category": "true",
     "entrydata": [{"text": {"0": "Abizaid, Christine, Office of Director of National Intelligence, Director, National Counterterrorism Center"}}]},
]}
CHILD = lambda pos, unid, fname, label: {  # noqa: E731
    "@position": pos, "@unid": unid,
    "entrydata": [{"text": {"0": f"[<div><a href='/201/Presiden.nsf/PAS+Index/{unid}/$FILE/{fname}'><img alt='download pdf'>{label}</a></div>]"}}]}
EXPANDED = {
    "1": {"viewentry": [CATS["viewentry"][0],
                        CHILD("1.1", "AAA", "Lee-Zeldin-10.19.2026-278T.pdf", "278 Transaction"),
                        CHILD("1.2", "BBB", "Lee-Zeldin-2026-278.pdf", "Annual (2026)")]},
    "2": {"viewentry": [CATS["viewentry"][1],
                        CHILD("2.1", "CCC", "Christine-Abizaid-2024-278ANNTERM.pdf", "Annual Term")]},
}
WH_HTML = """<html><body>
<details><summary>Transaction Reports</summary>
<a href="https://www.whitehouse.gov/wp-content/uploads/2025/11/Wiles-Susie-Periodic-Transaction-Report–-06.13.25.pdf">Wiles, Susie – Periodic Transaction Report– 06.13.25</a>
<a href="https://www.whitehouse.gov/wp-content/uploads/2026/11/President-Donald-J.-Trump-Periodic-Transaction-Report-09.17.26.pdf">President Donald J. Trump Periodic Transaction Report 09.17.26</a>
<a href="https://www.whitehouse.gov/wp-content/uploads/2026/04/Zinberg-Joel-Periodic-Transaction-Report-10.10.25.pdf">Zinberg Joel – Periodic Transaction Report – 10.10.25</a>
</details></body></html>"""


def make_pdf(path: Path) -> bytes:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(str(path), pagesize=letter)
    y = 740
    for line in ["Zeldin, Lee - Page 1", "Transactions",
                 "# DESCRIPTION TYPE DATE NOTIFICATION RECEIVED OVER 30 DAYS AGO AMOUNT",
                 "1 NVIDIA Corporation (NVDA) Sale 09/02/2026 No $15,001 - $50,000",
                 "2 Exxon Mobil Corp (XOM) Purchase 09/15/2026 Yes $1,001 - $15,000"]:
        c.drawString(40, y, line); y -= 16
    c.save()
    return path.read_bytes()


class Resp:
    def __init__(self, data=None, text="", content=b""):
        self._d, self.text, self.content = data, text, content
    def json(self):
        return self._d


@pytest.fixture
def env(tmp_path, monkeypatch):
    pdf_bytes = make_pdf(tmp_path / "sample.pdf")

    def fake_get(s, url, params=None, **kw):
        if "PAS+Index" in url and url.endswith(".pdf"):
            return Resp(content=pdf_bytes)
        if "PAS+Index" in url:
            if params and "ExpandView" in params:
                return Resp(json.loads(json.dumps(EXPANDED[params["start"]])))
            return Resp(CATS)
        if url == whitehouse.URL:
            return Resp(text=WH_HTML)
        if url.endswith(".pdf"):
            return Resp(content=pdf_bytes)
        raise AssertionError(url)

    monkeypatch.setattr(http, "get", fake_get)
    dbfile = tmp_path / "t.db"
    monkeypatch.setattr(pipeline.db, "connect", lambda path=dbfile: db.__dict__["_real_connect"](path))
    monkeypatch.setattr(pipeline, "RAW", tmp_path / "raw")
    monkeypatch.setattr(db, "ROOT", tmp_path)
    monkeypatch.setattr(pipeline.db, "ROOT", tmp_path)
    return dbfile


db._real_connect = db.connect  # keep a handle before monkeypatching


def test_split_category():
    assert oge_pas.split_category("Smith, John, Jr., Department of State, Secretary") == \
        ("Smith, John, Jr.", "Department of State", "Secretary")
    assert oge_pas.split_category("Abizaid, Christine, Office of DNI, Director, NCTC") == \
        ("Abizaid, Christine", "Office of DNI", "Director, NCTC")


def test_wh_labels():
    assert whitehouse.parse_label("Zinberg Joel – Periodic Transaction Report – 10.10.25")[0] == "Zinberg, Joel"
    assert whitehouse.parse_label("President Donald J. Trump Periodic Transaction Report 09.17.26")[0] == "Trump, Donald J"


def test_roles():
    rg = roles.role_group
    assert rg("Secretary", "Department of Labor", "", "x") == "Cabinet"
    assert rg("Secretary", "Department of The Navy", "Level II", "x") == "Agency Heads"
    assert rg("Administrator", "Environmental Protection Agency", "Level II", "x") == "Cabinet"
    assert rg("Deputy Secretary", "Department of the Treasury", "", "x") == "Deputy Secretaries"
    assert rg("Ambassador to Sweden", "Department of State", "", "x") is None
    assert rg("Staff Secretary", "White House Office", "", "x") == "White House Staff"
    assert rg("", "White House Office", "", "Trump, Donald J") == "President & VP"


def test_end_to_end(env):
    pipeline.index(("pas", "whitehouse"))
    con = db._real_connect(env)
    f = {r["filer_name"]: dict(r) for r in con.execute("SELECT * FROM filings")}
    # Abizaid's 2024 report predates `since` and is dropped
    assert "Abizaid, Christine" not in f
    assert f["Zeldin, Lee"]["role_group"] == "Cabinet"
    assert f["Wiles, Susie"]["role_group"] == "White House Staff"
    assert f["Trump, Donald J"]["role_group"] == "President & VP"

    pipeline.download(("278-T",))
    pipeline.parse()
    rows = con.execute("SELECT * FROM transactions WHERE filer_name='Zeldin, Lee' ORDER BY line_no").fetchall()
    assert [r["ticker"] for r in rows] == ["NVDA", "XOM"]
    assert rows[1]["late_notification"] == 1
    assert rows[0]["days_to_report"] == 47  # 2026-09-02 -> 2026-10-19
    hits = con.execute("SELECT COUNT(*) FROM transactions_fts WHERE transactions_fts MATCH 'nvidia'").fetchone()[0]
    assert hits >= 1


def test_prior_administration_rule():
    import sqlite3
    from govt_stock_trades import db as dbmod, roles as rolesmod
    con = sqlite3.connect(":memory:")
    con.executescript(dbmod.SCHEMA)
    for table, cols in dbmod.ADDED_COLUMNS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols:
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    filings = [  # filer, report type, signed date
        ("Biden, Official", "Termination 278", "2025-01-15"),                      # left: excluded
        ("Trump, Appointee", "Termination 278", "2026-03-01"),                     # left, but was nominated
        ("Trump, Appointee", "Nominee 278", "2024-12-01"),
        ("Staff, WhiteHouse", "Termination 278", "2026-05-01"),                    # left, no pre-2025 filing
        ("Holdover, Reappointed", "Termination 278", "2025-01-10"),                # kept via config
    ]
    for i, (name, typ, signed) in enumerate(filings):
        con.execute("INSERT INTO filings (source, filer_name, report_type, url, label, signed_date) VALUES "
                    "('oge_pas', ?, ?, ?, ?, ?)", (name, typ, f"u{i}", typ, signed))
    cfg = {"since": "2025-01-20", "prior_administration": {"reappointed": ["Holdover, Reappointed"]}}
    assert rolesmod.prior_admin_filers(con, cfg) == {"Biden, Official"}
