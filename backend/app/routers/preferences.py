"""Personal reporting preferences."""

from __future__ import annotations

from pydantic import BaseModel
from fastapi import APIRouter, Depends

from .. import db
from ..services import consumption_preferences
from ..services.scope import Scope, get_scope

router = APIRouter(prefix="/api/preferences", tags=["preferences"])


class ConsumptionPreferencesIn(BaseModel):
    include_income: bool = False
    include_transfer: bool = False


@router.get("/consumption")
def get_consumption_preferences(scope: Scope = Depends(get_scope)):
    with db.connect() as conn:
        preferences = consumption_preferences.get(conn, scope.user_id)
    return {"ok": True, "preferences": preferences}


@router.put("/consumption")
def update_consumption_preferences(
    payload: ConsumptionPreferencesIn,
    scope: Scope = Depends(get_scope),
):
    with db.connect() as conn:
        preferences = consumption_preferences.save(
            conn,
            scope.user_id,
            payload.model_dump(),
        )
    return {"ok": True, "preferences": preferences}
