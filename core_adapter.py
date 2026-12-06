"""The only module of the plugin that touches ZenShop internals (unit of work, settings, plugin manager, order import port)."""

from typing import Any, Dict, Optional

from app.core.collaborators import external_order_importer_for, get_plugin_manager
from app.core.uow import SqlAlchemyUnitOfWork
from app.plugins.kaufland.config import KauflandConfig

PLUGIN_ID = "kaufland"


def unit_of_work() -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork()


def plugin_enabled(session: Any) -> bool:
    return get_plugin_manager().is_enabled(PLUGIN_ID, session=session)


def config_of(session: Any) -> KauflandConfig:
    from app.repositories.settings import SettingsRepository
    store = SettingsRepository(session).get_settings(1)
    return KauflandConfig.from_settings(getattr(store, "extra_settings", None) or {})


def order_import_port(session: Any) -> Any:
    return external_order_importer_for(session)


def tracking_lookup(session: Any):
    """Carrier and tracking code another plugin (a carrier integration) holds for an order."""
    def lookup(order_id: int) -> Optional[Dict[str, str]]:
        return get_plugin_manager().shipment_tracking(order_id, session=session)
    return lookup
