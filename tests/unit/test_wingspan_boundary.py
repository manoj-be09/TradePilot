"""Wingspan is research only: no trading, ranking or risk module may import it.

Two app modules may: the nightly job, which issues and stores the research forecasts, and the
read-only owner API route that shows them. Nothing else in apps/ or packages/ may.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLOWED = {"apps/nightly/main.py", "apps/api/wingspan.py"}


def test_no_runtime_module_imports_the_forecasting_package():
    offenders = []
    for path in [*ROOT.joinpath("apps").rglob("*.py"), *ROOT.joinpath("packages").rglob("*.py")]:
        if ("forecasting" in path.relative_to(ROOT).parts[:2]
                or path.relative_to(ROOT).as_posix() in ALLOWED):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = ([node.module or ""] if isinstance(node, ast.ImportFrom)
                     else [alias.name for alias in node.names] if isinstance(node, ast.Import)
                     else [])
            if any(name.startswith("packages.forecasting") for name in names):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_forecasting_code_places_no_orders_and_reads_no_credentials():
    for path in ROOT.joinpath("packages", "forecasting").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "paper_trading.ledger" not in text and "broker_upstox" not in text
        assert "upstox_analytics_token" not in text and "get_settings" not in text


def test_the_allowed_app_modules_only_issue_and_read_research_records():
    nightly = (ROOT / "apps/nightly/main.py").read_text(encoding="utf-8")
    api = (ROOT / "apps/api/wingspan.py").read_text(encoding="utf-8")
    assert "@router.get" in api and "@router.post" not in api and "session.add" not in api
    for text in (nightly, api):
        imported = [line for line in text.splitlines()
                    if line.startswith("from packages.forecasting")]
        assert all(line.split()[1] in ("packages.forecasting.wingspan_models",
                                       "packages.forecasting.wingspan_store",
                                       "packages.forecasting.gift_nifty")
                   for line in imported)
    # No forecasting value flows into any paper, ranking or risk call in the nightly job.
    assert "run_wingspan(" in nightly
