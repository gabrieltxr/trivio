"""Metabuscador aéreo: vendedores do voo (parser, ordenação, serviço, endpoint e rota /go)."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.main import app
from app.collectors.air.ignav import (
    IgnavRequestError,
    SellerOffer,
    normalize_seller_url,
    parse_booking_links,
    seller_sort_key,
)
from app.collectors.base import CollectorParsingError
from app.config import settings
from app.database import Base, SessionLocal
from app.models import OutboundClick, ProviderQuery, SellerLink
from app.services.air_quotes import (
    SELLER_LINK_TTL_SECONDS,
    AirProviderUnavailableError,
    AirQuoteService,
    SellersResult,
    pick_booking_url,
)
from app.services.outbound import resolve_and_record_click

FIXTURE = Path(__file__).parent / "fixtures" / "ignav_booking_links_documented.json"
REAL_FIXTURE = Path(__file__).parent / "fixtures" / "ignav_booking_links_cgh_sdu.json"
OBSERVED = "2026-11-07T12:00:00Z"


@pytest.fixture
def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


# ==============================================================================
# 1. Parser
# ==============================================================================

def test_parser_keeps_valid_sellers_and_normalizes_fields(payload):
    offers = parse_booking_links(payload, OBSERVED)
    names = [(o.seller_name, o.fare_name) for o in offers]

    # Descartados: preço zero vira "sem preço" (não some), javascript:, URL vazia e duplicata.
    assert len(offers) == 6
    assert ("Script", None) not in names and ("Sem URL", None) not in names
    assert names.count(("Agência Alfa", None)) == 1

    azul = next(o for o in offers if o.fare_name == "Azul")
    assert azul.seller_type == "airline"
    assert azul.url == "https://voeazul.example/booking/AD6050"     # esquema acrescentado
    assert azul.price == 612.9 and azul.currency == "BRL" and azul.price_status == "verified"
    assert azul.observed_at == OBSERVED

    alfa = next(o for o in offers if o.seller_name == "Agência Alfa")
    assert alfa.seller_type == "agency" and alfa.provider_type == "third_party"

    zero = next(o for o in offers if o.seller_name == "Agência Zero")
    assert zero.price is None and zero.price_status is None and zero.currency is None


def test_parses_real_response():
    """Captura real (03/12/2026): só a companhia, sem `specificity` nem `fare_name`, mesmo com
    allow_third_party; a URL é a da busca de parceiros da Gol com o voo e o preço preenchidos."""
    real = json.loads(REAL_FIXTURE.read_text(encoding="utf-8"))
    [gol] = parse_booking_links(real, OBSERVED)
    assert (gol.seller_name, gol.seller_type, gol.provider_type) == ("Gol", "airline", "airline")
    assert (gol.price, gol.currency, gol.price_status) == (978.0, "BRL", "verified")
    assert gol.specificity is None and gol.fare_name is None
    assert gol.url.startswith("https://b2c.voegol.com.br/compra/busca-parceiros?")
    assert "vooSelecionado1=G31020" in gol.url
    assert pick_booking_url([gol]) == gol.url


def test_unknown_provider_type_is_other():
    offers = parse_booking_links({"booking_options": [{"links": [
        {"provider_name": "Metabuscador", "provider_type": "meta", "url": "https://m.example/x"},
        {"provider_name": "Sem tipo", "url": "https://s.example/x"},
    ]}]}, OBSERVED)
    assert {o.seller_type for o in offers} == {"other"}


def test_parser_rejects_payload_without_booking_options():
    with pytest.raises(CollectorParsingError):
        parse_booking_links({"itinerary": {}}, OBSERVED)


@pytest.mark.parametrize("raw, expected", [
    ("voeazul.example/b/1", "https://voeazul.example/b/1"),
    ("http://ota.example/x?y=1", "http://ota.example/x?y=1"),
    (" https://ota.example/x ", "https://ota.example/x"),
    ("javascript:alert(1)", None),
    ("data:text/html,oi", None),
    ("ftp://ota.example/x", None),
    ("//ota.example/x", None),
    ("https://localhost/x", None),
    ("https://ota.example/a b", None),
    ("", None),
    (None, None),
])
def test_normalize_seller_url(raw, expected):
    assert normalize_seller_url(raw) == expected


# ==============================================================================
# 2. Ordenação
# ==============================================================================

def test_order_verified_first_then_cheapest_then_exact_flight(payload):
    offers = parse_booking_links(payload, OBSERVED)
    order = [(o.seller_name, o.price, o.price_status, o.specificity) for o in offers]
    assert order == [
        ("Agência Alfa", 598.4, "verified", "exact_flight"),     # confirmado e mais barato; voo exato desempata
        ("Agência Gama", 598.4, "verified", "search_results"),
        ("Azul", 612.9, "verified", "exact_flight"),
        ("Agência Beta", 579.0, "unverified", "search_results"),  # mais barato, mas não confirmado
        ("Azul", None, None, "exact_flight"),                      # sem preço vai para o fim
        ("Agência Zero", None, None, "exact_flight"),
    ]


def test_sort_key_prefers_airline_on_full_tie():
    common = dict(fare_name=None, specificity="exact_flight", price=500.0, currency="BRL",
                  price_status="verified", url="https://x.example", observed_at=OBSERVED)
    agency = SellerOffer(seller_name="A", seller_type="agency", **common)
    airline = SellerOffer(seller_name="Z", seller_type="airline", **common)
    assert sorted([agency, airline], key=seller_sort_key)[0] is airline


def test_pick_booking_url_keeps_airline_exact_flight_for_direct_redirect(payload):
    offers = parse_booking_links(payload, OBSERVED)
    assert pick_booking_url(offers) == "https://voeazul.example/booking/AD6050"


# ==============================================================================
# 3. Serviço: cache, saldo, coalescência e registro dos links
# ==============================================================================

class FakeClient:
    provider_name = "ignav"
    modal = "AIR"

    def __init__(self, response=None, error=None, delay=0.0, configured=True):
        self.response = response
        self.error = error
        self.delay = delay
        self.configured = configured
        self.calls = 0
        self.client = self

    @property
    def is_configured(self):
        return self.configured

    async def booking_links(self, *args, **kwargs):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.response


class Clock:
    def __init__(self, start=datetime(2026, 11, 7, 12, 0)):
        self.now = start

    def __call__(self):
        return self.now


@pytest.fixture
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'sellers.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def _service(session_factory, collector, clock=None, budget=10, margin=0):
    return AirQuoteService(collector=collector, session_factory=session_factory, requests_remaining=budget,
                           remaining_as_of=datetime(2026, 11, 1), safety_margin=margin,
                           cache_max_seconds=7200, now=clock or Clock())


ARGS = ("id12345678", "cgh", "sdu", "2026-12-01", "AD", "6050")


@pytest.mark.asyncio
async def test_sellers_are_registered_billed_once_and_cached(session_factory, payload):
    collector = FakeClient(payload)
    clock = Clock()
    service = _service(session_factory, collector, clock)

    first = await service.get_sellers(*ARGS)
    clock.now += timedelta(minutes=10)
    second = await service.get_sellers(*ARGS)

    assert collector.calls == 1
    assert first.tier == "live" and second.tier == "cache" and second.cache_age_seconds == 600
    assert first.observed_at == second.observed_at == OBSERVED
    assert [o.go_id for o in first.offers] == [o.go_id for o in second.offers]
    assert all(o.go_id for o in first.offers)
    assert service.usage()["requests_used_since_snapshot"] == 1

    with session_factory() as session:
        links = {link.id: link for link in session.query(SellerLink)}
        query = session.query(ProviderQuery).one()
    assert set(links) == {o.go_id for o in first.offers}
    link = links[first.offers[0].go_id]
    assert (link.seller_name, link.origin, link.destination, link.price) == ("Agência Alfa", "CGH", "SDU", 598.4)
    assert link.url == "https://alfa.example/voos/AD6050"
    assert link.expires_at == clock.now - timedelta(minutes=10) + timedelta(seconds=SELLER_LINK_TTL_SECONDS)
    assert (query.kind, query.status, query.billed) == ("sellers", "ok", 1)


@pytest.mark.asyncio
async def test_sellers_cache_expires_after_30_minutes(session_factory, payload):
    collector = FakeClient(payload)
    clock = Clock()
    service = _service(session_factory, collector, clock)
    await service.get_sellers(*ARGS)
    clock.now += timedelta(minutes=31)
    result = await service.get_sellers(*ARGS)
    assert collector.calls == 2 and result.tier == "live"


@pytest.mark.asyncio
async def test_simultaneous_clicks_share_one_request(session_factory, payload):
    collector = FakeClient(payload, delay=0.05)
    service = _service(session_factory, collector)
    results = await asyncio.gather(*(service.get_sellers(*ARGS) for _ in range(4)))
    assert collector.calls == 1
    assert len({tuple(o.go_id for o in r.offers) for r in results}) == 1


@pytest.mark.asyncio
async def test_itinerary_not_found_is_empty_and_not_billed(session_factory):
    collector = FakeClient(error=IgnavRequestError("sem link", code="itinerary_not_found", status_code=404))
    service = _service(session_factory, collector)
    result = await service.get_sellers(*ARGS)
    again = await service.get_sellers(*ARGS)
    assert result.offers == [] and again.tier == "cache"
    assert collector.calls == 1
    assert service.usage()["requests_used_since_snapshot"] == 0


@pytest.mark.asyncio
async def test_empty_list_is_billed_and_cached(session_factory):
    collector = FakeClient({"booking_options": []})
    service = _service(session_factory, collector)
    assert (await service.get_sellers(*ARGS)).offers == []
    assert (await service.get_sellers(*ARGS)).tier == "cache"
    assert service.usage()["requests_used_since_snapshot"] == 1


@pytest.mark.asyncio
async def test_sellers_respect_budget(session_factory, payload):
    collector = FakeClient(payload)
    service = _service(session_factory, collector, budget=1, margin=1)
    with pytest.raises(AirProviderUnavailableError):
        await service.get_sellers(*ARGS)
    assert collector.calls == 0


@pytest.mark.asyncio
async def test_unparseable_response_counts_as_billed_error(session_factory):
    collector = FakeClient({"unexpected": True})
    service = _service(session_factory, collector)
    with pytest.raises(CollectorParsingError):
        await service.get_sellers(*ARGS)
    assert service.usage()["requests_used_since_snapshot"] == 1


@pytest.mark.asyncio
async def test_booking_url_shares_the_sellers_request(session_factory, payload):
    collector = FakeClient(payload)
    service = _service(session_factory, collector)
    await service.get_sellers(*ARGS)
    assert await service.get_booking_url(*ARGS) == "https://voeazul.example/booking/AD6050"
    assert collector.calls == 1


# ==============================================================================
# 4. Endpoint /api/v1/air/sellers
# ==============================================================================

SELLERS_URL = ("/api/v1/air/sellers?ignav_id=abcdefgh12&origin=CGH&destination=SDU"
               "&departure_date=2026-12-20&carrier_code=AD&flight_number=6050")


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _offer(**overrides):
    base = dict(seller_name="Azul", seller_type="airline", provider_type="airline", fare_name="Azul",
                specificity="exact_flight", price=612.9, currency="BRL", price_status="verified",
                url="https://voeazul.example/segredo", observed_at=OBSERVED, go_id="Abc_defGhijklmnop1")
    base.update(overrides)
    return SellerOffer(**base)


@patch("app.services.air_quotes.AirQuoteService.get_sellers")
def test_sellers_endpoint_returns_go_urls_without_raw_url(mock_sellers, client, monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_API_BASE_URL", "https://api.trivio.test/")
    mock_sellers.return_value = SellersResult(offers=[_offer()], observed_at=OBSERVED, tier="cache",
                                              cache_age_seconds=120)
    response = client.get(SELLERS_URL)

    assert response.status_code == 200
    body = response.json()
    assert body["from_cache"] is True and body["cache_age_seconds"] == 120
    assert body["observed_at"] == OBSERVED and "mudar" in body["notice"]
    seller = body["sellers"][0]
    assert seller["go_url"] == "https://api.trivio.test/go/Abc_defGhijklmnop1"
    assert seller["seller_type"] == "airline" and seller["price"] == 612.9
    assert "segredo" not in response.text      # a URL do vendedor não sai da API
    assert mock_sellers.call_args.args == ("abcdefgh12", "CGH", "SDU", "2026-12-20", "AD", "6050")


@patch("app.services.air_quotes.AirQuoteService.get_sellers")
def test_sellers_endpoint_shares_booking_link_rate_limit(mock_sellers, client, monkeypatch):
    mock_sellers.return_value = SellersResult(offers=[], observed_at=OBSERVED, tier="live")
    monkeypatch.setattr(settings, "BOOKING_LINK_RATE_LIMIT_PER_HOUR", 1)
    assert client.get(SELLERS_URL).status_code == 200
    assert client.get(SELLERS_URL).status_code == 429
    link = "/api/v1/air/booking-link?ignav_id=abcdefgh12&origin=CGH&destination=SDU&departure_date=2026-12-20"
    assert client.get(link, follow_redirects=False).status_code == 429
    assert mock_sellers.call_count == 1


@patch("app.services.air_quotes.AirQuoteService.get_sellers")
def test_sellers_endpoint_maps_errors(mock_sellers, client):
    mock_sellers.side_effect = AirProviderUnavailableError("budget_exhausted", "sem saldo")
    assert client.get(SELLERS_URL).status_code == 503
    mock_sellers.side_effect = IgnavRequestError("falhou", code="unable_to_complete_request", status_code=424)
    assert client.get(SELLERS_URL).status_code == 502


def test_sellers_endpoint_validates_parameters(client):
    assert client.get("/api/v1/air/sellers?ignav_id=x&origin=CGH&destination=SDU&departure_date=2026-12-20").status_code == 422


def test_search_never_calls_booking_links():
    """A lista de vendedores sai só no clique: a busca não consulta booking links."""
    source = (Path(__file__).parent.parent / "app" / "api" / "websocket.py").read_text(encoding="utf-8")
    assert "booking_links" not in source and "get_sellers" not in source


# ==============================================================================
# 5. Rota de saída /go/{id}
# ==============================================================================

def _register_link(go_id, url="https://alfa.example/voos/AD6050", expires_in=timedelta(hours=1)):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with SessionLocal() as db:
        db.add(SellerLink(id=go_id, provider="ignav", seller_name="Agência Alfa", seller_type="agency",
                          origin="CGH", destination="SDU", travel_date="2026-12-01", price=598.4, currency="BRL",
                          price_status="verified", url=url, created_at=now, expires_at=now + expires_in))
        db.commit()


def _clicks(go_id):
    with SessionLocal() as db:
        return db.query(OutboundClick).filter(OutboundClick.link_id == go_id).all()


def test_go_redirects_to_registered_url_and_records_click_without_personal_data(client):
    _register_link("GoTest_ok_000000001")
    response = client.get("/go/GoTest_ok_000000001", follow_redirects=False,
                          headers={"User-Agent": "Navegador/1.0", "Cookie": "sessao=abc"})

    assert response.status_code == 302
    assert response.headers["location"] == "https://alfa.example/voos/AD6050"
    assert response.headers["cache-control"] == "no-store"
    [click] = _clicks("GoTest_ok_000000001")
    assert (click.seller_name, click.seller_type, click.origin, click.destination) == ("Agência Alfa", "agency", "CGH", "SDU")
    assert click.displayed_price == 598.4 and click.currency == "BRL" and click.clicked_at is not None
    columns = {c.name for c in OutboundClick.__table__.columns}
    assert not columns & {"ip", "ip_address", "user_agent", "cookie", "user_id", "session_id"}


def test_go_refuses_unregistered_ids_and_urls(client):
    assert client.get("/go/NaoExiste_000000000", follow_redirects=False).status_code == 404
    # Tentativas de open redirect: nada de URL no caminho ou na query.
    assert client.get("/go/https%3A%2F%2Fevil.example", follow_redirects=False).status_code in (404, 422)
    assert client.get("/go/GoTest_ok_000000001?url=https://evil.example", follow_redirects=False) \
        .headers.get("location") != "https://evil.example"
    assert client.get("/go/curto", follow_redirects=False).status_code in (404, 422)


def test_go_expired_link_is_gone_and_not_counted(client):
    _register_link("GoTest_expired_00001", expires_in=timedelta(seconds=-1))
    assert client.get("/go/GoTest_expired_00001", follow_redirects=False).status_code == 410
    assert _clicks("GoTest_expired_00001") == []


def test_resolve_rejects_malformed_id_before_db():
    class NoDb:
        def get(self, *a):
            raise AssertionError("não devia consultar o banco")
    assert resolve_and_record_click(NoDb(), "../../etc").status == "not_found"
