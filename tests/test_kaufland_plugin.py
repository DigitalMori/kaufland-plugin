import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.collaborators import external_order_importer_for
from app.db.models import Base, OrderORM, ProductORM, ProductVariantORM
from app.plugins.kaufland import runtime
from app.plugins.kaufland.client import KauflandAPIError, KauflandClient, signature
from app.plugins.kaufland.config import KauflandConfig
from app.plugins.kaufland.errors import KauflandNotConfiguredError, KauflandShipmentError
from app.plugins.kaufland.mapper import group_orders, map_order
from app.plugins.kaufland.models import KauflandOrderUnitORM, KauflandSyncStateORM
from app.plugins.kaufland.repository import KauflandOrderUnitRepository
from app.plugins.kaufland.shipping import ShipmentConfirmer

CONFIG = KauflandConfig(client_key="ck", secret_key="sk")
NOW = datetime(2026, 12, 6, 12, 0, 0)


def _unit(unit_id="u1", order="O1", status="need_to_be_sent", sku="MUG-1", price=1250, shipping=300, **extra):
    unit = {"id_order_unit": unit_id, "id_order": order, "status": status, "id_offer": sku, "price": price, "shipping_rate": shipping,
            "currency": "EUR", "ts_created_iso": "2026-12-06T10:00:00Z",
            "order": {"buyer": {"email": "k@example.de"},
                      "shipping_address": {"first_name": "Anna", "last_name": "Schmidt", "street": "Hauptstr.", "house_number": "5",
                                           "postcode": "10115", "city": "Berlin", "country": "de", "phone": "+49 30 1"}}}
    unit.update(extra)
    return unit


# ---- config ----------------------------------------------------------------------
def test_config_parsing_and_defaults():
    assert not KauflandConfig.from_settings({}).configured
    cfg = KauflandConfig.from_settings({"kaufland_api_key": "a", "kaufland_api_secret": "b", "kaufland_storefront": " PL ",
                                        "kaufland_auto_import": "true", "kaufland_default_carrier": "dhl"})
    assert cfg.configured and cfg.storefront == "pl" and cfg.auto_import and cfg.default_carrier == "DHL"
    assert KauflandConfig.from_settings({"kaufland_storefront": "xx"}).storefront == "de"


# ---- client ----------------------------------------------------------------------
def test_requests_are_signed_with_a_fresh_timestamp():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"data": [], "pagination": {"total": 0}})

    client = KauflandClient(CONFIG, transport=httpx.MockTransport(handler), clock=lambda: 1_700_000_000)
    assert list(client.order_units("de")) == []
    req = seen[0]
    assert req.headers["Shop-Client-Key"] == "ck" and req.headers["Shop-Timestamp"] == "1700000000"
    assert req.headers["Shop-Signature"] == signature("GET", str(req.url), "", 1_700_000_000, "sk")
    assert "sk" not in str(req.url)


def test_timestamp_is_refreshed_on_every_retry():
    ticks = iter([100, 200, 300])
    stamps, sleeps = [], []
    answers = iter([httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(200, json={"data": []})])

    def handler(request):
        stamps.append(request.headers["Shop-Timestamp"])
        return next(answers)

    client = KauflandClient(CONFIG, transport=httpx.MockTransport(handler), clock=lambda: next(ticks), sleep=sleeps.append)
    list(client.order_units("de"))
    assert stamps == ["100", "200"] and sleeps == [2.0]


def test_pagination_follows_offsets_until_total():
    offsets = []

    def handler(request):
        offset = int(request.url.params["offset"])
        offsets.append(offset)
        count = 100 if offset == 0 else 3
        return httpx.Response(200, json={"data": [{"id_order_unit": str(offset + i)} for i in range(count)], "pagination": {"total": 103}})

    client = KauflandClient(CONFIG, transport=httpx.MockTransport(handler))
    assert len(list(client.order_units("de", NOW))) == 103
    assert offsets == [0, 100]


def test_error_mapping_and_retry_exhaustion():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(401, json={"errors": [{"message": "bad signature"}]}) if request.url.path.endswith("send") else httpx.Response(503)

    client = KauflandClient(CONFIG, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    with pytest.raises(KauflandAPIError) as err:
        client.send_order_unit("u1", "DHL", "T1")
    assert err.value.status_code == 401 and "bad signature" in str(err.value) and len(calls) == 1
    calls.clear()
    with pytest.raises(KauflandAPIError) as err:
        list(client.order_units("de"))
    assert err.value.status_code == 503 and len(calls) == 4


def test_network_failure_and_unconfigured_and_bad_ids():
    def boom(request):
        raise httpx.ConnectError("secret-host")

    client = KauflandClient(CONFIG, transport=httpx.MockTransport(boom), sleep=lambda s: None)
    with pytest.raises(KauflandAPIError, match="Could not reach"):
        list(client.order_units("de"))
    with pytest.raises(KauflandAPIError, match="not configured"):
        list(KauflandClient(KauflandConfig()).order_units("de"))
    with pytest.raises(KauflandAPIError, match="Invalid"):
        client.send_order_unit("../x", "DHL", "T")


def test_send_body_and_stock_call():
    seen = []
    client = KauflandClient(CONFIG, transport=httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200, json={})))
    client.send_order_unit("u9", "DHL", "T1")
    assert seen[0].method == "PATCH" and seen[0].url.path == "/v2/order-units/u9/send"
    assert json.loads(seen[0].content) == {"carrier_code": "DHL", "tracking_numbers": "T1"}


