# Disclosure Tracker

Scrape, parse and explore the public financial disclosures (OGE Form 278e and 278-T)
of senior U.S. executive-branch officials: Cabinet, deputy secretaries, agency heads and
White House staff.

```
 OGE PAS Index (JSON) ─┐
 whitehouse.gov PDFs ──┼─► filings table ─► download 278-T PDFs ─► parse ─► transactions table ─► Streamlit app
 OGE full index (opt.)─┘        (SQLite: data/disclosures.db, full-text search included)
```

## Setup

### With Docker (recommended)

Needs Docker Desktop. From the project folder:

```bash
docker compose build                                          # first time, and after requirements.txt changes
docker compose run --rm app python -m govt_stock_trades run   # index + download + parse
docker compose up -d                                          # explorer at http://localhost:8502
```

The project folder is mounted into the container, so downloads land on your computer as usual:
PDFs in `data/raw/`, the database in `data/disclosures.db`. Any command in the table below works as
`docker compose run --rm app python -m govt_stock_trades <command>`. Stop the app with `docker compose stop`.
Port 8502 leaves 8501 free for fair-lending; pick another with `APP_PORT=8510 docker compose up -d`.

### Without Docker

```bash
python -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows (PowerShell):
.venv\Scripts\Activate.ps1

pip install -r requirements.txt
pip install -e .            # makes `python -m govt_stock_trades` work from anywhere
```

In VS Code: open the folder, choose the `.venv` interpreter when prompted, and install the
recommended extensions. The Run & Debug panel has launch configs for the pipeline and the app.

## Use

```bash
python -m govt_stock_trades run          # index + download 278-Ts for subjects + parse + tickers + prices
python -m govt_stock_trades stats        # what you have
streamlit run app/explorer.py             # explore it
```

Step by step:

| Command | What it does |
|---|---|
| `index` | Pulls the OGE PAS Index and whitehouse.gov/disclosures into the `filings` table |
| `index --sources collection` | Also loads OGE's *full* index with a headless browser (needs Playwright). It includes reports OGE lists but doesn't post ("Request this Document") |
| `roles --unmatched` | Shows positions that didn't match any group in `config/subjects.yaml` |
| `roles --apply` | Re-tags filings after you edit `config/subjects.yaml` |
| `roles --prior` | Lists the prior (Biden) administration's officials left out of the analysis. The rule and the `reappointed` / `also_exclude` lists are in `config/subjects.yaml` |
| `download --types 278-T "Annual 278"` | Downloads PDFs for subjects (add `--all-filers` for everyone) |
| `parse [--reparse]` | Extracts 278-T transactions into `transactions` |
| `tickers` | Fills in tickers the filings leave out, by matching company names to Nasdaq's list of US-listed securities (cached in `data/ref/`). Individual bonds never get one. `--matched` lists the name matches to check, `--unmatched` the names left blank. Fix either in `config/ticker_overrides.yaml` |
| `prices` | Daily dividend-adjusted prices from Yahoo Finance for every traded ticker and the S&P 500 (SPY), into `prices`; then `returns` |
| `returns` | Each trade's return 180 and 90 days before and 90 and 180 days after, for the stock and the S&P 500, into `trade_returns`. The app's "Returns vs. S&P 500" tab compares them per person |

## Data sources & their limits

- **OGE PAS Index**: the reports OGE posts as direct PDFs, mostly Senate-confirmed (PAS) officials.
  Served as JSON by its Lotus Domino backend (`ReadViewEntries&outputformat=JSON`).
- **whitehouse.gov/disclosures**: White House Office staff 278e and 278-T reports, plus waivers.
  Some staff reports appear here months before (or instead of) OGE.
- **OGE full collection**: lists every filing, but many entries are **request-only**. To get those
  you submit OGE Form 201 (online), and OGE emails the report. The app's "Filing gaps" tab
  lists them so you can batch requests.
- OGE destroys most reports **6 to 7 years** after filing, so keep your downloaded PDFs.

## Parsing notes

- Electronic (Integrity.gov) 278-Ts parse from their text layer. Every row keeps `raw_text` so you can audit it.
- Scanned reports (some presidential 278-Ts) need OCR: install Tesseract plus `pip install ocrmypdf`
  (macOS: `brew install tesseract ocrmypdf`; Windows: see the ocrmypdf docs), then `parse --reparse`.
- Amounts are reported as ranges, so the app shows range lows and highs, never point values.
- `days_to_report` compares the transaction date to the report date in the index. Treat it as approximate.
- Run `pytest` after changing the parser. Add a fixture to `tests/` whenever you find a layout it misses.

## Legal use

5 U.S.C. § 13107(c) makes it unlawful to obtain or use these reports for an unlawful purpose,
for a commercial purpose (other than news media), to set a credit rating, or to solicit money.
Personal research and journalism are fine. Monetizing the app (ads, a paid tier) or using the
data for fundraising is not, so check before you do either.

## Reading results responsibly

A trade near a policy event is a lead, not proof. Many officials' accounts are managed by
advisers, and markets move on public news. Compare against base rates and earlier
administrations, and read the filing's comments and ethics agreement before drawing conclusions.

## Hosting on Google Cloud (Cloud Run)

Hosted the same way as fair-lending: **https://ecarleton.com/stock-trades**. The hosted copy is only the
explorer plus a read-only copy of `data/disclosures.db` baked into the image. It doesn't scrape, and
the "Source PDF" links point to OGE and whitehouse.gov, so the downloaded PDFs stay on your computer.

Deploy from **Git Bash** in the project folder, with the gcloud CLI signed in and set to the same
project as fair-lending:

```bash
bash deploy/cloudrun.sh --refresh   # pull new filings with Docker, then deploy
bash deploy/cloudrun.sh             # deploy code changes with the current database
```

It builds `deploy/Dockerfile.cloudrun` with Cloud Build and deploys service `govt-stock-trades` in
`us-west1` (public, at most 3 instances, its own service account with no permissions).

One-time Cloudflare setup (ecarleton.com's DNS record from fair-lending is already in place):

1. **Workers & Pages → Create → Worker**, name it `govt-stock-trades`, paste `deploy/cloudflare-worker.js`, **Deploy**.
2. In the Worker: **Settings → Domains & Routes → Add → Route**: `ecarleton.com/stock-trades*`, zone `ecarleton.com`.

After the first deploy, check that the address the script prints matches `UPSTREAM` in the Worker.

Files: `deploy/Dockerfile.cloudrun`, `deploy/requirements.cloudrun.txt`, `deploy/cloudbuild.yaml`,
`deploy/cloudrun.sh`, `deploy/cloudflare-worker.js`, `.gcloudignore`.

## Late filings

Each 278-T trade gets `late_filing` (1 late, 0 on time, empty when a date is missing) and `days_late`
(days past the deadline; empty when on time). The deadline is **45 days after the trade**, plus any
extension the report says the filer was granted (`extension_days`). The filing date (`filed_date`) is the
e-signature date printed in the report; scanned reports have none, so they use the date OGE or the
White House lists (`filed_date_source` says which). The filer's "notification received over 30 days ago"
box (`late_notification`) explains a report filed 31-45 days out; it doesn't extend the deadline.

Not flagged: trades on termination reports, which recap the final period's trades rather than report them.
Caveat: the database doesn't know when each official took office. A trade made before then (e.g. while a
nominee) and reported on a first 278-T can show as late when the deadline arguably didn't apply.
