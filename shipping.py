"""Shipment confirmation to Kaufland (tracking number and carrier of an imported order)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from app.plugins.kaufland.client import KauflandAPIError
from app.plugins.kaufland.errors import KauflandShipmentError


@dataclass(frozen=True)
class ShipmentResult:
    confirmed: int
    already_confirmed: int
    carrier: str
    tracking_number: str


class ShipmentConfirmer:
    def __init__(
        self,
        send: Callable[[str, str, str], None],
        units: Any,
        tracking_of: Callable[[int], Optional[Dict[str, str]]],
        default_carrier: str,
        clock: Callable[[], datetime],
    ):
        self._send, self._units, self._tracking_of = send, units, tracking_of
        self._default_carrier, self._clock = default_carrier, clock

    def confirm(self, order_id: int, carrier: str = "", tracking_number: str = "") -> ShipmentResult:
        rows: List[Any] = self._units.for_order(order_id)
        if not rows:
            raise KauflandShipmentError("This order was not imported from Kaufland.")
        carrier, tracking_number = " ".join(carrier.split()), " ".join(tracking_number.split())
        if not (carrier and tracking_number):
            known = self._tracking_of(order_id) or {}
            carrier = carrier or " ".join(str(known.get("carrier_name") or "").split())
            tracking_number = tracking_number or " ".join(str(known.get("tracking_code") or "").split())
        carrier = (carrier or self._default_carrier).upper()
        if not tracking_number or not carrier:
            raise KauflandShipmentError("A carrier and a tracking number are needed to confirm the shipment.")
        confirmed = already = 0
        for row in rows:
            if row.shipped_at is not None:
                already += 1
                continue
            try:
                self._send(row.unit_id, carrier, tracking_number)
            except KauflandAPIError as exc:
                self._units.commit()  # keep the units confirmed before the failure
                raise KauflandShipmentError(f"Kaufland refused the shipment confirmation: {exc}") from exc
            row.shipped_at = self._clock()
            confirmed += 1
        self._units.commit()
        return ShipmentResult(confirmed, already, carrier, tracking_number)