# ---- mapper ----------------------------------------------------------------------
def test_mapper_builds_the_external_order():
    mapped = map_order("O1", [_unit("u1"), _unit("u2"), _unit("u3", sku="CUP", price=500)])
    order = mapped.order
    assert (order.source, order.reference, order.currency) == ("kaufland", "O1", "EUR")
    assert [(l.sku, l.quantity, l.unit_price) for l in order.lines] == [("MUG-1", 2, 12.5), ("CUP", 1, 5.0)]
    assert order.shipping_cost == 9.0 and mapped.unit_ids == ("u1", "u2", "u3")
    assert order.buyer.name == "Anna Schmidt" and order.buyer.address == "Hauptstr. 5" and order.buyer.country == "DE"


def test_mapper_missing_phone_and_email():
    unit = _unit()
    unit["order"]["shipping_address"].pop("phone")
    unit["order"].pop("buyer")
    buyer = map_order("O1", [unit]).order.buyer
    assert buyer.phone is None and buyer.email is None


@pytest.mark.parametrize("status", ["cancelled", "open", "returned"])
def test_mapper_skips_unpaid_cancelled_and_returned(status):
    mapped = map_order("O1", [_unit(), _unit("u2", status=status)])
    assert mapped.order is None and status in mapped.skipped


def test_mapper_unknown_status_is_skipped_and_currency_kept():
    assert map_order("O1", [_unit(status="weird")]).order is None
    assert map_order("O1", [_unit(currency="PLN")]).order.currency == "PLN"


def test_group_orders_drops_units_without_order_id():
    assert [r for r, _ in group_orders([_unit(), _unit("u2", order="O2"), {"id_order_unit": "x"}])] == ["O1", "O2"]


# ---- import through the real core port --------------------------------------------
@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _product(db, sku, stock=5):
    product = ProductORM(name="Mug", price=10.0, is_active=True)
    db.add(product)
    db.flush()
    variant = ProductVariantORM(product_id=product.id, name="Standard", stock=stock, sku=sku)
    db.add(variant)
    db.commit()
    return variant


def _transport(units):
    return httpx.MockTransport(lambda r: httpx.Response(200, json={"data": units, "pagination": {"total": len(units)}}))


def _run(db, units):
    return runtime.import_now(db, CONFIG, transport=_transport(units), clock=lambda: NOW)


def test_import_is_idempotent_and_stores_state_and_units(db):
    variant = _product(db, "MUG-1")
    first = _run(db, [_unit("u1"), _unit("u2")])
    assert (first.imported, first.duplicates, first.failed) == (1, 0, 0)
    second = _run(db, [_unit("u1"), _unit("u2")])
    assert (second.imported, second.duplicates) == (0, 1)
    db.expire_all()
    assert db.get(ProductVariantORM, variant.id).stock == 3
    order = db.query(OrderORM).one()
    assert order.external_source == "kaufland" and order.external_reference == "O1" and order.total_amount == 31.0
    assert [u.unit_id for u in db.query(KauflandOrderUnitORM).order_by(KauflandOrderUnitORM.id)] == ["u1", "u2"]
    state = db.query(KauflandSyncStateORM).one()
    assert state.storefront == "de" and state.last_duplicates == 1 and state.cursor == (NOW - timedelta(minutes=15)).isoformat()


def test_unmatched_sku_is_reported_without_crashing_the_batch_and_holds_the_cursor(db):
    _product(db, "MUG-1")
    summary = _run(db, [_unit("u1", order="O1", sku="NOPE"), _unit("u2", order="O2"), _unit("u3", order="O3", status="cancelled")])
    assert (summary.imported, summary.failed, summary.skipped) == (1, 1, 1)
    assert summary.unmatched_skus == ["NOPE"]
    state = db.query(KauflandSyncStateORM).one()
    assert json.loads(state.last_unmatched_skus) == ["NOPE"] and "NOPE" in state.last_error
    assert state.cursor < (NOW - timedelta(minutes=15)).isoformat()  # stays at the failed order, so it is retried


