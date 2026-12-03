"""Run with python -m apps.nightly.main; after each close it backs up and checks the paper run.

Each day after 16:30 IST it makes a verified database backup, checks the paper ledger,
writes a forward report to work/forward-reports and runs the research rule engine (night
condors and every same-expiry paper template) and the v2
learning loop (when work/learning/hypotheses.json exists) over the imported history. A failed
step is logged and the next step still runs. A ledger mismatch
already pauses new paper cash actions by itself. Every 30 minutes it also settles NIFTY paper
trades still open after their expiry at NSE's archived official close; otherwise it only reads
the account, and it places no broker orders. After 16:30 IST it also issues the next session's
Wingspan research forecasts (simulated statistical estimates, not advice; nothing reads them for
trading) and attaches the previous session's outcomes, retrying every 30 minutes until 22:00
while the evening's data is not yet confirmed.
"""

import argparse
import asyncio
import logging
import os
import shutil
import sqlite3
import subprocess  # nosec B404
import sys
import time as clock
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from apps.api.services.expiry_settlement import settle_expired_trades
from apps.api.settings import get_settings
from packages.backtesting.book_loader import load_books, recorded_spread
from packages.backtesting.history_backtest import BacktestConfig
from packages.backtesting.published_strategies import Market
from packages.backtesting.rule_engine import (
    TEMPLATE_FORWARD_FROM,
    TEMPLATE_RULES,
    run_engine,
    template_runner,
)
from packages.backtesting.spread_model import calibrate_spreads
from packages.broker_upstox.ledger import expected_positions
from packages.broker_upstox.portfolio import PortfolioReader, reconcile_positions
from packages.database.models import PaperAccount, User
from packages.database.session import build_session_factory
from packages.database.sqlite_backup import BackupError, backup_database
from packages.forecasting.gift_nifty import record as record_gift_nifty
from packages.forecasting.wingspan_models import active_models
from packages.forecasting.wingspan_store import run_daily as run_wingspan_daily
from packages.forecasting.wingspan_store import write_weekly as write_wingspan_weekly
from packages.history.loader import load_histories
from packages.history.spreads import recorded_option_quotes
from packages.learning.engine import link_paper_trades, load_hypotheses, run_learning
from packages.learning.execution import calibrate, current
from packages.learning.features import Context
from packages.learning.forward_bars import merge_books, recorded_books
from packages.learning.ideas import GENERATED, generate, save_generated
from packages.learning.report import write_weekly
from packages.market_data.contracts import MarketDataProviderError
from packages.paper_trading.forward_plan import ForwardPlan, load_plan
from packages.paper_trading.forward_report import build_report, render_markdown
from packages.paper_trading.strategies import STRATEGIES

logger = logging.getLogger("nightly")
IST = ZoneInfo("Asia/Kolkata")
RUN_AFTER = time(16, 30)
DATABASE = Path("work/nifty-local.db")
BACKUPS = Path("work/backups")
REPORTS = Path("work/forward-reports")
DEFAULT_PLAN = Path("work/forward-paper.json")
LOW_DISK_GB = 10.0
# Beside the database: the far strikes the condors need, from scripts/import-far-strikes.py.
WIDE_HISTORY_NAME = "history-wide.db"
# Private: the v2 hypotheses and their pre-registered effects stay out of the repository.
HYPOTHESES = Path("work/learning/hypotheses.json")
RECORDED_LOOKBACK = timedelta(days=60)
# Used where the recorder has too few quotes in a premium band, as the template backtests do.
TEMPLATE_HALF_SPREAD_PCT = Decimal("0.25")
# NSE posts the expiry-day archive that evening; a trade counts as expired from midnight.
SETTLE_EVERY = timedelta(minutes=30)
WINGSPAN_RETRY = timedelta(minutes=30)
WINGSPAN_LAST_TRY = time(22, 5)
GIFT_MORNING = (time(8, 46), time(9, 10))


def disk_free_gb(path: Path) -> float:
    return shutil.disk_usage(path if path.exists() else Path.cwd()).free / 1024**3


def due(now: datetime, last_run: date | None) -> bool:
    local = now.astimezone(IST)
    return local.time() >= RUN_AFTER and last_run != local.date()


def write_report(
    factory: sessionmaker[Session], plan: ForwardPlan, directory: Path, today: date
) -> str | None:
    """Return the ledger status, or None when there is no account to report on."""
    with factory() as session:
        account = session.scalar(
            select(PaperAccount).join(User, PaperAccount.user_id == User.id)
            .where(User.email == plan.user_email)
        )
        if account is None:
            logger.error("The frozen plan's paper account does not exist")
            return None
        report = build_report(session, plan, account, today)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{today.isoformat()}.md").write_text(render_markdown(report), encoding="utf-8")
    return report.ledger_status


