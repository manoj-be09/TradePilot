"""The VIXCRUSH runner buys one ATM call when India VIX is 15% below its close five sessions ago."""

import asyncio
from datetime import datetime, time, timedelta
from decimal import Decimal

from test_dip_runner import _NEXT, _TODAY, Provider
from test_night_condor import factory  # noqa: F401

from apps.dip_runner.main import EXIT_POLICY
from apps.night_runner.main import setup
from apps.vixcrush_runner.main import VixCrushRunner, crushed
from packages.backtesting.history_backtest import _IST
from packages.market_data.contracts import Quote

_AT = datetime.combine(_TODAY, time(15, 16), tzinfo=_IST)


class VixProvider(Provider):
    def __init__(self, vix_now: Decimal, quote_age: timedelta = timedelta(0)) -> None:
        super().__init__(Decimal(22010), Decimal(22300))  # the index itself did not fall
        self.vix_now, self.quote_age = vix_now, quote_age

    async def get_quote(self, key):
        assert key == "NSE_INDEX|India VIX"
        stamp = datetime.combine(_TODAY, time(15, 15), tzinfo=_IST) - self.quote_age
        return Quote(instrument_token=key, timestamp=stamp, last_price=self.vix_now)

    async def get_historical(self, key, start, end, interval):
        bars = await super().get_historical(key, start, end, interval)
        # VIX closes 20, 18, 18, 18, 18 for the five sessions before today.
        return [bar.model_copy(update={"close": Decimal(20 if i == 0 else 18)})
                for i, bar in enumerate(bars)]


def _run(provider, opened, factory):  # noqa: F811
    async def open_trade(body, user, session, key, provider, **options):
        opened.append((body, key, options))

    return asyncio.run(VixCrushRunner(factory, provider, "vix@tradepilot.test",
                                      open_trade).cycle(_AT))


def test_crush_needs_vix_fifteen_percent_below_five_sessions_ago():
    closes = [Decimal(20)] + [Decimal(18)] * 4
    assert crushed(Decimal(17), closes) and not crushed(Decimal("17.1"), closes)
    assert not crushed(Decimal(10), closes[1:])  # too little history


def test_a_crush_buys_one_atm_call_of_the_first_expiry_five_sessions_out(factory, tmp_path):  # noqa: F811
    setup(factory, tmp_path / "v.json", "vix@tradepilot.test")
    opened: list = []
    assert _run(VixProvider(Decimal(16)), opened, factory) == "OPENED"
    [(body, key, options)] = opened
    assert key == "vixcrush_v1_20250313" and body.expiry == _NEXT
    assert [(leg.side, leg.option_type, leg.strike) for leg in body.custom_legs] == [
        ("BUY", "CE", Decimal(22000))]
    assert options["exit_policy"] == EXIT_POLICY and "not promoted" in options["custom_name"]


def test_no_crush_or_a_stale_vix_quote_opens_nothing(factory, tmp_path):  # noqa: F811
    setup(factory, tmp_path / "v.json", "vix@tradepilot.test")
    opened: list = []
    assert _run(VixProvider(Decimal(18)), opened, factory) == "NO_SIGNAL"
    assert _run(VixProvider(Decimal(16), timedelta(minutes=10)), opened, factory) == "NO_DATA"
    assert opened == []