def test_currency_mismatch_is_a_failed_order_not_a_crash(db):
    _product(db, "MUG-1")
    summary = _run(db, [_unit("u1", currency="PLN")])
    assert summary.failed == 1 and summary.imported == 0


def test_api_failure_is_reported_and_cursor_kept(db):
    transport = httpx.MockTransport(lambda r: httpx.Response(403))
    summary = runtime.import_now(db, CONFIG, transport=transport, clock=lambda: NOW)
    assert summary.fetch_error and db.query(KauflandSyncStateORM).one().last_error


def test_import_requires_configuration(db):
    with pytest.raises(KauflandNotConfiguredError):
        runtime.import_now(db, KauflandConfig())


# ---- shipment confirmation -------------------------------------------------------
def _confirmer(db, sent, tracking=None, carrier=""):
    return ShipmentConfirmer(lambda *a: sent.append(a), KauflandOrderUnitRepository(db), lambda oid: tracking, carrier, lambda: NOW)


def test_shipment_uses_tracking_from_other_plugins_and_is_idempotent(db):
    _product(db, "MUG-1")
    _run(db, [_unit("u1"), _unit("u2")])
    order_id = db.query(OrderORM).one().id
    sent = []
    confirmer = _confirmer(db, sent, {"carrier_name": "dhl", "tracking_code": "TRK1"})
    assert confirmer.confirm(order_id).confirmed == 2
    assert sent == [("u1", "DHL", "TRK1"), ("u2", "DHL", "TRK1")]
    again = confirmer.confirm(order_id)
    assert (again.confirmed, again.already_confirmed) == (0, 2) and len(sent) == 2


def test_shipment_errors(db):
    _product(db, "MUG-1")
    _run(db, [_unit("u1")])
    order_id = db.query(OrderORM).one().id
    with pytest.raises(KauflandShipmentError, match="not imported"):
        _confirmer(db, []).confirm(999)
    with pytest.raises(KauflandShipmentError, match="tracking number"):
        _confirmer(db, [], tracking=None).confirm(order_id)

    def refuse(*a):
        raise KauflandAPIError("no", 400)

    with pytest.raises(KauflandShipmentError, match="refused"):
        ShipmentConfirmer(refuse, KauflandOrderUnitRepository(db), lambda o: None, "DHL", lambda: NOW).confirm(order_id, tracking_number="T")
    assert _confirmer(db, [], carrier="gls").confirm(order_id, tracking_number="T").carrier == "GLS"


def test_plugin_listens_to_status_changes_and_stops_on_uninstall():
    class Bus:
        handlers = []

        def subscribe(self, name, handler):
            self.handlers.append((name, handler))

        def unsubscribe(self, name, handler):
            self.handlers.remove((name, handler))

    bus = Bus()
    runtime.subscribe(bus)
    assert bus.handlers == [("order.status_changed", runtime.on_status_changed)]
    runtime.unsubscribe(bus)
    assert bus.handlers == []


def _patch_core(monkeypatch, confirmed, has_units=True, error=None):
    from contextlib import contextmanager

    @contextmanager
    def uow():
        yield SimpleNamespace(session=object())

    def confirm(order_id):
        if error:
            raise error
        confirmed.append(order_id)

    monkeypatch.setattr(runtime.core, "unit_of_work", uow)
    monkeypatch.setattr(runtime.core, "plugin_enabled", lambda session: True)
    monkeypatch.setattr(runtime.core, "config_of", lambda session: SimpleNamespace(configured=True))
    monkeypatch.setattr(runtime, "KauflandOrderUnitRepository", lambda session: SimpleNamespace(for_order=lambda oid: [1] if has_units else []))
    monkeypatch.setattr(runtime, "confirmer_for", lambda session, config: SimpleNamespace(confirm=confirm))


def test_a_shipped_kaufland_order_is_confirmed_automatically(monkeypatch):
    confirmed = []
    _patch_core(monkeypatch, confirmed)
    runtime.on_status_changed(order_id=7, new_status="processing")
    assert confirmed == []
    runtime.on_status_changed(order_id=7, new_status="shipped")
    assert confirmed == [7]


def test_orders_not_from_kaufland_are_ignored_and_failures_never_raise(monkeypatch, caplog):
    confirmed = []
    _patch_core(monkeypatch, confirmed, has_units=False)
    runtime.on_status_changed(order_id=7, new_status="shipped")
    assert confirmed == [] and not caplog.records
    _patch_core(monkeypatch, confirmed, error=KauflandShipmentError("no tracking"))
    runtime.on_status_changed(order_id=7, new_status="shipped")  # logged, not raised
    _patch_core(monkeypatch, confirmed, error=RuntimeError("boom"))
    runtime.on_status_changed(order_id=7, new_status="shipped")
    assert confirmed == []