def run_rule_engine(factory: sessionmaker[Session], wide: Path, now: datetime) -> str:
    """Score frozen research rules on newly imported sessions; simulated, places nothing."""
    if not wide.exists():
        return "SKIPPED_NO_WIDE_HISTORY"
    with factory() as session:
        decisions = run_engine(session, _research_market(wide), now)
        session.commit()
    for decision in decisions:
        logger.warning("Rule engine: %s", decision)
    return f"{len(decisions)} decision(s)"


def run_template_rules(factory: sessionmaker[Session], now: datetime) -> str:
    """Score each paper template on expiries imported since it was frozen; places nothing."""
    settings = get_settings()
    today = now.astimezone(IST).date()
    with factory() as session:
        histories, _ = load_histories(session, interval="5m", start=TEMPLATE_FORWARD_FROM,
                                      end=today)
        base = BacktestConfig(
            strategy=STRATEGIES[0], half_spread_pct=TEMPLATE_HALF_SPREAD_PCT,
            spread_model=calibrate_spreads(recorded_option_quotes(
                session, start=today - RECORDED_LOOKBACK, end=today), TEMPLATE_HALF_SPREAD_PCT),
            max_trade_risk=Decimal(settings.initial_paper_capital)
            * settings.paper_max_trade_risk_pct / 100,
            square_off_minutes_before_close=settings.paper_expiry_square_off_minutes_before_close,
            margin_parameters=settings.paper_margin_parameters,
        )
        decisions = run_engine(session, None, now, TEMPLATE_RULES,
                               template_runner(histories, base))
        session.commit()
    for decision in decisions:
        logger.warning("Rule engine: %s", decision)
    return f"{len(histories)} expiries, {len(decisions)} decision(s)"


IMPORT_LOOKBACK_DAYS = 45
IMPORT_TIMEOUT_SECONDS = 3600


def import_recent_history(today: date, runner: Callable[..., Any] = subprocess.run) -> str:
    """Import newly expired expiries and their far strikes, so the shadow ledger keeps growing.

    Read-only provider calls through the repository's own scripts; both skip finished contracts.
    """
    first = (today - timedelta(days=IMPORT_LOOKBACK_DAYS)).isoformat()
    commands = (
        [sys.executable, "scripts/import-history.py", "--from", first, "--to",
         today.isoformat(), "--interval", "5m"],
        [sys.executable, "scripts/import-far-strikes.py", "--first-expiry", first],
    )
    for command in commands:
        done = runner(command, timeout=IMPORT_TIMEOUT_SECONDS, check=False,
                      capture_output=True, text=True)
        if done.returncode != 0:
            logger.error("%s failed: %s", command[1], (done.stderr or "")[-300:])
            return f"FAILED ({Path(command[1]).stem})"
    return "OK"


def _research_market(wide: Path) -> Market:
    books = load_books(get_settings().database_url, date.max,
                       [f"sqlite:///{wide.as_posix()}"], regular_hours_only=True)
    return Market(books, recorded_spread("median_pct"))


def run_learning_loop(
    factory: sessionmaker[Session], wide: Path, hypotheses: Path, now: datetime,
) -> str:
    """Judge the v2 hypotheses on forward sessions; simulated, places nothing."""
    if not hypotheses.exists():
        return "SKIPPED_NO_HYPOTHESES"
    if not wide.exists():
        return "SKIPPED_NO_WIDE_HISTORY"
    # shortcut: loads the books again after the rule engine; share them if the night runs long.
    history = _research_market(wide)
    # Recorder minutes fill live sessions the imports do not have yet, at no API cost.
    recorded = recorded_books(get_settings().database_url, now.date() - RECORDED_LOOKBACK)
    market = Market(merge_books(history.books, recorded), history.half_spread_pct)
    with factory() as session:
        link_paper_trades(session, now)
        known = load_hypotheses(hypotheses)
        if GENERATED.exists():
            known += load_hypotheses(GENERATED)
        if len({item.key for item in known}) != len(known):
            raise ValueError("A generated hypothesis reuses an owner's key")
        # Ideas from the ledger as it stood; they are frozen from the next session.
        today = now.astimezone(IST).date()
        calibrated = calibrate(session, today)
        if calibrated:
            logger.warning("Learning: cost model v%s, ₹%s slippage a trade from %s pairs",
                           calibrated["version"], calibrated["slippage_per_trade"],
                           calibrated["pairs"])
        fresh = generate(session, market, today, {item.key for item in known},
                         cost=current())
        save_generated(GENERATED, fresh)
        decisions = run_learning(session, market, now, known + fresh,
                                 Context.load(get_settings().database_url))
        session.commit()
        report = write_weekly(session, today)
        if report is not None:
            logger.info("Learning: weekly evidence report at %s", report)
    for decision in decisions:
        logger.warning("Learning: %s", decision)
    return f"{len(decisions)} decision(s)"


