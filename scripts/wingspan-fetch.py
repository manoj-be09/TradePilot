"""Download Wingspan's raw daily index data into work/ (private; never committed).

Usage (from the repo root):
  .venv/bin/python -I scripts/wingspan-fetch.py --directory work/wingspan/raw \
      --first 2008-01-01 --last 2026-11-30

Sources: Upstox public daily candles through the existing provider (no credential is sent;
see `PublicCandleTransport`), Yahoo Finance chart data, then NSE's public `ind_close_all`
archive one file per candidate session. Resumable; a repeated refusal stops the run rather
than trying another way in. Every response is stored as received with its SHA-256 and
receipt time in `fetch_log.jsonl`.
"""

import argparse
import asyncio
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from packages.forecasting.wingspan_data import (  # noqa: E402
    INSTRUMENTS,
    PublicCandleTransport,
    bars_by_day,
    nse_archive_name,
    parse_upstox_payload,
    parse_yahoo_chart,
)
from packages.market_data.upstox import UpstoxMarketDataProvider  # noqa: E402
from packages.paper_trading.equity import ZONE  # noqa: E402
from packages.paper_trading.official_index_close import archive_url  # noqa: E402

_USER_AGENT = "research-script/1.0"
_TIMEOUT_SECONDS = 60
_REFUSALS_BEFORE_STOP = 3
_YAHOO_HOST = "https://query1.finance.yahoo.com"
_NSE_HOSTS = ("https://archives.nseindia.com/", "https://nsearchives.nseindia.com/")
# The provider always builds a bearer header; the transport drops it, so this never leaves.
_NO_TOKEN = "public-endpoint-no-credential"


