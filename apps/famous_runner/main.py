"""Run with python -m apps.famous_runner.main; paper trades three well-known public methods.

The owner chose on 7 December 2026 to paper trade these forward on one shared account (`--setup`
once). None passed a significance bar in the private 2019-26 backtests (simulated, in-sample):
  * Tail hedge (Taleb / Spitznagel style): buy the put 5% below spot of the first expiry at least 20
    sessions away and hold to its expiry square-off; one at a time. Backtest -14%, t below 1.
  * Narrow iron condor (tastytrade style): sell the put and call 5% from spot, buy wings 300 points
    further out, first expiry at least 30 sessions away; a 50%-of-credit target, else closed with
    ten sessions left; one at a time. Wings are narrowed from 3% so the worst case fits the 2% cap.
    Backtest about flat (33 trades, t 0.29).
  * Weekly put credit spread: sell the put 2% below spot, buy the put 300 points lower, of the
    first expiry at least five sessions away; hold to its expiry. Backtest about flat (394 trades,
    t 0.23) with a large drawdown.
All open near the close through the same guarded entry as the web app, so the kill switch, quote
checks and risk limits apply. Read-only market data; no broker orders. Simulated; not advice.
"""

import logging
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from apps.api.paper_schemas import PaperTradeCreateRequest, PaperTradeCustomLegRequest
from apps.dip_runner.main import ENTRY, ENTRY_WINDOW, IST, DipRunner, main, strike_near
from apps.night_runner.main import OpenTrade
from packages.database.models import PaperTrade, User
from packages.market_data.contracts import (
    MarketDataProvider,
    MarketDataProviderError,
    MarketDataUnavailable,
    OptionChain,
)
from packages.paper_trading.night_condor import paper_name
from packages.paper_trading.session import exchange_today

logger = logging.getLogger("famous_runner")
CONFIG = Path("work/famous-paper.json")
WING = Decimal(300)  # x 65 units = Rs 19,500 before the credit: inside the Rs 20,000 cap
CLOSE_LEFT = 10


def _legs(chain: OptionChain,
          legs: list[tuple[str, str, Decimal]]) -> list[PaperTradeCustomLegRequest] | None:
    listed = {(item.option_type, item.strike) for item in chain.contracts}
    if any((kind, strike) not in listed for _, kind, strike in legs):
        return None  # a missing wing means no trade, never a naked short
    return [PaperTradeCustomLegRequest(option_type=kind, side=side, strike=strike)
            for side, kind, strike in legs]


class Rule(DipRunner):
    one_at_a_time = True

    async def signal(self, chain: OptionChain, today: date) -> bool | None:
        return True  # calendar rules: the expiry choice and one-at-a-time are the only gates

    def _open_trades(self, session: Session) -> list[PaperTrade] | None:
        user = session.scalar(select(User).where(User.email == self.user_email))
        if user is None:
            return None
        return list(session.scalars(select(PaperTrade).where(
            PaperTrade.user_id == user.id, PaperTrade.status == "OPEN",
            PaperTrade.strategy_name == self.name)))

    async def cycle(self, now: datetime) -> str:
        if self.one_at_a_time:
            with self.factory() as session:
                if self._open_trades(session):
                    return "HOLDING"
        return await super().cycle(now)


class TailHedge(Rule):
    key_prefix, name, label = "tailhedge_v1", paper_name("tail_hedge_put", 1), "Tail hedge put"
    min_sessions = 20

    def request(self, expiry: date, chain: OptionChain) -> PaperTradeCreateRequest | None:
        if chain.underlying_spot is None:
            return None
        legs = _legs(chain, [("BUY", "PE", strike_near(chain.underlying_spot * Decimal("0.95")))])
        return None if legs is None else PaperTradeCreateRequest(
            strategy_key="custom", expiry=expiry, lots=1, custom_legs=legs)


