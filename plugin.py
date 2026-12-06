from typing import Any, Dict, List, Optional

from fastapi import APIRouter
from sqlalchemy.orm import Session

from app.core.background import PeriodicJob
from app.core.i18n import N_
from app.core.plugins import BasePlugin
from app.plugins.kaufland import runtime
from app.plugins.kaufland.config import AUTO_IMPORT_KEY, CLIENT_KEY_KEY, DEFAULT_CARRIER_KEY, SECRET_KEY_KEY, STOREFRONT_KEY
from app.plugins.kaufland.models import KauflandOrderUnitORM, KauflandSyncStateORM
from app.plugins.kaufland.router import MANAGE_PERMISSION, router as kaufland_router

ADMIN_TEMPLATE = "kaufland/templates/admin.jinja2"


class KauflandPlugin(BasePlugin):
    """Imports Kaufland.de Global Marketplace orders and confirms their shipment."""

    id = "kaufland"
    name = "Kaufland"
    version = "1.0.0"
    description = "Import Kaufland Global Marketplace orders into ZenShop and confirm shipments with the tracking number."
    author = "ZenShop Team"

    def __init__(self) -> None:
        runtime.subscribe()

    def on_uninstall(self, session: Session) -> None:
        runtime.unsubscribe()

    def get_models(self) -> List[Any]:
        return [KauflandSyncStateORM, KauflandOrderUnitORM]

    def get_api_router(self) -> Optional[APIRouter]:
        return kaufland_router

    def get_background_jobs(self) -> List[Any]:
        """Polls Kaufland only when the store turned on automatic import (the job itself checks)."""
        return [PeriodicJob(name="kaufland-order-import", run=runtime.scheduled_import,
                            interval_seconds=runtime.INTERVAL_SECONDS, first_delay_seconds=120)]

    def get_navigation_items(self) -> List[Dict[str, Any]]:
        return [{"url": "/backoffice/plugins/kaufland/orders", "title": N_("Kaufland"), "icon": "ti ti-building-store",
                 "active_view": "kaufland", "permission": MANAGE_PERMISSION}]

    def get_backoffice_pages(self) -> List[Dict[str, Any]]:
        return [{"slug": "orders", "template": ADMIN_TEMPLATE, "permission": MANAGE_PERMISSION, "active_view": "kaufland"}]

    def get_extra_settings_schema(self) -> List[Dict[str, Any]]:
        return [
            {"key": CLIENT_KEY_KEY, "label": N_("Kaufland client key"), "type": "text", "default": "",
             "description": N_("Client key of your Kaufland Seller API access (Seller Portal > Settings > API). Stored encrypted.")},
            {"key": SECRET_KEY_KEY, "label": N_("Kaufland secret key"), "type": "text", "default": "",
             "description": N_("Secret key of the same API access. It signs every request. Stored encrypted.")},
            {"key": STOREFRONT_KEY, "label": N_("Kaufland storefront"), "type": "text", "default": "de",
             "description": N_("Country marketplace orders are imported from: de, sk, cz, pl, fr or it. Orders must be in the store currency.")},
            {"key": AUTO_IMPORT_KEY, "label": N_("Import orders automatically"), "type": "boolean", "default": False,
             "description": N_("Poll Kaufland every 15 minutes in the background. Off: staff import from the Kaufland page.")},
            {"key": DEFAULT_CARRIER_KEY, "label": N_("Default carrier code"), "type": "text", "default": "",
             "description": N_("Optional. Carrier code (e.g. DHL, DPD, GLS) used to confirm a shipment when the order's carrier is unknown.")},
        ]