def _log(directory: Path, url: str, status: int, body: bytes | None, saved: Path | None) -> None:
    entry = {"url": url, "status": status, "received_at": datetime.now(timezone.utc).isoformat(),
             "bytes": None if body is None else len(body),
             "sha256": None if body is None else hashlib.sha256(body).hexdigest(),
             "file": None if saved is None else saved.name}
    with (directory / "fetch_log.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def _chunks(first: date, last: date, years: int = 9) -> list[tuple[date, date]]:
    spans = []
    start = first
    while start <= last:
        end = min(date(start.year + years, 12, 31), last)
        spans.append((start, end))
        start = end + timedelta(days=1)
    return spans


async def _upstox(directory: Path, first: date, last: date) -> None:
    target = directory / "upstox"
    target.mkdir(parents=True, exist_ok=True)
    for code, instrument in INSTRUMENTS.items():
        for start, end in _chunks(first, last):
            path = target / f"{code}_{start}_{end}.json"
            if path.exists():
                continue
            transport = PublicCandleTransport()
            provider = UpstoxMarketDataProvider(_NO_TOKEN, transport=transport)
            bars = await provider.get_historical(
                instrument.upstox_key, datetime.combine(start, datetime.min.time(), ZONE),
                datetime.combine(end, datetime.min.time(), ZONE), "1d")
            await transport.aclose()
            url, body, _ = transport.received[-1]
            path.write_bytes(body)
            _log(directory, url, 200, body, path)
            days, conflicts = bars_by_day(bars)
            span = f"{min(days)}..{max(days)}" if days else "none"
            print(f"upstox {code} {start}..{end}: {len(days)} sessions ({span}), "
                  f"{len(conflicts)} dates with conflicting bars", flush=True)


def _get(url: str) -> tuple[int, bytes | None, str]:
    if not url.startswith((_YAHOO_HOST + "/", *_NSE_HOSTS)):
        raise ValueError("Refusing a host outside the declared sources")
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
            kind = response.headers.get("Content-Type", "")
            return int(response.status), bytes(response.read()), kind
    except urllib.error.HTTPError as error:
        return int(error.code), None, ""


def _yahoo(directory: Path, first: date, last: date) -> dict[str, list[date]]:
    target = directory / "yahoo"
    target.mkdir(parents=True, exist_ok=True)
    start = int(datetime.combine(first, datetime.min.time(), ZONE).timestamp())
    end = int(datetime.combine(last + timedelta(days=1), datetime.min.time(), ZONE).timestamp())
    days: dict[str, list[date]] = {}
    for code, instrument in INSTRUMENTS.items():
        path = target / f"{code}.json"
        if not path.exists():
            url = (f"{_YAHOO_HOST}/v8/finance/chart/{quote(instrument.yahoo_symbol, safe='')}"
                   f"?period1={start}&period2={end}&interval=1d&events=history")
            status, body, _ = _get(url)
            _log(directory, url, status, body, path if body else None)
            if status != 200 or body is None:
                raise SystemExit(f"Yahoo refused {instrument.yahoo_symbol} with HTTP {status}")
            path.write_bytes(body)
        rows, unusable = parse_yahoo_chart(path.read_bytes())
        days[code] = [row.day for row in rows]
        print(f"yahoo {code}: {len(rows)} usable rows, {unusable} unusable", flush=True)
    return days


def _nse_candidates(first: date, last: date, extra: set[date]) -> list[date]:
    span = (last - first).days + 1
    weekdays = {first + timedelta(days=i) for i in range(span)
                if (first + timedelta(days=i)).weekday() < 5}
    return sorted(day for day in weekdays | extra if first <= day <= last)


def _nse(directory: Path, days: list[date], pause: float) -> None:
    target = directory / "nse"
    target.mkdir(parents=True, exist_ok=True)
    absent_path = directory / "nse_absent.json"
    absent = set(json.loads(absent_path.read_text(encoding="utf-8"))) if absent_path.exists() \
        else set()
    fetched = refusals = 0
    for day in days:
        path = target / nse_archive_name(day)
        if path.exists() or day.isoformat() in absent:
            continue
        url = archive_url(day)
        status, body, kind = _get(url)
        if status == 200 and body is not None and kind.split(";")[0].strip() == "text/csv":
            path.write_bytes(body)
            _log(directory, url, status, body, path)
            fetched += 1
        elif status == 404:
            absent.add(day.isoformat())
            _log(directory, url, status, None, None)
            absent_path.write_text(json.dumps(sorted(absent)), encoding="utf-8")
        else:
            refusals += 1
            _log(directory, url, status, body, None)
            print(f"nse {day} answered HTTP {status} ({kind})", flush=True)
            if refusals >= _REFUSALS_BEFORE_STOP:
                raise SystemExit("Stopped: the NSE archive refused repeatedly")
        if fetched and fetched % 200 == 0:
            print(f"nse fetched {fetched} files so far (at {day})", flush=True)
        time.sleep(pause)
    print(f"nse: fetched {fetched}, absent {len(absent)}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path("work/wingspan/raw"))
    parser.add_argument("--first", type=date.fromisoformat, default=date(2008, 1, 1))
    parser.add_argument("--last", type=date.fromisoformat, required=True)
    parser.add_argument("--nse-first", type=date.fromisoformat, default=date(2012, 1, 1),
                        help="NSE publishes ind_close_all from 2012")
    parser.add_argument("--pause", type=float, default=0.3)
    parser.add_argument("--skip-nse", action="store_true")
    arguments = parser.parse_args()
    if arguments.last >= datetime.now(ZONE).date():
        raise SystemExit("--last must be a completed session date before today (IST)")
    arguments.directory.mkdir(parents=True, exist_ok=True)
    asyncio.run(_upstox(arguments.directory, arguments.first, arguments.last))
    yahoo_days = _yahoo(arguments.directory, arguments.first, arguments.last)
    if arguments.skip_nse:
        return 0
    upstox_days: set[date] = set()
    for path in (arguments.directory / "upstox").glob("*.json"):
        if path.name.startswith(("NIFTY_", "VIX_")):
            upstox_days.update(bars_by_day(parse_upstox_payload(path.read_bytes()))[0])
    weekend = {day for day in upstox_days | set(yahoo_days["NIFTY"]) | set(yahoo_days["VIX"])
               if day.weekday() >= 5}
    days = _nse_candidates(arguments.nse_first, arguments.last, weekend)
    _nse(arguments.directory, days, arguments.pause)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
