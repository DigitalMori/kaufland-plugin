"""Kaufland order units -> core ``ExternalOrder`` (pure, no I/O).

Kaufland lists *order units* (one sold item each); the units of one order share ``id_order``. Amounts are integer
cents. Which units are importable is decided here, so a cancelled or unpaid order is never turned into stock movements.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from app.services.marketplace.models import ExternalBuyer, ExternalLine, ExternalOrder

SOURCE = "kaufland"
IMPORTABLE_STATUSES = frozenset({"need_to_be_sent", "sent", "received"})
SKIPPED_STATUSES = frozenset({"open", "cancelled", "returned", "return_requested"})  # unpaid, cancelled or given back


@dataclass(frozen=True)
class MappedOrder:
    reference: str
    order: Optional[ExternalOrder]
    unit_ids: Tuple[str, ...] = ()
    skipped: str = ""      # why nothing is imported ("" when ``order`` is set)
    created: str = ""      # newest ``ts_created_iso`` of the units, to move the sync cursor


@dataclass
class _Group:
    units: List[Mapping[str, Any]] = field(default_factory=list)


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _cents(value: Any) -> float:
    try:
        return round(max(int(round(float(value))), 0) / 100.0, 2)
    except (TypeError, ValueError):
        return 0.0


def _dict(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _sku(unit: Mapping[str, Any]) -> str:
    offer = _dict(unit.get("offer"))
    return _text(unit.get("id_offer") or unit.get("offer_id") or offer.get("id_offer") or offer.get("sku") or unit.get("sku"))


def _quantity(unit: Mapping[str, Any]) -> int:
    try:
        return max(int(unit.get("quantity") or 1), 1)
    except (TypeError, ValueError):
        return 1


def _buyer(units: List[Mapping[str, Any]]) -> ExternalBuyer:
    order = _dict(units[0].get("order")) or units[0]
    shipping = _dict(order.get("shipping_address") or units[0].get("shipping_address"))
    buyer = _dict(order.get("buyer") or units[0].get("buyer"))
    street = _text(f"{_text(shipping.get('street'))} {_text(shipping.get('house_number'))}")
    name = _text(f"{_text(shipping.get('first_name'))} {_text(shipping.get('last_name'))}") or _text(shipping.get("name"))
    return ExternalBuyer(
        name=name, address=street, city=_text(shipping.get("city")), postal_code=_text(shipping.get("postcode") or shipping.get("postal_code")),
        country=_text(shipping.get("country")).upper(),
        email=_text(buyer.get("email")) or None,
        phone=_text(shipping.get("phone") or buyer.get("phone")) or None,
    )


def map_order(reference: str, units: List[Mapping[str, Any]]) -> MappedOrder:
    """One Kaufland order (all its units). Any cancelled/unpaid/returned unit keeps the order out of the import."""
    created = max((_text(u.get("ts_created_iso")) for u in units), default="")
    statuses = {_text(u.get("status")).lower() for u in units}
    blocked = statuses & SKIPPED_STATUSES
    if blocked:
        return MappedOrder(reference, None, skipped=f"status {sorted(blocked)[0]}", created=created)
    if not statuses <= IMPORTABLE_STATUSES:
        return MappedOrder(reference, None, skipped=f"status {sorted(statuses - IMPORTABLE_STATUSES)[0] or 'unknown'}", created=created)
    lines: Dict[Tuple[str, float], int] = {}
    shipping_cents = 0
    currency = ""
    for unit in units:
        sku = _sku(unit)
        price = _cents(unit.get("price"))
        lines[(sku, price)] = lines.get((sku, price), 0) + _quantity(unit)
        shipping_cents += int(round(_cents(unit.get("shipping_rate")) * 100))
        currency = currency or _text(unit.get("currency") or _dict(unit.get("order")).get("currency")).upper()
    ids = tuple(_text(u.get("id_order_unit") or u.get("id")) for u in units if _text(u.get("id_order_unit") or u.get("id")))
    order = ExternalOrder(
        source=SOURCE, reference=reference, buyer=_buyer(units),
        lines=tuple(ExternalLine(sku, qty, price) for (sku, price), qty in lines.items()),
        shipping_cost=round(shipping_cents / 100.0, 2), currency=currency or "EUR",
    )
    return MappedOrder(reference, order, unit_ids=ids, created=created)


def group_orders(units: Iterable[Mapping[str, Any]]) -> List[Tuple[str, List[Mapping[str, Any]]]]:
    """Units grouped by Kaufland order id, in first-seen order; units without an order id are dropped."""
    groups: Dict[str, _Group] = {}
    for unit in units:
        reference = _text(unit.get("id_order") or _dict(unit.get("order")).get("id_order"))
        if reference:
            groups.setdefault(reference, _Group()).units.append(unit)
    return [(ref, group.units) for ref, group in groups.items()]
