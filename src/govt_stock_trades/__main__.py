"""Command line:  python -m govt_stock_trades <command>

  index     [--sources pas whitehouse collection]   build the filings index
  roles     [--unmatched | --apply | --prior]        inspect / re-apply config/subjects.yaml
  download  [--types 278-T "Annual 278" ...] [--all-filers] [--limit N]
  parse     [--reparse] [--no-ocr]                   extract 278-T transactions
  tickers   [--matched | --unmatched]                fill missing tickers by company name / review them
  prices                                             daily prices for traded tickers + S&P 500, then returns
  returns                                            recompute trade returns from stored prices
  run                                                index + download + parse + tickers + prices
  stats                                              what's in the database
"""
from __future__ import annotations

import argparse

from . import pipeline, prices, tickers


def main() -> None:
    p = argparse.ArgumentParser(prog="govt_stock_trades", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("index")
    i.add_argument("--sources", nargs="+", default=["pas", "whitehouse"], choices=pipeline.SOURCES)

    r = sub.add_parser("roles")
    g = r.add_mutually_exclusive_group(required=True)
    g.add_argument("--unmatched", action="store_true")
    g.add_argument("--apply", action="store_true")
    g.add_argument("--prior", action="store_true", help="list prior-administration officials excluded")

    d = sub.add_parser("download")
    d.add_argument("--types", nargs="+", default=list(pipeline.TXN_REPORTS))
    d.add_argument("--all-filers", action="store_true", help="not just role-group subjects")
    d.add_argument("--limit", type=int)

    pa = sub.add_parser("parse")
    pa.add_argument("--reparse", action="store_true")
    pa.add_argument("--no-ocr", action="store_true")

    tk = sub.add_parser("tickers")
    tg = tk.add_mutually_exclusive_group()
    tg.add_argument("--matched", action="store_true", help="list name matches to check")
    tg.add_argument("--unmatched", action="store_true", help="list names still without a ticker")
    sub.add_parser("prices")
    sub.add_parser("returns")
    sub.add_parser("run")
    sub.add_parser("stats")

    a = p.parse_args()
    if a.cmd == "index":
        pipeline.index(a.sources)
    elif a.cmd == "roles":
        if a.apply:
            pipeline.apply_roles()
        elif a.prior:
            for row in pipeline.prior_admin_list():
                print(f"{row['n']:>5} trades  {row['filer_name']:<28} {row['position'] or ''} | {row['agency'] or ''}"
                      f"  (left: {row['left'] or '?'})")
        else:
            for row in pipeline.unmatched()[:100]:
                print(f"{row['n']:>5}  {row['position'] or '(no position)'}  |  {row['agency']}")
    elif a.cmd == "download":
        pipeline.download(tuple(a.types), a.all_filers, a.limit)
    elif a.cmd == "parse":
        pipeline.parse(a.reparse, not a.no_ocr)
    elif a.cmd == "run":
        pipeline.index()
        pipeline.download()
        pipeline.parse()
        tickers.assign()
        prices.fetch_prices()
        prices.compute_returns()
        pipeline.stats()
    elif a.cmd == "tickers":
        if a.matched or a.unmatched:
            for ticker, name, n in tickers.report(a.matched)[:300]:
                print(f"{n:>4}  {ticker or '':<7} {name}")
        else:
            tickers.assign()
    elif a.cmd == "prices":
        prices.fetch_prices()
        prices.compute_returns()
    elif a.cmd == "returns":
        prices.compute_returns()
    elif a.cmd == "stats":
        pipeline.stats()


if __name__ == "__main__":
    main()
