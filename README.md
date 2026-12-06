# Kaufland

Import orders from the Kaufland Global Marketplace (Marketplace Seller API v2, `sellerapi.kaufland.com/v2`) into ZenShop and confirm their shipment with the tracking number. The core is untouched.

## Setup
1. In the Kaufland Seller Portal create API access; paste the client key and secret key in the plugin settings (stored encrypted).
2. Choose the storefront (`de`, `sk`, `cz`, `pl`, `fr`, `it`). Kaufland has no sandbox, so there is no sandbox toggle.
3. Make sure every Kaufland offer SKU (`id_offer`) is the SKU of a product or variant in the catalog.
4. Open the **Kaufland** page of the back office and press *Import orders now*, or turn on *Import orders automatically* (background job every 15 minutes, run by the core scheduler on one worker at a time).

Requests are signed with HMAC-SHA256 (`Shop-Client-Key`, `Shop-Timestamp`, `Shop-Signature` over `METHOD\nURL\nBODY\nTIMESTAMP`); the timestamp is renewed on every attempt. There is no token to refresh. `429` and `5xx` answers are retried with backoff (honouring `Retry-After`).

## How the import works
- `GET /order-units` (paged, 100 per page) since the stored cursor; units are grouped by Kaufland order id and handed to the core marketplace port (`external_order_importer_for`), source `kaufland`, reference = Kaufland order id. `(source, reference)` makes it idempotent: an order is never imported twice.
- Units in status `need_to_be_sent`, `sent`, `received` are imported. An order with an `open` (unpaid), `cancelled` or `returned` unit is skipped. An already imported order is not cancelled automatically when Kaufland cancels it later.
- Unknown SKUs, a currency different from the store currency, or no stock make that order *failed* (reported, retried at the next run); the rest of the batch continues. The cursor never moves past a failed order.
- `kaufland_sync_state` keeps the cursor and the last result (imported, duplicates, skipped, failed, unknown SKUs, error); `kaufland_order_units` keeps Kaufland's unit ids of imported orders.

## API (permission `orders:manage`, under `/api/v1/plugins/kaufland`)
- `GET /status` last sync state. `POST /import` runs an import now.
- `POST /orders/{order_id}/shipment` (optional body `{"carrier", "tracking_number"}`) calls `PATCH /order-units/{id}/send` for every unit of the order. Without a body the carrier and tracking code come from the carrier plugin that shipped the order (the core's shipment tracking hook), then from the *Default carrier code* setting. Idempotent per unit.

## Limits and gaps
- **Automatic shipment confirmation:** the plugin subscribes to the core's `order.status_changed` event; when a Kaufland order becomes *shipped* it confirms carrier and tracking to Kaufland (idempotent per unit). Failures are only logged, never raised into the order flow, and the call runs inside the status-change request. Without a tracking code nothing is sent: staff can retry with the shipment endpoint.
- **Stock sync is not implemented**: the core exposes no stock-reading port to plugins, and Kaufland's `PATCH /units/{id}` needs Kaufland's own unit id per offer. `KauflandClient.set_unit_stock` exists but nothing calls it.
- Polling is the only way to receive orders (no webhooks). Orders are imported in the store currency only (PLN/CZK storefronts need a store in that currency).
- Cancellations and returns on Kaufland are not mirrored.

## Unverified against live API
Written from the public API documentation and tested **only with mocked HTTP transports**, never against Kaufland. Assumptions to check on a real account: the string that is signed (method, full URL with query, body, timestamp), the field names of an order unit (`id_order_unit`, `id_order`, `status`, `id_offer`, `price`, `shipping_rate` in cents, `quantity`, `currency`, `ts_created_iso`, the `order.shipping_address` / `order.buyer` layout), the status names, that `shipping_rate` is per unit and summed per order, the `ts_created_from_iso` and `sort` query parameters, and the body of `/send` (`carrier_code`, `tracking_numbers`). Adjust `mapper.py` / `client.py` if the live shape differs.

## Tests
`rsync` the plugin into `app/plugins/kaufland` of the core, then in the core: `python -m pytest -q -p tests.conftest ../zenshop-plugins/kaufland/tests`
