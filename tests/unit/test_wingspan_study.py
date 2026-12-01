"""The frozen study: design runs cannot read the holdout; the holdout opens once, unchanged."""

import json
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from packages.forecasting.wingspan import WingspanSpec
from packages.forecasting.wingspan_data import Observation, SessionRecord
from packages.forecasting.wingspan_study import (
    WingspanStudy,
    calculation_digest,
    index_artifact,
    load_inputs,
    open_holdout,
    sessions_artifact,
    sha256,
    trial_manifest,
    vix_artifact,
    write_receipt,
)


def records(first: date, last: date, *, disputed: date | None = None) -> list[SessionRecord]:
    found = []
    day = first
    while day <= last:
        if day.weekday() < 5:
            price = Decimal(1000 + (day - first).days)
            observation = Observation(day, price, price + 5, price - 5, price + 1)
            if day == disputed:
                found.append(SessionRecord(day, "disputed", None, ("upstox", "yahoo")))
            else:
                found.append(SessionRecord(day, "cross_checked", observation,
                                           ("upstox", "yahoo")))
        day += timedelta(days=1)
    return found


def build(directory: Path, *, design_last: date = date(2022, 12, 30)) -> dict:
    periods = {"design": (date(2016, 10, 3), design_last),
               "holdout": (date(2023, 1, 2), date(2023, 3, 31))}
    digests, raw = {}, {}
    for period, (first, last) in periods.items():
        rows = {"NIFTY": records(first, last, disputed=date(2018, 3, 6)),
                "SENSEX": records(first, last), "VIX": records(first, last)}
        artifacts = {"NIFTY": index_artifact("NIFTY", "NSE_INDEX|Nifty 50", rows["NIFTY"]),
                     "SENSEX": index_artifact("SENSEX", "BSE_INDEX|SENSEX", rows["SENSEX"]),
                     "VIX": vix_artifact(rows["VIX"]), "sessions": sessions_artifact(rows)}
        (directory / period).mkdir(parents=True, exist_ok=True)
        for name, data in artifacts.items():
            (directory / period / f"{name}.json").write_bytes(data)
            digests[f"{period}/{name}"] = sha256(data)
            raw[f"{period}/{name}"] = data
    trials = {code: trial_manifest(raw[f"design/{code}"], raw[f"holdout/{code}"],
                                   experiment="wingspan-test", trials=1, budget=5)
              for code in ("NIFTY", "SENSEX")}
    return {"digests": digests, "trials": trials}


def study(built: dict, **changes) -> WingspanStudy:
    return WingspanStudy(**({
        "study_key": "wingspan-test", "objective": "Check the frozen holdout gate end to end.",
        "spec": asdict(WingspanSpec()), "trials": built["trials"],
        "artifact_digests": built["digests"], "calculation_digest": calculation_digest(),
        "design_log_digest": "c" * 64, "variants_tried": 3,
        "selection_rule": "Lowest mean pinball loss on the design period, as declared.",
        "uncertainty_note": "Synthetic fixture; no market data and no performance claim.",
        "frozen_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
    } | changes))


def test_design_inputs_load_without_reading_any_holdout_file(tmp_path):
    built = build(tmp_path)
    for name in ("NIFTY", "SENSEX", "VIX", "sessions"):
        (tmp_path / "holdout" / f"{name}.json").write_bytes(b"not even json")
    inputs = load_inputs(tmp_path, ["design"], built["trials"])
    nifty = inputs.indices["NIFTY"].calendar
    assert nifty[-1].day == date(2022, 12, 30) and max(inputs.vix) == date(2022, 12, 30)
    disputed = next(day for day in nifty if day.day == date(2018, 3, 6))
    assert disputed.candle is None  # a known session with no usable data stays empty
    assert all(day.day <= date(2022, 12, 31) for day in inputs.indices["SENSEX"].calendar)


def test_a_design_artifact_running_into_the_holdout_is_rejected(tmp_path):
    built = build(tmp_path)
    leaky = index_artifact("NIFTY", "NSE_INDEX|Nifty 50",
                           records(date(2016, 10, 3), date(2023, 1, 6)))
    (tmp_path / "design" / "NIFTY.json").write_bytes(leaky)
    with pytest.raises(ValueError, match="Dataset bytes"):
        load_inputs(tmp_path, ["design"], built["trials"])
    # Even with its digest pinned, input past the design period is refused.
    pinned = built["trials"]["NIFTY"].model_copy(update={"dataset_digest": sha256(leaky)})
    with pytest.raises(ValueError, match="coverage"):
        load_inputs(tmp_path, ["design"], built["trials"] | {"NIFTY": pinned})
    with pytest.raises(ValidationError):  # overlapping windows cannot even be declared
        trial_manifest(leaky, (tmp_path / "holdout" / "NIFTY.json").read_bytes(),
                       experiment="wingspan-test", trials=1, budget=5)


def test_holdout_opens_once_and_only_while_everything_matches(tmp_path):
    built = build(tmp_path)
    frozen = study(built)
    receipt = tmp_path / "receipt.json"
    inputs = open_holdout(tmp_path, frozen, receipt)
    assert inputs.indices["NIFTY"].calendar[-1].day == date(2023, 3, 31)
    write_receipt(receipt, frozen, b"results")
    assert json.loads(receipt.read_text())["study_digest"] == frozen.manifest_digest
    with pytest.raises(ValueError, match="already been run"):
        open_holdout(tmp_path, frozen, receipt)
    with pytest.raises(FileExistsError):
        write_receipt(receipt, frozen, b"again")


def test_holdout_refuses_changed_artifacts_or_calculation_source(tmp_path):
    built = build(tmp_path)
    receipt = tmp_path / "receipt.json"
    path = tmp_path / "holdout" / "VIX.json"
    path.write_bytes(path.read_bytes().replace(b'"', b'"', 1) + b" ")
    with pytest.raises(ValueError, match="pinned digest"):
        open_holdout(tmp_path, study(built), receipt)
    with pytest.raises(ValueError, match="Calculation source"):
        open_holdout(tmp_path, study(built, calculation_digest="0" * 64), receipt)
    assert not receipt.exists()


def test_frozen_manifest_is_canonical_and_validates_its_spec(tmp_path):
    built = build(tmp_path)
    first, second = study(built), study(built)
    assert first.manifest_digest == second.manifest_digest
    with pytest.raises(ValidationError):
        first.variants_tried = 4
    with pytest.raises((ValidationError, TypeError)):
        study(built, spec={"not_a_choice": 1})
    with pytest.raises(ValidationError):
        study(built, holdout_start=date(2022, 6, 1))


def test_artifact_and_sessions_file_must_agree_about_every_date(tmp_path):
    built = build(tmp_path)
    path = tmp_path / "design" / "sessions.json"
    sessions = json.loads(path.read_text())
    row = next(item for item in sessions["SENSEX"] if item["day"] == "2019-05-07")
    row["status"] = "disputed"  # the artifact still holds a bar for it
    path.write_text(json.dumps(sessions))
    with pytest.raises(ValueError, match="disagree"):
        load_inputs(tmp_path, ["design"], built["trials"])