class NarrowCondor(Rule):
    key_prefix, label = "narrowic_v1", "Narrow iron condor"
    name = paper_name("narrow_iron_condor", 1)
    min_sessions = 30

    def request(self, expiry: date, chain: OptionChain) -> PaperTradeCreateRequest | None:
        if chain.underlying_spot is None:
            return None
        put, call = (strike_near(chain.underlying_spot * Decimal(f)) for f in ("0.95", "1.05"))
        shape = [("BUY", "PE", put - WING), ("SELL", "PE", put), ("SELL", "CE", call),
                 ("BUY", "CE", call + WING)]
        legs = _legs(chain, shape)
        if legs is None:
            return None
        lot_size = next((item.lot_size for item in self.contracts if item.expiry == expiry), None)
        quotes = {(item.option_type, item.strike): item.quote for item in chain.contracts}
        credit = Decimal(0)
        for side, kind, strike in shape:
            price = quotes[(kind, strike)].bid if side == "SELL" else quotes[(kind, strike)].ask
            if price is None or lot_size is None:
                return None  # no target without a firm credit estimate
            credit += (price if side == "SELL" else -price) * lot_size
        if credit <= 0:
            return None
        return PaperTradeCreateRequest(strategy_key="custom", expiry=expiry, lots=1,
                                       custom_legs=legs, target_profit_amount=credit / 2)

    async def cycle(self, now: datetime) -> str:
        today = exchange_today(now)
        start = datetime.combine(today, ENTRY, IST)
        if start <= now <= start + ENTRY_WINDOW:
            await self._close_late(today)
        return await super().cycle(now)

    async def _close_late(self, today: date) -> None:
        """Close condors with ten or fewer sessions left, as the tastytrade method does."""
        from apps.api.main import close_paper_trade

        with self.factory() as session:
            for trade in self._open_trades(session) or []:
                if await self._sessions_after(today, trade.expiry) > CLOSE_LEFT:
                    continue
                user = session.get(User, trade.user_id)
                if user is None:
                    continue
                try:
                    await close_paper_trade(trade.id, user, session)
                    logger.warning("%s closed with %s sessions left (paper)", self.label,
                                   CLOSE_LEFT)
                except HTTPException as error:
                    session.rollback()
                    logger.warning("%s not closed: %s %s", self.label, error.status_code,
                                   error.detail)


class PutCreditSpread(Rule):
    key_prefix, name, label = "putcredit_v1", paper_name("weekly_put_credit_spread", 1), \
        "Weekly put credit spread"
    min_sessions, one_at_a_time = 5, False  # one per weekly expiry through the idempotency key

    def request(self, expiry: date, chain: OptionChain) -> PaperTradeCreateRequest | None:
        if chain.underlying_spot is None:
            return None
        sold = strike_near(chain.underlying_spot * Decimal("0.98"))
        legs = _legs(chain, [("SELL", "PE", sold), ("BUY", "PE", sold - WING)])
        return None if legs is None else PaperTradeCreateRequest(
            strategy_key="custom", expiry=expiry, lots=1, custom_legs=legs)


class FamousRunner(DipRunner):
    label = "Famous methods"

    def __init__(self, factory: sessionmaker[Session], provider: MarketDataProvider,
                 user_email: str, open_trade: OpenTrade) -> None:
        super().__init__(factory, provider, user_email, open_trade)
        self.rules = [rule(factory, provider, user_email, open_trade)
                      for rule in (TailHedge, NarrowCondor, PutCreditSpread)]

    async def cycle(self, now: datetime) -> str:
        statuses = []
        for rule in self.rules:
            try:
                status = await rule.cycle(now)
            except (MarketDataUnavailable, MarketDataProviderError) as error:
                # one rule's data gap never stops the others
                status = f"NO_DATA ({type(error).__name__})"
            statuses.append(f"{rule.label}: {status}")
        return "; ".join(statuses)


if __name__ == "__main__":
    main(FamousRunner, CONFIG, __doc__)
