import json
from typing import List, Optional

from sqlalchemy.orm import Session

from app.plugins.kaufland.models import KauflandOrderUnitORM, KauflandSyncStateORM


class KauflandSyncStateRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self, storefront: str) -> Optional[KauflandSyncStateORM]:
        return self.db.query(KauflandSyncStateORM).filter(KauflandSyncStateORM.storefront == storefront).first()

    def get_or_create(self, storefront: str) -> KauflandSyncStateORM:
        state = self.get(storefront)
        if state is None:
            state = KauflandSyncStateORM(
                storefront=storefront, last_imported=0, last_duplicates=0, last_skipped=0, last_failed=0,
            )
            self.db.add(state)
        return state

    def unmatched(self, state: KauflandSyncStateORM) -> List[str]:
        try:
            found = json.loads(state.last_unmatched_skus or "[]")
        except ValueError:
            return []
        return [str(s) for s in found] if isinstance(found, list) else []

    def commit(self) -> None:
        self.db.commit()


class KauflandOrderUnitRepository:
    def __init__(self, db: Session):
        self.db = db

    def for_order(self, order_id: int) -> List[KauflandOrderUnitORM]:
        return self.db.query(KauflandOrderUnitORM).filter(KauflandOrderUnitORM.order_id == order_id).order_by(KauflandOrderUnitORM.id).all()

    def remember(self, order_id: int, unit_ids: List[str]) -> None:
        known = {u.unit_id for u in self.for_order(order_id)}
        for unit_id in unit_ids:
            if unit_id not in known:
                self.db.add(KauflandOrderUnitORM(order_id=order_id, unit_id=unit_id))

    def commit(self) -> None:
        self.db.commit()
