# Notes for AI coding assistants

- Package lives in `src/govt_stock_trades`; run with `python -m govt_stock_trades <cmd>` (PYTHONPATH=src or `pip install -e .`).
- Storage is SQLite at `data/disclosures.db`. Schema is in `db.py`; `transactions_fts` is an FTS5 index kept in sync by triggers.
- Sources: `sources/oge_pas.py` (Domino JSON), `sources/whitehouse.py` (HTML), `sources/oge_collection.py` (Playwright, optional).
- Subject selection is data-driven: edit `config/subjects.yaml`, never hard-code names in Python.
- The 278-T parser is regex over extracted text (`parse/transactions.py`). When you change it, add a failing fixture to `tests/test_transactions.py` first, then run `pytest`.
- Be polite to government servers: all HTTP goes through `http.get` (1 request/sec, retries).
- Don't commit `data/` contents; PDFs can be re-downloaded and the DB can be rebuilt.
- Local Docker: `docker-compose.yaml` (app on port 8502). Hosting: `deploy/` (Cloud Run + Cloudflare Worker at ecarleton.com/stock-trades), same pattern as ../fair-lending. The hosted app reads `GOVT_STOCK_TRADES_DB` read-only (`GOVT_STOCK_TRADES_READONLY=1`).
