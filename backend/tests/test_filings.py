"""The company-news module is for reading only: it must never reach the trade path."""

import ast
from datetime import datetime, timezone
from pathlib import Path

from app.signals import filings
from app.signals.sources import Item

SIG = Path(__file__).resolve().parents[1] / "app" / "signals"


def _imports(path: Path) -> set[str]:
    names = set()
    for n in ast.walk(ast.parse(path.read_text())):
        if isinstance(n, ast.ImportFrom):
            names |= {a.name for a in n.names} | {n.module or ""}
        elif isinstance(n, ast.Import):
            names |= {a.name for a in n.names}
    return names


def test_trade_path_never_imports_company_news():
    for mod in ("engine", "runner", "playbook", "pool", "ledger", "rules", "market", "drivers", "jev", "store"):
        imp = _imports(SIG / f"{mod}.py")
        assert "filings" not in imp and "app.signals.filings" not in imp, mod


def _item(title: str) -> Item:
    return Item(source="news", title=title, url="u", published=datetime.now(timezone.utc), text=title)


def test_kinds_stocks_and_duplicates():
    rows = filings.classify([
        _item("IRCTC's Q3 net profit rises 15.5 pc to Rs 395 crore"),
        _item("Sun Pharma completes Organon acquisition"),
        _item("Sun Pharma completes $11.75-bn Organon acquisition, creates top 25 pharma"),
        _item("Larsen & Toubro bags order worth Rs 5,000 crore"),
        _item("Sundram Fasteners gets penalty for ITC discrepancies"),  # input tax credit, not ITC Ltd
        _item("Titan Company Analyst Meet December 2026"),
        _item("Sensex, Nifty end higher; Reliance, TCS, Infosys, HDFC Bank lead"),  # market wrap: skipped
    ])
    got = {(tuple(r["stocks"]), r["kind"]) for r in rows}
    assert (("IRCTC",), "results") in got
    assert (("LT",), "order") in got
    assert (("TITAN",), "call") in got
    assert not any("ITC" in r["stocks"] for r in rows)
    sun = [r for r in rows if r["stocks"] == ["SUNPHARMA"]]
    assert len(sun) == 1 and sun[0]["sources"] == 2 and sun[0]["kind"] == "deal"
    assert not any(len(r["stocks"]) > 3 for r in rows)
    assert {r["kind"] for r in rows} <= set(filings.HISTORY)
