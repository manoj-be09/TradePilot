"""List NIFTY index-derivative expiry days from NSE's own F&O bhavcopies (contract data).

Usage (from the repo root):
  .venv/bin/python -I scripts/wingspan-expiries.py --sessions work/wingspan/daily_raw \
      --out work/events/nifty_expiries.json

A sample of daily F&O bhavcopies (about one session a week, 2008 onward) lists every NIFTY
futures and options expiry outstanding on that day. Each listed expiry that has passed is then
confirmed in the bhavcopy of the expiry day itself: a NIFTY contract with that expiry date must
appear there. Expiries still ahead are kept as "listed" with the first sampled day they appeared.
Only the expiry dates are kept; each downloaded file is read in memory and discarded. Research
only; nothing here feeds trading.
"""

import argparse
import json
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from packages.forecasting.nse_expiries import fetch, nifty_expiries  # noqa: E402
from packages.forecasting.wingspan_daily import build_inputs  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", type=Path, default=Path("work/wingspan/daily_raw"))
    parser.add_argument("--out", type=Path, default=Path("work/events/nifty_expiries.json"))
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--every", type=int, default=5)
    parser.add_argument("--pause", type=float, default=0.2)
    arguments = parser.parse_args()
    inputs = build_inputs(arguments.sessions, arguments.through)
    sessions = [day.day for day in inputs.calendars["NIFTY"] if day.special is None]
    state = json.loads(arguments.out.read_text()) if arguments.out.exists() else {
        "first_seen": {}, "monthly": [], "confirmed": [], "missing_files": [], "sampled": []}
    first_seen: dict[str, str] = state["first_seen"]
    monthly = set(state["monthly"])
    sampled = set(state["sampled"])

    def save() -> None:
        arguments.out.parent.mkdir(parents=True, exist_ok=True)
        state.update(first_seen=first_seen, monthly=sorted(monthly), sampled=sorted(sampled))
        arguments.out.write_text(json.dumps(state, indent=1, sort_keys=True))

    for at, day in enumerate(sessions):
        if at % arguments.every and at != len(sessions) - 1:
            continue
        if day.isoformat() in sampled:
            continue
        raw = fetch(day)
        sampled.add(day.isoformat())
        if raw is None:
            state["missing_files"].append(day.isoformat())
            continue
        listed, futures = nifty_expiries(raw)
        for expiry in listed:
            first_seen.setdefault(expiry.isoformat(), day.isoformat())
        monthly.update(expiry.isoformat() for expiry in futures)
        if len(sampled) % 50 == 0:
            save()
            print(f"sampled {len(sampled)} files, at {day}, {len(first_seen)} expiries",
                  flush=True)
        time.sleep(arguments.pause)
    save()
    confirmed = set(state["confirmed"])
    session_set = set(sessions)
    for text in sorted(first_seen):
        expiry = date.fromisoformat(text)
        if expiry > arguments.through or text in confirmed or expiry not in session_set:
            continue
        raw = fetch(expiry)
        if raw is not None and expiry in nifty_expiries(raw)[0]:
            confirmed.add(text)
        time.sleep(arguments.pause)
    state["confirmed"] = sorted(confirmed)
    state["unconfirmed_past"] = sorted(
        text for text in first_seen if date.fromisoformat(text) <= arguments.through
        and text not in confirmed)
    save()
    print(f"{len(confirmed)} confirmed, {len(state['unconfirmed_past'])} past unconfirmed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
