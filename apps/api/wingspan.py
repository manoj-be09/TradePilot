"""Read-only, owner-only view of Wingspan's research forecasts and forward track record.

Simulated statistical estimates for research, not investment advice. This route only reads the
append-only store the nightly job writes; it fetches nothing and changes nothing.
"""

from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from apps.api.auth import Role, SessionDep, require_roles
from packages.database.models import User
from packages.forecasting.wingspan_models import active_models
from packages.forecasting.wingspan_store import overview

router = APIRouter(prefix="/analytics", tags=["analytics"])
OwnerUser = Annotated[User, Depends(require_roles(Role.ADMIN))]


@router.get("/wingspan")
def wingspan(session: SessionDep, user: OwnerUser) -> dict[str, Any]:
    del user
    return overview(session, [model.key for model in active_models()],
                    datetime.now(timezone.utc))
