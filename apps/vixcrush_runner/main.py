"""Run with python -m apps.vixcrush_runner.main; paper trades the VIXCRUSH call on its own account.

The owner chose on 2 December 2026 to paper trade this rule forward (`--setup` once), although it
failed its pre-registered gates: the 2005-18 index check went the wrong way and pooled 2019-26 t was
2.27 on 39 trades, against a bar of 4. Rule: when India VIX near the close is at least 15% below its
close five sessions earlier, buy the ATM NIFTY call of the first expiry at least five sessions away.
The research sold after five sessions; this runner holds to that expiry's square-off (0-4 sessions
longer), because paper exits have no hold-N-sessions policy. One trade per expiry, through the same
guarded entry as the dip spread and the web app. Read-only market data; no broker orders.
Simulated and unproven; not advice.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from apps.api.paper_schemas import PaperTradeCreateRequest, PaperTradeCustomLegRequest
from apps.dip_runner.main import IST, DipRunner, main, strike_near
from packages.market_data.contracts import OptionChain
from packages.paper_trading.night_condor import paper_name

CONFIG = Path("work/vixcrush-paper.json")
VIX_KEY = "NSE_INDEX|India VIX"
CRUSH, LOOKBACK = Decimal("0.85"), 5
MAX_QUOTE_GAP = timedelta(minutes=5)


def crushed(vix_now: Decimal, closes: list[Decimal]) -> bool:
    """`closes`: India VIX closes of completed sessions before today, oldest first."""
    return len(closes) >= LOOKBACK and vix_now <= CRUSH * closes[-LOOKBACK]


class VixCrushRunner(DipRunner):
    key_prefix, name, label = "vixcrush_v1", paper_name("vixcrush_call", 1), "VIXCRUSH call"

    async def signal(self, chain: OptionChain, today: date) -> bool | None:
        quote = await self.provider.get_quote(VIX_KEY)
        if quote.last_price is None or abs(quote.timestamp - chain.as_of) > MAX_QUOTE_GAP:
            return None  # a stale VIX never decides a trade
        start = datetime.combine(today - timedelta(days=20), time(0), IST)
        end = datetime.combine(today - timedelta(days=1), time(23, 59), IST)
        bars = await self.provider.get_historical(VIX_KEY, start, end, "1d")
        closes = [bar.close for bar in sorted(bars, key=lambda bar: bar.timestamp)
                  if bar.timestamp.astimezone(IST).date() < today]
        if len(closes) < LOOKBACK:
            return None
        return crushed(quote.last_price, closes)

    def request(self, expiry: date, chain: OptionChain) -> PaperTradeCreateRequest | None:
        if chain.underlying_spot is None:
            return None
        strike = strike_near(chain.underlying_spot)
        if strike not in {item.strike for item in chain.contracts if item.option_type == "CE"}:
            return None
        return PaperTradeCreateRequest(strategy_key="custom", expiry=expiry, lots=1, custom_legs=[
            PaperTradeCustomLegRequest(option_type="CE", side="BUY", strike=strike)])


if __name__ == "__main__":
    main(VixCrushRunner, CONFIG, __doc__)
