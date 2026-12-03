"""The frozen Wingspan models issued every evening: v1 always, v2 once its spec is frozen.

v2's frozen spec lives in `data/wingspan_v2_frozen.json` (a spec and digests, no market data).
It is issued only while its calculation source, event calendar and expiry list still match
the digest pinned at the freeze; otherwise it abstains with `code_changed`.

Simulated statistical estimate for research. Not investment advice.
"""

import hashlib
import json
from pathlib import Path

from packages.forecasting.nse_expiries import LIVE
from packages.forecasting.wingspan_daily import V1, V1_SPEC, ModelVersion
from packages.forecasting.wingspan_study import CALCULATION_FILES, ROOT
from packages.forecasting.wingspan_v2 import (
    EVENTS_CSV,
    EXPIRIES_JSON,
    V2Spec,
    load_events,
    load_expiries,
    make_runner,
)

V2_FROZEN = Path(__file__).resolve().parent / "data" / "wingspan_v2_frozen.json"
V2_FILES = (*CALCULATION_FILES, "packages/forecasting/wingspan_v2.py")


def v2_calculation_digest() -> str:
    """Code, event calendar and expiry list, hashed with names and byte boundaries."""
    digest = hashlib.sha256()
    paths = [ROOT / name for name in V2_FILES] + [EVENTS_CSV, EXPIRIES_JSON]
    for path in paths:
        source = path.read_bytes().replace(b"\r\n", b"\n") if path.exists() else b""
        digest.update(path.name.encode("utf-8") + b"\0")
        digest.update(len(source).to_bytes(8, "big"))
        digest.update(source)
    return digest.hexdigest()


def frozen_v2() -> ModelVersion | None:
    if not V2_FROZEN.exists():
        return None
    frozen = json.loads(V2_FROZEN.read_text(encoding="utf-8"))
    spec = frozen["spec"]
    if spec["base"] != V1_SPEC.describe():
        raise ValueError("The frozen v2 spec must build on frozen v1")
    v2 = V2Spec(V1_SPEC, terms=tuple(spec["terms"]), parts=tuple(spec["parts"]),
                pooled_expiry=spec["pooled_expiry"], matched=spec["matched"],
                scaled=spec["scaled"])
    return ModelVersion(
        key=frozen["model_key"], spec=spec, calculation_digest=frozen["calculation_digest"],
        calculation=v2_calculation_digest,
        runner=make_runner(v2, load_events(), lambda: load_expiries(live=LIVE)))


def active_models() -> tuple[ModelVersion, ...]:
    v2 = frozen_v2()
    return (V1,) if v2 is None else (V1, v2)
