"""Wingspan is research only: no app, trading, ranking or risk module may import it."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_no_runtime_module_imports_the_forecasting_package():
    offenders = []
    for path in [*ROOT.joinpath("apps").rglob("*.py"), *ROOT.joinpath("packages").rglob("*.py")]:
        if "forecasting" in path.relative_to(ROOT).parts[:2]:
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
