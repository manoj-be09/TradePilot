"""Private, prospective record of GIFT Nifty at about 08:45 IST, for a later pre-open study.

Upstox's public candle endpoint (read-only, no credential sent) serves one-minute GIFT Nifty
candles under `GLOBAL_INDEX|SGX NIFTY`, stamped in IST, from about late March 2025. That is
too short and too recent for a historical pre-open model, so none is built or backtested here.
Each weekday the nightly job keeps the 08:45 candle: in the morning shortly after 08:45
(`captured: "morning"`), or that evening if the morning was missed (`captured: "evening"`).
Records stay in work/ (private, never committed). Nothing reads them for forecasts or trading.
"""

import asyncio
import json
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from packages.forecasting.wingspan_data import IST, PublicCandleTransport, SourceError

KEY = "GLOBAL_INDEX|SGX NIFTY"
SNAPSHOT = time(8, 45)
RECORDS = Path("work/wingspan/gift_nifty/snapshots.jsonl")


def pick_snapshot(raw: bytes, day: date) -> list[Any] | None:
    """The minute candle stamped 08:45 IST on `day`, or the last one from 08:40 to 08:45."""
    payload = json.loads(raw)
    candles = payload.get("data", {}).get("candles") if isinstance(payload, dict) else None
    if payload.get("status") != "success" or not isinstance(candles, list):
        raise SourceError("GIFT Nifty candle response is not a successful payload")
    best: tuple[datetime, list[Any]] | None = None
    for row in candles:
        if not isinstance(row, list) or len(row) < 5:
            continue
        stamp = datetime.fromisoformat(row[0]).astimezone(IST)
        if stamp.date() != day or not time(8, 40) <= stamp.time() <= SNAPSHOT:
            continue
        if best is None or stamp > best[0]:
            best = (stamp, row)
    return None if best is None else best[1]


def recorded_days(path: Path = RECORDS) -> set[str]:
    if not path.exists():
        return set()
    return {json.loads(line)["day"] for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()}


def record(day: date, now: datetime, path: Path = RECORDS) -> str:
    """Append the day's 08:45 snapshot once. Returns what happened."""
    if day.isoformat() in recorded_days(path):
        return "already_recorded"
    if now.astimezone(IST) < datetime.combine(day, time(8, 46), IST):
        return "too_early"

    async def fetch() -> bytes:
        transport = PublicCandleTransport()
        try:
            async with httpx.AsyncClient(transport=transport, base_url="https://api.upstox.com",
                                         timeout=30.0) as client:
                response = await client.get(
                    f"/v3/historical-candle/{quote(KEY, safe='')}/minutes/1/{day}/{day}")
            if response.status_code != 200:
                raise SourceError(f"HTTP {response.status_code}")
            return response.content
        finally:
            await transport.aclose()

    row = pick_snapshot(asyncio.run(fetch()), day)
    if row is None:
        return "no_snapshot"
    local = now.astimezone(IST)
    entry = {"day": day.isoformat(), "candle_time": row[0], "open": row[1], "high": row[2],
             "low": row[3], "close": row[4], "source": f"upstox public candles {KEY}",
             "received_at": now.astimezone(timezone.utc).isoformat(),
             "captured": "morning" if local.date() == day and local.time() < time(9, 15)
             else "evening"}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")
    return f"recorded ({entry['captured']})"