def run_live_reconcile(factory: sessionmaker[Session]) -> str:
    """Broker F&O positions vs the live ledger; read-only, and skipped without a read token."""
    token = os.environ.get("UPSTOX_LIVE_READ_TOKEN", "").strip()
    if not token:
        return "SKIPPED_NO_TOKEN"
    try:
        broker = asyncio.run(PortfolioReader(token).fo_positions())
    except MarketDataProviderError as error:
        logger.error("Live reconciliation could not read the broker: %s", error)
        return "FAILED"
    with factory() as session:
        differences = reconcile_positions(broker, expected_positions(session))
    for difference in differences:
        logger.error("Live position differs: %s", difference)
    return "MATCHED" if not differences else f"MISMATCH ({len(differences)})"


def run_once(
    factory: sessionmaker[Session], plan: ForwardPlan, database: Path, backups: Path,
    reports: Path, now: datetime,
) -> dict[str, str]:
    results: dict[str, str] = {}
    try:
        if now.astimezone(IST).time() < RUN_AFTER:
            # Heavy disk work; keep it away from the session.
            results["backup"] = "SKIPPED_BEFORE_CLOSE"
        else:
            results["backup"] = backup_database(database, backups, now.astimezone(IST)).name
    except (BackupError, sqlite3.Error, OSError) as error:
        logger.error("Backup failed: %s", error)
        results["backup"] = "FAILED"
    try:
        status = write_report(factory, plan, reports, now.astimezone(IST).date())
        results["ledger"] = status or "NO_ACCOUNT"
    except (SQLAlchemyError, OSError) as error:
        logger.error("Report failed: %s", type(error).__name__)
        results["ledger"] = "FAILED"
    try:
        wide = database.parent / WIDE_HISTORY_NAME
        results["import"] = (
            "SKIPPED_BEFORE_CLOSE" if now.astimezone(IST).time() < RUN_AFTER
            # Only where the far-strike history was set up by hand once (RUNBOOK.md).
            else "SKIPPED_NO_WIDE_HISTORY" if not wide.exists()
            else import_recent_history(now.astimezone(IST).date())
        )
    except (OSError, subprocess.SubprocessError) as error:
        logger.error("History import failed: %s", type(error).__name__)
        results["import"] = "FAILED"
    try:
        results["rule_engine"] = (
            run_rule_engine(factory, database.parent / WIDE_HISTORY_NAME, now)
            if now.astimezone(IST).time() >= RUN_AFTER else "SKIPPED_BEFORE_CLOSE"
        )
    except Exception as error:  # noqa: BLE001 - one failed step must not stop the others
        logger.error("Rule engine failed: %s", type(error).__name__)
        results["rule_engine"] = "FAILED"
    try:
        results["template_rules"] = (
            run_template_rules(factory, now)
            if now.astimezone(IST).time() >= RUN_AFTER else "SKIPPED_BEFORE_CLOSE"
        )
    except Exception as error:  # noqa: BLE001 - one failed step must not stop the others
        logger.error("Template rules failed: %s", type(error).__name__)
        results["template_rules"] = "FAILED"
    try:
        results["learning"] = (
            run_learning_loop(factory, database.parent / WIDE_HISTORY_NAME, HYPOTHESES, now)
            if now.astimezone(IST).time() >= RUN_AFTER else "SKIPPED_BEFORE_CLOSE"
        )
    except Exception as error:  # noqa: BLE001 - one failed step must not stop the others
        logger.error("Learning loop failed: %s", type(error).__name__)
        results["learning"] = "FAILED"
    try:
        results["live_reconcile"] = run_live_reconcile(factory)
    except SQLAlchemyError as error:
        logger.error("Live reconciliation failed: %s", type(error).__name__)
        results["live_reconcile"] = "FAILED"
    if results["ledger"] != "MATCHED":
        logger.error("Ledger needs review: %s", results["ledger"])
    free = disk_free_gb(database.parent)
    results["disk_free_gb"] = f"{free:.1f}"
    if free < LOW_DISK_GB:
        logger.error("Low disk space: %.1f GB free. The recorder and backups need room.", free)
    reports.mkdir(parents=True, exist_ok=True)
    day_report = reports / f"{now.astimezone(IST).date().isoformat()}.md"
    if day_report.exists():
        warning = " LOW: free up space soon." if free < LOW_DISK_GB else ""
        with day_report.open("a", encoding="utf-8") as handle:
            handle.write(f"\nDisk free: {free:.1f} GB.{warning}\n")
    return results


