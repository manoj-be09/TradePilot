"""The trend-cheap runner: its entry rule and the ATM/+3% call spread 15 sessions out."""

import asyncio
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from test_dip_runner import _TODAY, Provider
from test_night_condor import factory  # noqa: F401

from apps.night_runner.main import setup
from apps.trend_cheap_runner.main import TrendCheapRunner, wants_entry
from packages.backtesting.history_backtest import _IST
from packages.market_data.contracts import HistoricalBar, OptionContract, Quote

_FAR = date(2025, 3, 27)  # 18 sessions after _TODAY; _NEXT (8) is too near
_AT = datetime.combine(_TODAY, time(15, 16), tzinfo=_IST)


class TrendProvider(Provider):
    def __init__(self, vix_now: Decimal) -> None:
        super().__init__(Decimal(22000), Decimal(22000))
        self.vix_now = vix_now

    async def get_option_contracts(self, underlying: str, expiry=None):
        return [*await super().get_option_contracts(underlying), OptionContract(
            instrument_key="NSE_FO|FARCE", trading_symbol="X", expiry=_FAR,
            strike=Decimal(22000), option_type="CE", lot_size=65, tick_size=Decimal("0.05"))]

    async def get_quote(self, key):
        return Quote(instrument_token=key, timestamp=datetime.combine(_TODAY, time(15, 15),
                                                                       tzinfo=_IST),
                     last_price=self.vix_now)

    async def get_historical(self, key, start, end, interval):
        # NIFTY drifted up to 21,900 (spot 22,000 is above its average); VIX sat at 15, then 14.
        days = [_TODAY - timedelta(days=n) for n in range(300, 0, -1)]
        value = (lambda i: Decimal(21000 + 3 * i)) if "Nifty" in key else (
            lambda i: Decimal(15 if i < 295 else 14))
        return [HistoricalBar(timestamp=datetime.combine(d, time(0), tzinfo=_IST), open=value(i),
                              high=value(i), low=value(i), close=value(i), volume=1)
                for i, d in enumerate(days)]


def test_entry_needs_trend_cheap_and_falling_vix():
    closes, vix = [Decimal(100)] * 49, [Decimal(15)] * 244 + [Decimal(16)] * 5
    assert wants_entry(Decimal(101), closes, Decimal(15), vix)
    assert not wants_entry(Decimal(99), closes, Decimal(15), vix)  # below the trend
    assert not wants_entry(Decimal(101), closes, Decimal(16), vix)  # VIX not lower than 5 back
    assert not wants_entry(Decimal(101), closes, Decimal(15),
                           [Decimal(10)] * 244 + [Decimal(16)] * 5)  # VIX above its median
    assert wants_entry(Decimal(101), closes[1:], Decimal(15), vix) is None


def test_a_signal_buys_the_atm_and_sells_the_three_percent_call_fifteen_sessions_out(
    factory, tmp_path  # noqa: F811
):
    setup(factory, tmp_path / "t.json", "tcs@tradepilot.test")
    opened: list = []

    async def open_trade(body, user, session, key, provider, **options):
        opened.append((body, key))

    runner = TrendCheapRunner(factory, TrendProvider(Decimal("13.5")), "tcs@tradepilot.test",
                              open_trade)
    assert asyncio.run(runner.cycle(_AT)) == "OPENED"
    [(body, key)] = opened
    assert key == "trendcheap_v1_20250327" and body.expiry == _FAR
    assert [(leg.side, leg.strike) for leg in body.custom_legs] == [
        ("BUY", Decimal(22000)), ("SELL", Decimal(22650))]


def test_no_entry_while_vix_is_not_falling(factory, tmp_path):  # noqa: F811
    setup(factory, tmp_path / "t.json", "tcs@tradepilot.test")

    async def open_trade(*_args, **_options):
        raise AssertionError("must not open")

    runner = TrendCheapRunner(factory, TrendProvider(Decimal(15)), "tcs@tradepilot.test",
                              open_trade)
    assert asyncio.run(runner.cycle(_AT)) == "NO_SIGNAL"
