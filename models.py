"""Tables the plugin owns."""

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text

from app.core.utils import utc_now
from app.db.base import Base


class KauflandSyncStateORM(Base):
    """Where the import stopped and how the last run went, one row per storefront."""

    __tablename__ = "kaufland_sync_state"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    storefront = Column(String(5), nullable=False, unique=True)
    cursor = Column(String(40), nullable=True)           # ISO timestamp: orders created from here on are fetched next
    last_run_at = Column(DateTime, nullable=True)
    last_imported = Column(Integer, nullable=False, default=0)
    last_duplicates = Column(Integer, nullable=False, default=0)
    last_skipped = Column(Integer, nullable=False, default=0)
    last_failed = Column(Integer, nullable=False, default=0)
    last_unmatched_skus = Column(Text, nullable=True)    # JSON list
    last_error = Column(String(300), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class KauflandOrderUnitORM(Base):
    """Kaufland's order unit ids of an imported order: needed to confirm its shipment."""

    __tablename__ = "kaufland_order_units"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    order_id = Column(Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True)
    unit_id = Column(String(60), nullable=False, unique=True)
    shipped_at = Column(DateTime, nullable=True)