def run_wingspan(factory: sessionmaker[Session], now: datetime) -> tuple[str, bool]:
    """Issue Wingspan's research forecasts; returns (summary, retry later). Never raises."""
    try:
        run = run_wingspan_daily(factory, active_models(), now)
        for line in run.issued + run.attached:
            logger.info("Wingspan: %s", line)
        for line in run.held + run.problems:
            logger.warning("Wingspan: %s", line)
        with factory() as session:
            report = write_wingspan_weekly(session, [model.key for model in active_models()], now)
        if report is not None:
            logger.info("Wingspan: weekly scorecard at %s", report)
        return run.summary(), run.retry
    except Exception as error:  # noqa: BLE001 - research must never stop the nightly loop
        logger.error("Wingspan failed: %s", type(error).__name__)
        return "FAILED", True


def record_gift_snapshot(now: datetime) -> str:
    """Keep the day's ~08:45 GIFT Nifty candle (private research record). Never raises."""
    local = now.astimezone(IST)
    if local.weekday() >= 5:
        return "SKIPPED_WEEKEND"
    try:
        return record_gift_nifty(local.date(), now)
    except Exception as error:  # noqa: BLE001 - research must never stop the nightly loop
        logger.warning("GIFT Nifty snapshot failed: %s", type(error).__name__)
        return "FAILED"


def wingspan_due(now: datetime, done: date | None, next_try: datetime | None) -> bool:
    local = now.astimezone(IST)
    if local.time() < RUN_AFTER or done == local.date():
        return False
    return next_try is None or now >= next_try


def settle_expired(factory: sessionmaker[Session]) -> None:
    """Settle paper trades left open after expiry; a failed attempt waits for the next one."""
    try:
        for line in asyncio.run(settle_expired_trades(factory)):
            logger.info("Expiry settlement: %s", line)
    except Exception as error:  # noqa: BLE001 - the nightly loop must keep running
        logger.error("Expiry settlement failed: %s", type(error).__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    plan = load_plan(args.plan)
    factory = build_session_factory()
    # A restart later the same day must not repeat a full backup.
    last_run: date | None = None
    today = datetime.now(timezone.utc).astimezone(IST).date()
    if (REPORTS / f"{today.isoformat()}.md").exists() and any(BACKUPS.glob(f"*{today:%Y%m%d}*.db")):
        last_run = today
    last_settled: datetime | None = None
    wingspan_done: date | None = None
    wingspan_next: datetime | None = None
    gift_recorded: date | None = None
    while True:
        now = datetime.now(timezone.utc)
        if args.once or due(now, last_run):
            results = run_once(factory, plan, DATABASE, BACKUPS, REPORTS, now)
            logger.info("Nightly: %s", results)
            last_run = now.astimezone(IST).date()
        local_now = now.astimezone(IST)
        if (GIFT_MORNING[0] <= local_now.time() <= GIFT_MORNING[1]
                and gift_recorded != local_now.date()):
            if record_gift_snapshot(now).startswith(("recorded", "already")):
                gift_recorded = local_now.date()
        if args.once or wingspan_due(now, wingspan_done, wingspan_next):
            if gift_recorded != local_now.date():  # evening backfill if the morning was missed
                logger.info("GIFT Nifty: %s", record_gift_snapshot(now))
                gift_recorded = local_now.date()
            summary, retry = run_wingspan(factory, now)
            logger.info("Wingspan: %s", summary)
            if retry and now.astimezone(IST).time() < WINGSPAN_LAST_TRY:
                wingspan_next = now + WINGSPAN_RETRY
            else:
                wingspan_done, wingspan_next = now.astimezone(IST).date(), None
        if args.once or last_settled is None or now - last_settled >= SETTLE_EVERY:
            settle_expired(factory)
            last_settled = now
        # Keeps running after the forward period: the rule engine needs months of sessions.
        if args.once:
            return
        clock.sleep(300)


if __name__ == "__main__":
    main()
