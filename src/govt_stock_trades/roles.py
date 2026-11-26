"""Assign role groups from config/subjects.yaml (see that file for the rule format)."""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

from .db import ROOT

CONFIG = ROOT / "config" / "subjects.yaml"
FIELDS = ("position", "agency", "level", "filer_name")


@lru_cache
def load(path: Path = CONFIG) -> dict:
    cfg = yaml.safe_load(Path(path).read_text())
    for g in cfg.get("groups", []):
        g["match"] = [{k: re.compile(v, re.I) for k, v in rule.items() if k in FIELDS}
                      for rule in g.get("match", [])]
    cfg["exclude_position"] = [re.compile(p, re.I) for p in cfg.get("exclude_position", [])]
    return cfg


def role_group(position: str, agency: str, level: str, filer_name: str,
               cfg: dict | None = None) -> str | None:
    cfg = cfg or load()
    values = {
        "position": (position or "").strip(), "agency": (agency or "").strip(),
        "level": (level or "").strip(), "filer_name": (filer_name or "").strip(),
    }
    if any(p.search(values["position"]) for p in cfg["exclude_position"]):
        return None
    for g in cfg["groups"]:
        for rule in g["match"]:
            if rule and all(pat.search(values[field]) for field, pat in rule.items()):
                return g["name"]
    return None


PRIOR_ADMIN_SQL = """
SELECT DISTINCT f.filer_name FROM filings f
WHERE f.report_type = 'Termination 278'
  AND NOT EXISTS (SELECT 1 FROM filings n WHERE n.filer_name = f.filer_name
                  AND n.report_type IN ('Nominee 278', 'New Entrant 278'))
  AND (EXISTS (SELECT 1 FROM filings e WHERE e.filer_name = f.filer_name
               AND COALESCE(e.signed_date, e.doc_date) < :since)
       OR EXISTS (SELECT 1 FROM transactions t WHERE t.filer_name = f.filer_name AND t.txn_date < :since))
"""


def prior_admin_filers(con, cfg: dict | None = None) -> set[str]:
    """Filers treated as the prior administration's officials (see prior_administration in the config)."""
    cfg = cfg or load()
    pa = cfg.get("prior_administration") or {}
    found = {r[0] for r in con.execute(PRIOR_ADMIN_SQL, {"since": str(cfg.get("since") or "9999")})}
    return (found | set(pa.get("also_exclude") or [])) - set(pa.get("reappointed") or [])


def mark_prior_admin(con, cfg: dict | None = None) -> set[str]:
    """Flag the prior administration's filings and take them out of the role groups."""
    names = prior_admin_filers(con, cfg)
    con.execute("UPDATE filings SET prior_admin = 0")
    con.executemany("UPDATE filings SET prior_admin = 1, role_group = NULL WHERE filer_name = ?",
                    [(n,) for n in names])
    con.commit()
    return names


def in_window(doc_date: str | None, cfg: dict | None = None, doc_year: int | None = None) -> bool:
    """False if the filing predates `since`. With only a year known, keep the filing
    unless that whole year predates `since` (so year-only names are kept generously)."""
    cfg = cfg or load()
    since = str(cfg.get("since") or "")
    if not since:
        return True
    if doc_date:
        return doc_date >= since
    if doc_year:
        return doc_year >= int(since[:4])
    return True
