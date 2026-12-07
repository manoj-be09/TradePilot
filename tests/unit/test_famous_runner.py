"""The famous-methods runner: tail hedge put, narrow iron condor and weekly put credit spread."""

import asyncio
import sys
import types
from datetime import date, datetime, time
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from test_dip_runner import _TODAY, Provider
from test_night_condor import factory  # noqa: F401

from apps.dip_runner.main import EXIT_POLICY
from apps.famous_runner.main import FamousRunner, NarrowCondor, TailHedge
from apps.night_runner.main import setup
from packages.backtesting.history_backtest import _IST
from packages.database.models import User
from packages.market_data.contracts import OptionChain, OptionContract, OptionContractQuote, Quote

_AT = datetime.combine(_TODAY, time(15, 16), tzinfo=_IST)
# 3, 8, 23 and 37 sessions after Monday 3 March 2025.
_EXPIRIES = (date(2025, 3, 6), date(2025, 3, 13), date(2025, 4, 3), date(2025, 4, 24))
_EMAIL = "famous@tradepilot.test"


class ChainProvider(Provider):
    def __init__(self, missing: tuple[str, int] | None = None) -> None:
        super().__init__(Decimal(22000), Decimal(22000))
        self.missing = missing

    async def get_option_contracts(self, underlying: str, expiry=None):
        return [OptionContract(instrument_key=f"NSE_FO|{e}", trading_symbol="X", expiry=e,
                               strike=Decimal(22000), option_type="CE", lot_size=65,
                               tick_size=Decimal("0.05")) for e in _EXPIRIES]

    async def get_option_chain(self, underlying: str, expiry: date):
        at = datetime.combine(_TODAY, time(15, 15), tzinfo=_IST)
        contracts = []
        for kind in ("CE", "PE"):
            for strike in range(19000, 25050, 50):
                if (kind, strike) == self.missing:
                    continue
                mid = Decimal(max(5, 300 - abs(strike - 22000) // 10))
                token = f"NSE_FO|{kind}{strike}"
                contracts.append(OptionContractQuote(
                    instrument_token=token, expiry=expiry, strike=Decimal(strike), option_type=kind,
                    quote=Quote(instrument_token=token, timestamp=at, last_price=mid,
                                             bid=mid - 1, ask=mid + 1)))
        return OptionChain(underlying="NIFTY", underlying_spot=self.spot, expiry=expiry,
                           as_of=at, contracts=contracts)


def _opener(opened):
    async def open_trade(body, user, session, key, provider, **options):
        opened.append((body, key, options))
    return open_trade


def _legs(body):
    return [(leg.side, leg.option_type, leg.strike) for leg in body.custom_legs]


def test_each_rule_opens_its_shape_on_its_expiry(factory, tmp_path):  # noqa: F811
    setup(factory, tmp_path / "f.json", _EMAIL)
    opened: list = []
    runner = FamousRunner(factory, ChainProvider(), _EMAIL, _opener(opened))
    status = asyncio.run(runner.cycle(_AT))
    assert status == ("Tail hedge put: OPENED; Narrow iron condor: OPENED; "
                      "Weekly put credit spread: OPENED")
    (put, put_key, put_opts), (ic, ic_key, _), (spread, spread_key, _) = opened
    assert put_key == "tailhedge_v1_20250403" and _legs(put) == [("BUY", "PE", Decimal(20900))]
    assert put_opts["exit_policy"] == EXIT_POLICY and "not promoted" in put_opts["custom_name"]
    assert ic_key == "narrowic_v1_20250424" and _legs(ic) == [
        ("BUY", "PE", Decimal(20600)), ("SELL", "PE", Decimal(20900)),
        ("SELL", "CE", Decimal(23100)), ("BUY", "CE", Decimal(23400))]
    # Credit at bid/ask: (189 + 189 - 161 - 161) x 65 = 3,640; the target is half.
    assert ic.target_profit_amount == Decimal(1820)
    assert spread_key == "putcredit_v1_20250313" and _legs(spread) == [
        ("SELL", "PE", Decimal(21550)), ("BUY", "PE", Decimal(21250))]
    assert spread.target_profit_amount is None


def test_a_missing_wing_never_opens_a_naked_short(factory, tmp_path):  # noqa: F811
    setup(factory, tmp_path / "f.json", _EMAIL)
    opened: list = []
    rule = NarrowCondor(factory, ChainProvider(missing=("CE", 23400)), _EMAIL, _opener(opened))
    assert asyncio.run(rule.cycle(_AT)) == "NO_STRIKES" and opened == []


def test_an_open_trade_holds_the_one_at_a_time_rules(factory, tmp_path, monkeypatch):  # noqa: F811
    setup(factory, tmp_path / "f.json", _EMAIL)
    opened: list = []
    monkeypatch.setattr(TailHedge, "_open_trades", lambda self, session: [object()])
    rule = TailHedge(factory, ChainProvider(), _EMAIL, _opener(opened))
    assert asyncio.run(rule.cycle(_AT)) == "HOLDING" and opened == []


def test_condors_close_with_ten_sessions_left(factory, tmp_path, monkeypatch):  # noqa: F811
    setup(factory, tmp_path / "f.json", _EMAIL)
    with factory() as session:
        owner = session.scalar(select(User).where(User.email == _EMAIL)).id
    late = types.SimpleNamespace(id=uuid4(), user_id=owner, expiry=date(2025, 3, 14))  # 9 left
    early = types.SimpleNamespace(id=uuid4(), user_id=owner, expiry=date(2025, 3, 18))  # 11
    closed: list = []

    async def close_paper_trade(trade_id, user, session):
        closed.append(trade_id)

    monkeypatch.setitem(sys.modules, "apps.api.main",
                        types.SimpleNamespace(close_paper_trade=close_paper_trade))
    monkeypatch.setattr(NarrowCondor, "_open_trades", lambda self, session: [late, early])
    rule = NarrowCondor(factory, ChainProvider(), _EMAIL, _opener([]))
    assert asyncio.run(rule.cycle(_AT)) == "HOLDING"
    assert closed == [late.id]
