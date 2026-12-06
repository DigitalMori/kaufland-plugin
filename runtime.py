"""Composition root: wires the importer to the core and exposes one pass (route and scheduled job share it)."""

import logging
from typing import Any, Callable, Dict, Optional

import httpx

from app.core.collaborators import get_event_bus
from app.core.utils import utc_now
from app.plugins.kaufland import core_adapter as core
from app.plugins.kaufland.client import KauflandClient
from app.plugins.kaufland.config import KauflandConfig
from app.plugins.kaufland.errors import KauflandNotConfiguredError, KauflandShipmentError
from app.plugins.kaufland.importer import ImportSummary, KauflandImporter, store_summary
from app.plugins.kaufland.shipping import ShipmentConfirmer
from app.plugins.kaufland.repository import KauflandOrderUnitRepository, KauflandSyncStateRepository

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 900
STATUS_CHANGED = "order.status_changed"
SHIPPED = "shipped"


def import_now(session: Any, config: KauflandConfig, transport: Optional[httpx.BaseTransport] = None,
               orders: Any = None, clock: Callable[[], Any] = utc_now) -> ImportSummary:
    """One import pass for the configured storefront; the outcome is stored in ``kaufland_sync_state``."""
    if not config.configured:
        raise KauflandNotConfiguredError("Kaufland is not configured.")
    client = KauflandClient(config, transport=transport)
    states = KauflandSyncStateRepository(session)
    state = states.get_or_create(config.storefront)
    importer = KauflandImporter(
        fetch_units=lambda since: client.order_units(config.storefront, since),
        orders=orders if orders is not None else core.order_import_port(session),
        units=KauflandOrderUnitRepository(session),
        clock=clock,
    )
    summary, cursor = importer.run(state.cursor)
    store_summary(state, summary, cursor, clock())
    states.commit()
    return summary


def scheduled_import() -> Optional[Dict[str, Any]]:
    """The core's periodic job: only while the plugin is enabled, configured and auto-import is on."""
    with core.unit_of_work() as uow:
        session = uow.session
        if not core.plugin_enabled(session):
            return None
        config = core.config_of(session)
        if not (config.configured and config.auto_import):
            return None
        summary = import_now(session, config)
        return {"imported": summary.imported, "failed": summary.failed}


def confirmer_for(session: Any, config: KauflandConfig) -> ShipmentConfirmer:
    return ShipmentConfirmer(
        KauflandClient(config).send_order_unit, KauflandOrderUnitRepository(session), core.tracking_lookup(session),
        config.default_carrier, utc_now,
    )


def on_status_changed(**event: Any) -> None:
    """Order moved to *shipped*: confirm carrier and tracking to Kaufland. Never raises (the order flow must not break)."""
    if event.get("new_status") != SHIPPED:
        return
    try:
        with core.unit_of_work() as uow:
            session = uow.session
            if not core.plugin_enabled(session):
                return
            config = core.config_of(session)
            order_id = int(event["order_id"])
            if config.configured and KauflandOrderUnitRepository(session).for_order(order_id):  # not a Kaufland order: nothing to do
                confirmer_for(session, config).confirm(order_id)
    except KauflandShipmentError as exc:
        logger.warning("Kaufland shipment confirmation not sent: %s", exc)
    except Exception:
        logger.error("Kaufland shipment confirmation crashed", exc_info=True)


def subscribe(bus: Optional[Any] = None) -> None:
    (bus or get_event_bus()).subscribe(STATUS_CHANGED, on_status_changed)


def unsubscribe(bus: Optional[Any] = None) -> None:
    (bus or get_event_bus()).unsubscribe(STATUS_CHANGED, on_status_changed)
