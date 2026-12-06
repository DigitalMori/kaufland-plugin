"""Import of Kaufland orders through the core's marketplace port (SRP: orchestration only, every collaborator injected)."""

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, List, Optional, Protocol

from app.core.exceptions import BusinessRuleViolationError, DomainValidationError
from app.plugins.kaufland.client import KauflandAPIError
from app.plugins.kaufland.mapper import MappedOrder, group_orders, map_order

logger = logging.getLogger(__name__)

INITIAL_LOOKBACK = timedelta(days=14)
OVERLAP = timedelta(minutes=15)  # the cursor trails the run start: late-created orders are still seen, duplicates are harmless


class OrderImportPort(Protocol):
    def import_order(self, external: Any) -> Any: ...


class UnitStore(Protocol):
    def remember(self, order_id: int, unit_ids: List[str]) -> None: ...
    def commit(self) -> None: ...


@dataclass
class ImportSummary:
    imported: int = 0
    duplicates: int = 0
    skipped: int = 0
    failed: int = 0
    unmatched_skus: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    fetch_error: Optional[str] = None


def _parse(value: Optional[str]) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(timezone.utc).replace(tzinfo=None) if moment.tzinfo else moment


class KauflandImporter:
    def __init__(
        self,
        fetch_units: Callable[[Optional[datetime]], Iterable[Any]],
        orders: OrderImportPort,
        units: UnitStore,
        clock: Callable[[], datetime],
    ):
        self._fetch, self._orders, self._units, self._clock = fetch_units, orders, units, clock

    def run(self, cursor: Optional[str]) -> "tuple[ImportSummary, str]":
        """Import what Kaufland has since ``cursor``; returns the summary and the cursor to store (never moves past a failure)."""
        started = self._clock()
        since = _parse(cursor) or (started - INITIAL_LOOKBACK)
        summary = ImportSummary()
        earliest_failure: Optional[datetime] = None
        try:
            groups = group_orders(self._fetch(since))
        except KauflandAPIError as exc:
            summary.fetch_error = str(exc)
            return summary, cursor or since.isoformat()
        for reference, units in groups:
            mapped = map_order(reference, units)
            if mapped.order is None:
                summary.skipped += 1
                continue
            if not self._import_one(mapped, summary):
                created = _parse(mapped.created)
                if created is not None and (earliest_failure is None or created < earliest_failure):
                    earliest_failure = created
        summary.unmatched_skus = sorted(set(summary.unmatched_skus))
        next_cursor = started - OVERLAP
        if earliest_failure is not None:
            next_cursor = min(next_cursor, earliest_failure - timedelta(seconds=1))
        return summary, next_cursor.isoformat()

    def _import_one(self, mapped: MappedOrder, summary: ImportSummary) -> bool:
        from app.services.marketplace.models import UnmatchedSkuError
        try:
            result = self._orders.import_order(mapped.order)
        except UnmatchedSkuError as exc:
            summary.failed += 1
            summary.unmatched_skus.extend(exc.skus)
            summary.errors.append(f"{mapped.reference}: unknown SKU {', '.join(exc.skus)}")
            return False
        except (DomainValidationError, BusinessRuleViolationError) as exc:
            summary.failed += 1
            summary.errors.append(f"{mapped.reference}: {str(exc)[:200]}")
            return False
        except Exception:
            logger.exception("Kaufland order %s could not be imported", mapped.reference)
            summary.failed += 1
            summary.errors.append(f"{mapped.reference}: unexpected error")
            return False
        if result.duplicate:
            summary.duplicates += 1
        else:
            summary.imported += 1
        order_id = getattr(result.order, "id", None)
        if order_id is not None and mapped.unit_ids:
            self._units.remember(order_id, list(mapped.unit_ids))
            self._units.commit()
        return True


def store_summary(state: Any, summary: ImportSummary, cursor: str, now: datetime) -> None:
    """Write the outcome of a run on the state row (the caller commits)."""
    state.cursor = cursor
    state.last_run_at = now
    state.last_imported, state.last_duplicates = summary.imported, summary.duplicates
    state.last_skipped, state.last_failed = summary.skipped, summary.failed
    state.last_unmatched_skus = json.dumps(summary.unmatched_skus[:100])
    state.last_error = (summary.fetch_error or "; ".join(summary.errors[:3]) or None)
    if state.last_error:
        state.last_error = state.last_error[:300]
