"""HTTP adapter of the Kaufland plugin, mounted under /api/v1/plugins/kaufland."""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.permissions import require_permission
from app.db.session import get_db
from app.plugins.kaufland import core_adapter as core
from app.plugins.kaufland import runtime
from app.plugins.kaufland.client import KauflandClient
from app.plugins.kaufland.config import KauflandConfig
from app.plugins.kaufland.errors import KauflandNotConfiguredError, KauflandShipmentError
from app.plugins.kaufland.repository import KauflandOrderUnitRepository, KauflandSyncStateRepository
from app.plugins.kaufland.shipping import ShipmentConfirmer
from app.core.utils import utc_now

router = APIRouter(prefix="/kaufland", tags=["Plugin: Kaufland"])

MANAGE_PERMISSION = "orders:manage"


class ShipmentBody(BaseModel):
    carrier: str = Field("", max_length=40)
    tracking_number: str = Field("", max_length=120)


def get_kaufland_config(db: Session = Depends(get_db)) -> KauflandConfig:
    return core.config_of(db)


def get_shipment_confirmer(config: KauflandConfig = Depends(get_kaufland_config), db: Session = Depends(get_db)) -> ShipmentConfirmer:
    return ShipmentConfirmer(
        KauflandClient(config).send_order_unit, KauflandOrderUnitRepository(db), core.tracking_lookup(db),
        config.default_carrier, utc_now,
    )


def _status_view(config: KauflandConfig, db: Session) -> Dict[str, Any]:
    repo = KauflandSyncStateRepository(db)
    state = repo.get(config.storefront)
    view: Dict[str, Any] = {"configured": config.configured, "storefront": config.storefront, "auto_import": config.auto_import, "has_run": state is not None and state.last_run_at is not None}
    if state is not None:
        view.update({
            "cursor": state.cursor, "last_run_at": state.last_run_at.isoformat() if state.last_run_at else None,
            "imported": state.last_imported, "duplicates": state.last_duplicates, "skipped": state.last_skipped,
            "failed": state.last_failed, "unmatched_skus": repo.unmatched(state), "error": state.last_error,
        })
    return view


@router.get("/status", dependencies=[Depends(require_permission(MANAGE_PERMISSION))])
def sync_status(config: KauflandConfig = Depends(get_kaufland_config), db: Session = Depends(get_db)) -> Dict[str, Any]:
    return _status_view(config, db)


@router.post("/import", dependencies=[Depends(require_permission(MANAGE_PERMISSION))])
def import_orders(config: KauflandConfig = Depends(get_kaufland_config), db: Session = Depends(get_db)) -> Dict[str, Any]:
    try:
        runtime.import_now(db, config)
    except KauflandNotConfiguredError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc))
    return _status_view(config, db)


@router.post("/orders/{order_id}/shipment", dependencies=[Depends(require_permission(MANAGE_PERMISSION))])
def confirm_shipment(order_id: int, body: Optional[ShipmentBody] = None, confirmer: ShipmentConfirmer = Depends(get_shipment_confirmer)) -> Dict[str, Any]:
    body = body or ShipmentBody()
    try:
        result = confirmer.confirm(order_id, body.carrier, body.tracking_number)
    except KauflandShipmentError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc))
    return {"confirmed": result.confirmed, "already_confirmed": result.already_confirmed, "carrier": result.carrier, "tracking_number": result.tracking_number}
