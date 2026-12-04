"""Run with python -m apps.trend_cheap_runner.main; paper trades the trend-cheap call spread.

Claude's own design (private study round 19, 2 Dec 2026), paper traded forward on the owner's word.
Its backtest was in-sample (designed after seeing 2019-2026: 44 trades, profit factor 1.52, t 1.25),
so it is unproven. Rule, near the close: NIFTY above its 50-session average, India VIX at or below
its 250-session median and below its close five sessions earlier. Buy the ATM call and sell the call
3% higher of the first expiry at least 15 sessions away; close it at the same window ten sessions
later through the web app's guarded close (expiry square-off stays the backstop). One trade at a
time. Read-only market data; no broker orders. Simulated and unproven; not advice.
"""

import logging
import statistics
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select

from apps.api.paper_schemas import PaperTradeCreateRequest, PaperTradeCustomLegRequest
from apps.dip_runner.main import (
    ENTRY,
    ENTRY_WINDOW,
    IST,
    NIFTY_INDEX_KEY,
    DipRunner,
    main,
    strike_near,
)
from packages.database.models import PaperTrade, User
from packages.market_data.contracts import OptionChain
from packages.paper_trading.night_condor import paper_name
from packages.paper_trading.session import exchange_today

logger = logging.getLogger("trend_cheap_runner")
CONFIG = Path("work/trend-cheap-paper.json")
VIX_KEY = "NSE_INDEX|India VIX"
TREND, VIX_YEAR, VIX_BACK, HOLD, WIDTH = 50, 250, 5, 10, Decimal("1.03")
MAX_QUOTE_GAP = timedelta(minutes=5)


def wants_entry(spot: Decimal, closes: list[Decimal], vix_now: Decimal,
                vix_closes: list[Decimal]) -> bool | None:
    """Closes are completed sessions before today, oldest first; None means too little history."""
    if len(closes) < TREND - 1 or len(vix_closes) < VIX_YEAR - 1:
        return None
    trend = statistics.fmean([*closes[-(TREND - 1):], spot])
    median = statistics.median([*vix_closes[-(VIX_YEAR - 1):], vix_now])
    return spot > trend and vix_now <= median and vix_now < vix_closes[-VIX_BACK]


class TrendCheapRunner(DipRunner):
    key_prefix, name, label = "trendcheap_v1", paper_name("trend_cheap_call_spread", 1), \
        "Trend-cheap call spread"
    min_sessions = 15

    async def _daily(self, key: str, today: date, days: int) -> list[Decimal]:
        bars = await self.provider.get_historical(
            key, datetime.combine(today - timedelta(days=days), time(0), IST),
            datetime.combine(today - timedelta(days=1), time(23, 59), IST), "1d")
        return [bar.close for bar in sorted(bars, key=lambda bar: bar.timestamp)
                if bar.timestamp.astimezone(IST).date() < today]

    async def signal(self, chain: OptionChain, today: date) -> bool | None:
        if chain.underlying_spot is None:
            return None
        quote = await self.provider.get_quote(VIX_KEY)
        if quote.last_price is None or abs(quote.timestamp - chain.as_of) > MAX_QUOTE_GAP:
            return None  # a stale VIX never decides a trade
        closes = await self._daily(NIFTY_INDEX_KEY, today, 100)
        vix_closes = await self._daily(VIX_KEY, today, 400)
        return wants_entry(chain.underlying_spot, closes, quote.last_price, vix_closes)

    def request(self, expiry: date, chain: OptionChain) -> PaperTradeCreateRequest | None:
        if chain.underlying_spot is None:
            return None
        bought = strike_near(chain.underlying_spot)
        sold = strike_near(chain.underlying_spot * WIDTH)
        calls = {item.strike for item in chain.contracts if item.option_type == "CE"}
        if bought not in calls or sold not in calls or sold <= bought:
            return None  # never a naked call
        return PaperTradeCreateRequest(strategy_key="custom", expiry=expiry, lots=1, custom_legs=[
            PaperTradeCustomLegRequest(option_type="CE", side="BUY", strike=bought),
            PaperTradeCustomLegRequest(option_type="CE", side="SELL", strike=sold)])

    async def cycle(self, now: datetime) -> str:
        today = exchange_today(now)
        start = datetime.combine(today, ENTRY, IST)
        if self.finished != today and start <= now <= start + ENTRY_WINDOW:
            if await self._close_due(today):
                return "OPEN_TRADE"  # one trade at a time, as in the research
        return await super().cycle(now)

    async def _close_due(self, today: date) -> bool:
        """Close trades held ten sessions; True while any trade is still open."""
        from apps.api.main import close_paper_trade

        with self.factory() as session:
            user = session.scalar(select(User).where(User.email == self.user_email))
            if user is None:
                return False
            open_trades = session.scalars(select(PaperTrade).where(
                PaperTrade.user_id == user.id, PaperTrade.status == "OPEN")).all()
            still_open = False
            for trade in open_trades:
                # SQLite returns naive UTC
                opened = trade.opened_at.replace(tzinfo=trade.opened_at.tzinfo or timezone.utc)
                if await self._sessions_after(opened.astimezone(IST).date(), today) < HOLD:
                    still_open = True
                    continue
                try:
                    await close_paper_trade(trade.id, user, session)
                    logger.warning("%s closed after %s sessions (paper)", self.label, HOLD)
                except HTTPException as error:
                    session.rollback()
                    still_open = True
                    logger.warning("%s not closed: %s %s", self.label, error.status_code,
                                   error.detail)
            return still_open


if __name__ == "__main__":
    main(TrendCheapRunner, CONFIG, __doc__)
