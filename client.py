"""Minimal Kaufland Marketplace Seller API v2 client (HMAC-SHA256 signed requests, no token to refresh)."""

import hashlib
import hmac
import logging
import time
from datetime import datetime
from typing import Any, Callable, Dict, Iterator, Optional

import httpx

from app.core.utils import utc_now
from app.plugins.kaufland.config import KauflandConfig

logger = logging.getLogger(__name__)

KAUFLAND_API_BASE = "https://sellerapi.kaufland.com/v2"
TIMEOUT_SECONDS = 20.0
PAGE_SIZE = 100
MAX_PAGES = 200
MAX_ATTEMPTS = 4
MAX_RETRY_WAIT = 30.0
USER_AGENT = "ZenShop-Kaufland-Plugin/1.0"


class KauflandAPIError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


def signature(method: str, uri: str, body: str, timestamp: int, secret: str) -> str:
    """HMAC-SHA256 hex digest of ``METHOD\\nURI\\nBODY\\nTIMESTAMP`` keyed with the secret key."""
    message = "\n".join((method.upper(), uri, body, str(timestamp)))
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def map_error(response: httpx.Response) -> KauflandAPIError:
    """Error answers carry no secrets we echo: only the API's own message, or a generic one per status."""
    message = None
    try:
        body = response.json()
        if isinstance(body, dict):
            errors = body.get("errors")
            if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                message = errors[0].get("message") or errors[0].get("detail")
            message = message or body.get("message")
    except ValueError:
        pass
    status = response.status_code
    if not message:
        message = {
            401: "Kaufland rejected the credentials.", 403: "Kaufland refused the request (check the client key permissions).",
            404: "Kaufland does not know this resource.", 429: "Kaufland rate limit reached.",
        }.get(status, f"Kaufland answered {status}.")
    return KauflandAPIError(str(message)[:300], status)


class KauflandClient:
    def __init__(
        self,
        config: KauflandConfig,
        transport: Optional[httpx.BaseTransport] = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._config = config
        self._transport = transport
        self._clock = clock
        self._sleep = sleep

    @property
    def is_configured(self) -> bool:
        return self._config.configured

    def _headers(self, method: str, url: str, body: str) -> Dict[str, str]:
        timestamp = int(self._clock())  # fresh on every attempt: the API rejects stale timestamps
        return {
            "Accept": "application/json", "Content-Type": "application/json", "User-Agent": USER_AGENT,
            "Shop-Client-Key": self._config.client_key, "Shop-Timestamp": str(timestamp),
            "Shop-Signature": signature(method, url, body, timestamp, self._config.secret_key),
        }

    @staticmethod
    def _retry_wait(response: Optional[httpx.Response], attempt: int) -> float:
        if response is not None:
            try:
                return min(max(float(response.headers.get("Retry-After", "")), 0.0), MAX_RETRY_WAIT)
            except ValueError:
                pass
        return min(2.0 ** attempt, MAX_RETRY_WAIT)

    def _request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None, json_body: Optional[Dict[str, Any]] = None) -> Any:
        if not self.is_configured:
            raise KauflandAPIError("Kaufland is not configured.")
        import json as _json
        body = _json.dumps(json_body, separators=(",", ":")) if json_body is not None else ""
        response: Optional[httpx.Response] = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            request = httpx.Request(method, f"{KAUFLAND_API_BASE}{path}", params=params)
            url = str(request.url)  # the signature covers the full URL, query string included
            try:
                with httpx.Client(timeout=TIMEOUT_SECONDS, transport=self._transport) as http:
                    response = http.request(method, url, content=body or None, headers=self._headers(method, url, body))
            except httpx.HTTPError as exc:
                logger.warning("Kaufland request failed: %s", exc.__class__.__name__)
                if attempt == MAX_ATTEMPTS:
                    raise KauflandAPIError("Could not reach Kaufland.") from exc
                self._sleep(self._retry_wait(None, attempt))
                continue
            if response.status_code in (429, 500, 502, 503, 504) and attempt < MAX_ATTEMPTS:
                self._sleep(self._retry_wait(response, attempt))
                continue
            break
        assert response is not None
        if response.status_code >= 400:
            raise map_error(response)
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise KauflandAPIError("Invalid response from Kaufland.", response.status_code) from exc

    def order_units(self, storefront: str, created_since: Optional[datetime] = None) -> Iterator[Dict[str, Any]]:
        """Every order unit of the storefront created since ``created_since`` (pages of 100, oldest first)."""
        offset = 0
        for _ in range(MAX_PAGES):
            params: Dict[str, Any] = {"storefront": storefront, "limit": PAGE_SIZE, "offset": offset, "sort": "ts_created:asc"}
            if created_since is not None:
                params["ts_created_from_iso"] = created_since.strftime("%Y-%m-%dT%H:%M:%SZ")
            answer = self._request("GET", "/order-units", params=params)
            units = answer.get("data") if isinstance(answer, dict) else None
            units = [u for u in units if isinstance(u, dict)] if isinstance(units, list) else []
            yield from units
            total = ((answer.get("pagination") or {}).get("total") if isinstance(answer, dict) else None)
            offset += PAGE_SIZE
            if len(units) < PAGE_SIZE or (isinstance(total, int) and offset >= total):
                return

    def send_order_unit(self, unit_id: str, carrier_code: str, tracking_number: str) -> None:
        """Confirm the shipment of one order unit (``PATCH /order-units/{id}/send``)."""
        body = {"carrier_code": carrier_code, "tracking_numbers": tracking_number}
        self._request("PATCH", f"/order-units/{_segment(unit_id)}/send", json_body=body)

    def set_unit_stock(self, unit_id: str, quantity: int) -> None:
        """``PATCH /units/{id}``: set the available quantity of an offer (not used by the plugin: see README)."""
        self._request("PATCH", f"/units/{_segment(unit_id)}", json_body={"amount": int(quantity)})


def _segment(value: str) -> str:
    text = str(value).strip()
    if not text or not all(c.isalnum() or c in "-_" for c in text):
        raise KauflandAPIError("Invalid Kaufland identifier.")
    return text
