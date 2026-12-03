"""Links de afiliado na saída para o vendedor (Awin e Travelpayouts)."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.main import app
from app.collectors.air.ignav import SellerOffer
from app.database import Base, SessionLocal
from app.models import OutboundClick, SellerLink
from app.services.affiliates import (
    TRAVELPAYOUTS_LINKS_URL,
    AffiliateLink,
    AffiliateLinker,
    awin_url,
    domain_match,
    strip_tracking,
)
from app.services.air_quotes import AirQuoteService, SellersResult, pick_booking_url

REAL_FIXTURE = Path(__file__).parent / "fixtures" / "ignav_booking_links_cgh_sdu.json"
GOL_URL = ("https://b2c.voegol.com.br/compra/busca-parceiros?pv=br&tipo=DF&de=CGH&para=SDU"
           "&ida=17-12-2026&ADT=1&vooSelecionado1=G31020|97800BRL"
           "&utm_source=gfs&utm_medium=google-flightsearch&gclid=REDACTED")


def _config(**overrides):
    base = dict(
        AWIN_PUBLISHER_ID=None, AWIN_ADVERTISERS={},
        TRAVELPAYOUTS_TOKEN=None, TRAVELPAYOUTS_MARKER=None, TRAVELPAYOUTS_TRS=None,
        TRAVELPAYOUTS_BRAND_DOMAINS=[], TRAVELPAYOUTS_LINK_DOMAINS=["tp.st", "tp.media"],
        TRAVELPAYOUTS_TIMEOUT_SECONDS=5.0,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


AWIN = dict(AWIN_PUBLISHER_ID="111222", AWIN_ADVERTISERS={"voegol.com.br": 32843})
TP = dict(TRAVELPAYOUTS_TOKEN="token-de-teste", TRAVELPAYOUTS_MARKER=339296, TRAVELPAYOUTS_TRS=197987,
          TRAVELPAYOUTS_BRAND_DOMAINS=["latamairlines.com"])


# ==============================================================================
# 1. Peças puras
# ==============================================================================

def test_strip_tracking_removes_ad_params_and_keeps_the_rest_byte_for_byte():
    clean = strip_tracking(GOL_URL)
    assert "utm_" not in clean and "gclid" not in clean
    assert "vooSelecionado1=G31020|97800BRL" in clean       # sem recodificar o '|'
    assert clean.startswith("https://b2c.voegol.com.br/compra/busca-parceiros?pv=br&tipo=DF")
    assert strip_tracking("https://x.example/a") == "https://x.example/a"


def test_domain_match_covers_subdomains_only():
    assert domain_match("b2c.voegol.com.br", ["voegol.com.br"]) == "voegol.com.br"
    assert domain_match("voegol.com.br", ["voegol.com.br"]) == "voegol.com.br"
    assert domain_match("voegol.com.br.evil.example", ["voegol.com.br"]) is None
    assert domain_match("naovoegol.com.br", ["voegol.com.br"]) is None


def test_awin_url_follows_documented_format_with_single_encoding():
    dest = strip_tracking(GOL_URL)
    url = awin_url(dest, 32843, "111222", "Abc_defGhijklmnop1")
    parts = urlsplit(url)
    assert (parts.scheme, parts.hostname, parts.path) == ("https", "www.awin1.com", "/cread.php")
    query = parse_qs(parts.query)
    assert query["awinmid"] == ["32843"] and query["awinaffid"] == ["111222"]
    assert query["clickref"] == ["Abc_defGhijklmnop1"]
    assert query["ued"] == [dest]                              # decodifica de volta ao destino exato
    assert "%25" not in url                                    # codificado uma vez só


# ==============================================================================
# 2. Conversão
# ==============================================================================

class FakeHttp:
    """Cliente httpx falso: devolve a resposta configurada e guarda o que foi enviado."""

    def __init__(self, body=None, status=200, error=None):
        self.body, self.status, self.error = body, status, error
        self.sent = []
        self.headers = None

    def __call__(self, timeout=None, headers=None):
        self.headers = headers
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None):
        self.sent.append((url, json))
        if self.error:
            raise self.error
        return httpx.Response(self.status, json=self.body, request=httpx.Request("POST", url))


def _tp_body(links):
    return {"result": {"trs": 197987, "marker": 339296, "shorten": True, "links": links},
            "code": "success", "status": 200}


@pytest.mark.asyncio
async def test_without_configuration_nothing_changes():
    http = FakeHttp()
    linker = AffiliateLinker(_config(), client_factory=http)
    assert not linker.enabled
    assert await linker.convert([("id1", GOL_URL)]) == {}
    assert http.sent == []


@pytest.mark.asyncio
async def test_awin_wraps_configured_seller_and_leaves_others():
    linker = AffiliateLinker(_config(**AWIN))
    links = await linker.convert([("gol", GOL_URL), ("agencia", "https://www.google.com/travel/clk?sig=abc")])
    assert set(links) == {"gol"}
    assert links["gol"].network == "awin"
    assert parse_qs(urlsplit(links["gol"].url).query)["ued"] == [strip_tracking(GOL_URL)]


@pytest.mark.asyncio
async def test_travelpayouts_converts_through_links_api():
    latam = "https://www.latamairlines.com/br/pt/oferta-voos?origin=CGH&utm_source=gfs"
    http = FakeHttp(_tp_body([{"url": latam, "code": "success", "partner_url": "https://latam.tp.st/kn3kv29H"}]))
    linker = AffiliateLinker(_config(**TP), client_factory=http)

    links = await linker.convert([("Abc_defGhijklmnop1", latam), ("gol", GOL_URL)])

    assert links == {"Abc_defGhijklmnop1": AffiliateLink("travelpayouts", "https://latam.tp.st/kn3kv29H")}
    [(url, body)] = http.sent
    assert url == TRAVELPAYOUTS_LINKS_URL
    assert (body["trs"], body["marker"], body["shorten"]) == (197987, 339296, True)
    assert body["links"] == [{"url": "https://www.latamairlines.com/br/pt/oferta-voos?origin=CGH",
                              "sub_id": "Abc_defGhijklmnop1"}]
    assert http.headers["X-Access-Token"] == "token-de-teste"


@pytest.mark.asyncio
async def test_travelpayouts_failures_keep_the_original_link():
    latam = "https://www.latamairlines.com/br/pt/oferta-voos?origin=CGH"
    cases = [
        FakeHttp(_tp_body([{"url": latam, "code": "failed", "message": "trs is not subscribed for brand",
                            "partner_url": ""}])),
        FakeHttp(_tp_body([{"url": latam, "code": "success", "partner_url": "https://evil.example/x"}])),
        FakeHttp(_tp_body([{"url": latam, "code": "success", "partner_url": "http://latam.tp.st/x"}])),
        FakeHttp({"code": "incorrect_request_body", "error": "invalid traffic source", "status": 400}, status=400),
        FakeHttp(error=httpx.ConnectTimeout("lento")),
    ]
    for http in cases:
        linker = AffiliateLinker(_config(**TP), client_factory=http)
        assert await linker.convert([("id1", latam)]) == {}


@pytest.mark.asyncio
async def test_travelpayouts_batches_ten_links_per_request():
    urls = [(f"id{i}", f"https://www.latamairlines.com/voo/{i}") for i in range(12)]

    class Echo(FakeHttp):
        async def post(self, url, json=None):
            self.sent.append((url, json))
            links = [{"url": item["url"], "code": "success", "partner_url": f"https://latam.tp.st/{item['sub_id']}"}
                     for item in json["links"]]
            return httpx.Response(200, json=_tp_body(links), request=httpx.Request("POST", url))

    http = Echo()
    links = await AffiliateLinker(_config(**TP), client_factory=http).convert(urls)
    assert [len(body["links"]) for _, body in http.sent] == [10, 2]
    assert links["id11"].url == "https://latam.tp.st/id11"


@pytest.mark.asyncio
async def test_awin_wins_when_both_networks_cover_the_seller():
    config = _config(**AWIN, **{**TP, "TRAVELPAYOUTS_BRAND_DOMAINS": ["voegol.com.br"]})
    http = FakeHttp()
    links = await AffiliateLinker(config, client_factory=http).convert([("gol", GOL_URL)])
    assert links["gol"].network == "awin" and http.sent == []


# ==============================================================================
# 3. Serviço de vendedores, endpoint e /go
# ==============================================================================

class FakeIgnav:
    provider_name = "ignav"
    modal = "AIR"
    is_configured = True

    def __init__(self, response):
        self.response = response
        self.client = self

    async def booking_links(self, *args, **kwargs):
        return self.response


class FakeLinker:
    def __init__(self, network="awin", fail=False):
        self.network, self.fail, self.calls = network, fail, []

    async def convert(self, items):
        self.calls.append(list(items))
        if self.fail:
            raise RuntimeError("rede fora")
        return {go_id: AffiliateLink(self.network, f"https://www.awin1.com/cread.php?clickref={go_id}")
                for go_id, _ in items}


@pytest.fixture
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'aff.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def _service(session_factory, linker):
    real = json.loads(REAL_FIXTURE.read_text(encoding="utf-8"))
    return AirQuoteService(collector=FakeIgnav(real), session_factory=session_factory, requests_remaining=10,
                           remaining_as_of=datetime(2026, 11, 1), safety_margin=0, cache_max_seconds=7200,
                           now=lambda: datetime(2026, 12, 3, 12, 0), affiliate_linker=linker)


ARGS = ("id12345678", "CGH", "SDU", "2026-12-17", "G3", "1020")


@pytest.mark.asyncio
async def test_sellers_store_affiliate_link_with_go_id_as_clickref(session_factory):
    linker = FakeLinker()
    result = await _service(session_factory, linker).get_sellers(*ARGS)

    [gol] = result.offers
    [[(sent_id, sent_url)]] = linker.calls
    assert sent_id == gol.go_id and sent_url == gol.url        # o id do /go vai como clickref
    assert gol.affiliate_network == "awin"
    with session_factory() as session:
        link = session.get(SellerLink, gol.go_id)
    assert link.url == gol.url                                 # destino do provedor preservado
    assert link.affiliate_url.endswith(gol.go_id) and link.affiliate_network == "awin"
    assert pick_booking_url(result.offers) == link.affiliate_url


@pytest.mark.asyncio
async def test_affiliate_network_failure_keeps_sellers(session_factory):
    result = await _service(session_factory, FakeLinker(fail=True)).get_sellers(*ARGS)
    [gol] = result.offers
    assert gol.go_id and gol.affiliate_network is None and gol.affiliate_url is None
    with session_factory() as session:
        assert session.get(SellerLink, gol.go_id).affiliate_url is None


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


SELLERS_URL = ("/api/v1/air/sellers?ignav_id=abcdefgh12&origin=CGH&destination=SDU"
               "&departure_date=2026-12-20&carrier_code=G3&flight_number=1020")


@patch("app.services.air_quotes.AirQuoteService.get_sellers")
def test_endpoint_flags_partners_and_discloses_commission(mock_sellers, client):
    partner = SellerOffer(seller_name="Gol", seller_type="airline", price=978.0, currency="BRL",
                          price_status="verified", url="https://b2c.voegol.com.br/segredo", observed_at="x",
                          go_id="Abc_defGhijklmnop1", affiliate_network="awin",
                          affiliate_url="https://www.awin1.com/cread.php?segredo-afiliado")
    other = partner.model_copy(update={"seller_name": "Agência", "seller_type": "agency",
                                       "go_id": "Xyz_defGhijklmnop2", "affiliate_network": None,
                                       "affiliate_url": None})
    mock_sellers.return_value = SellersResult(offers=[partner, other], observed_at="x", tier="live")

    body = client.get(SELLERS_URL).json()

    assert [s["is_affiliate"] for s in body["sellers"]] == [True, False]
    assert "comissão" in body["affiliate_notice"] and "ordem" in body["affiliate_notice"]
    raw = json.dumps(body)
    assert "segredo" not in raw and "awin1" not in raw and "affiliate_url" not in raw

    mock_sellers.return_value = SellersResult(offers=[other], observed_at="x", tier="live")
    assert client.get(SELLERS_URL).json()["affiliate_notice"] is None


def test_go_prefers_affiliate_link_and_records_the_network(client):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with SessionLocal() as db:
        db.add(SellerLink(id="AffTest_ok_00000001", provider="ignav", seller_name="Gol", seller_type="airline",
                          origin="CGH", destination="SDU", travel_date="2026-12-17", price=978.0, currency="BRL",
                          price_status="verified", url="https://b2c.voegol.com.br/compra",
                          affiliate_url="https://www.awin1.com/cread.php?awinmid=1&awinaffid=2&ued=x",
                          affiliate_network="awin", created_at=now, expires_at=now + timedelta(hours=1)))
        db.commit()

    response = client.get("/go/AffTest_ok_00000001", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"].startswith("https://www.awin1.com/cread.php?")
    with SessionLocal() as db:
        [click] = db.query(OutboundClick).filter(OutboundClick.link_id == "AffTest_ok_00000001").all()
    assert click.affiliate_network == "awin"


def test_empty_env_values_mean_not_configured(monkeypatch):
    """O .env.example traz as linhas vazias: elas não podem derrubar a configuração."""
    from app.config import Settings
    for name in ("AWIN_PUBLISHER_ID", "TRAVELPAYOUTS_TOKEN", "TRAVELPAYOUTS_MARKER", "TRAVELPAYOUTS_TRS"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("AWIN_ADVERTISERS", "{}")
    monkeypatch.setenv("TRAVELPAYOUTS_BRAND_DOMAINS", "[]")
    config = Settings(_env_file=None)
    assert config.TRAVELPAYOUTS_MARKER is None and config.AWIN_PUBLISHER_ID is None
    assert not AffiliateLinker(config).enabled
