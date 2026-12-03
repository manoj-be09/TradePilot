"""NIFTY index-derivative expiry dates from NSE's own F&O bhavcopies (contract data).

Only expiry dates are read; each file is parsed in memory and discarded. Research only.
"""

import csv
import io
import json
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime
from pathlib import Path

HOST = "https://nsearchives.nseindia.com/"
UDIFF_FROM = date(2024, 7, 8)  # NSE moved F&O bhavcopies to the UDiFF format that day
_AGENT = "research-script/1.0"
LIVE = Path("work/wingspan/daily_raw/nifty_expiries_live.json")


def bhavcopy_url(day: date) -> str:
    if day >= UDIFF_FROM:
        return f"{HOST}content/fo/BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
    month = day.strftime("%b").upper()
    return (f"{HOST}content/historical/DERIVATIVES/{day:%Y}/{month}/"
            f"fo{day:%d}{month}{day:%Y}bhav.csv.zip")


def fetch(day: date) -> bytes | None:
    """One day's F&O bhavcopy; None when NSE has no file for that day."""
    request = urllib.request.Request(bhavcopy_url(day), headers={"User-Agent": _AGENT})
    try:
        with urllib.request.urlopen(request, timeout=90) as response:  # noqa: S310  # nosec B310
            return bytes(response.read())
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def nifty_expiries(raw: bytes) -> tuple[set[date], set[date]]:
    """(every NIFTY index-derivative expiry listed, those with a NIFTY future) in one file."""
    archive = zipfile.ZipFile(io.BytesIO(raw))
    text = archive.read(archive.namelist()[0]).decode("utf-8-sig")
    listed: set[date] = set()
    futures: set[date] = set()
    for row in csv.DictReader(io.StringIO(text)):
        if "TckrSymb" in row:
            if row["TckrSymb"] != "NIFTY" or row["FinInstrmTp"] not in ("IDF", "IDO"):
                continue
            expiry = date.fromisoformat(row["XpryDt"])
            future = row["FinInstrmTp"] == "IDF"
        else:
            if row.get("SYMBOL", "").strip() != "NIFTY" or row.get("INSTRUMENT", "").strip() \
                    not in ("FUTIDX", "OPTIDX"):
                continue
            expiry = datetime.strptime(row["EXPIRY_DT"].strip(), "%d-%b-%Y").date()
            future = row["INSTRUMENT"].strip() == "FUTIDX"
        listed.add(expiry)
        if future:
            futures.add(expiry)
    return listed, futures


def record_listing(day: date, path: Path = LIVE) -> str:
    """Keep the expiries NSE listed on `day` (private; read by the frozen v2 model)."""
    store = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if day.isoformat() in store:
        return "already_recorded"
    raw = fetch(day)
    if raw is None:
        return "no_file_yet"
    listed, futures = nifty_expiries(raw)
    store[day.isoformat()] = {"listed": sorted(d.isoformat() for d in listed),
                              "futures": sorted(d.isoformat() for d in futures)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store, indent=1, sort_keys=True), encoding="utf-8")
    return "recorded"
