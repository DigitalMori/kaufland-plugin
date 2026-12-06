"""The plugin through the real application: routes exist and are staff-only."""

from tests.conftest import client, customer_headers, db_session, registered_customer, setup_test_db  # noqa: F401

BASE = "/api/v1/plugins/kaufland"


def test_routes_require_staff(client, customer_headers):
    assert client.get(f"{BASE}/status").status_code in (401, 403)
    assert client.get(f"{BASE}/status", headers=customer_headers).status_code == 403
    assert client.post(f"{BASE}/import", headers=customer_headers).status_code == 403
    assert client.post(f"{BASE}/orders/1/shipment", headers=customer_headers).status_code == 403


def test_plugin_declares_job_page_and_settings():
    from app.plugins.kaufland.plugin import KauflandPlugin
    plugin = KauflandPlugin()
    assert plugin.id == "kaufland" and plugin.version == "1.0.0"
    assert plugin.get_background_jobs()[0].name == "kaufland-order-import"
    keys = {f["key"] for f in plugin.get_extra_settings_schema()}
    assert {"kaufland_api_key", "kaufland_api_secret"} <= keys and all(k.startswith("kaufland_") for k in keys)
    assert plugin.get_backoffice_pages()[0]["permission"] == "orders:manage"
