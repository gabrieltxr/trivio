"""Coletor aéreo ao vivo via Ignav Flight Prices API (https://ignav.com/docs).

API contratada (chave em `X-Api-Key`), não raspagem: usa o cliente identificado
de APIs (`get_default_async_client`), sem verificação de robots.txt.

O que a API entrega, conferido numa resposta real (CGH->SDU, 07/11/2026):
  - preços em BRL com `market='BR'`, das três grandes (LATAM, GOL, Azul);
  - `price.status` 'verified' ou 'unverified' e `observed_at` (UTC) da consulta;
  - o preço é o TOTAL do bilhete, com taxas. Não há separação de tarifa e taxa;
  - não traz franquia de bagagem nas buscas sem `checked_bags`;
  - não traz link de compra: ele sai do endpoint de booking links, sob demanda,
    a partir do `ignav_id` (token opaco da conta, válido para a busca que o gerou).

Booking links (schema documentado em https://ignav.com/docs/booking-links e no OpenAPI,
conferido em 03/12/2026) e numa resposta real (CGH->SDU, G3 1020, 03/12/2026):
  - `booking_options[]`, cada um com `legs` e `links[]` (alternativas para os mesmos trechos);
  - cada link: `provider_name`, `url` (obrigatórios; a URL pode vir sem esquema),
    `provider_type` ('airline' | 'third_party' | null), `specificity`
    ('exact_flight' | 'search_results' | null), `fare_name`, `price` ({amount, currency,
    status 'verified'|'unverified'} ou null) e `baggage_pricing`;
  - por padrão só companhias; `allow_third_party: true` inclui agências (OTAs).
  - na resposta real só veio a Gol, sem agências nem `specificity`/`fare_name`, mesmo com
    `allow_third_party: true`; a URL vem com utm do Google Flights e `gclid` (o clique
    é atribuído ao Google, não ao Trivio).

Cobrança: por request bem-sucedida. Quem controla cache e orçamento é o
`app.services.air_quotes.AirQuoteService`; este módulo só fala com a API.
"""

from datetime import datetime
import logging
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlencode, urlsplit

import httpx
from pydantic import BaseModel

from app.collectors.air.boarding_fees import boarding_fee_brl
from app.collectors.air.carriers import canonical_carrier_name
from app.collectors.base import (
    BaseCollector,
    CollectorError,
    CollectorNetworkError,
    CollectorNotAuthorizedError,
    CollectorParsingError,
    CollectorRateLimitError,
    CollectorTimeoutError,
    StandardizedQuote,
    get_default_async_client,
)
from app.config import settings

logger = logging.getLogger("trivio.collectors.ignav")

PROVIDER_NAME = "ignav"


class IgnavBillingError(CollectorError):
    """Sem crédito ou com limite de gasto atingido (HTTP 402 / 429). Não adianta retentar.

    `reason` diz o motivo para a interface: 'billing_required' (402, a conta ainda não tem
    forma de pagamento ou crédito) ou 'spend_limit_reached' (429, teto mensal da conta).
    """

    def __init__(self, message: str, reason: str, code: Optional[str] = None):
        super().__init__(message)
        self.reason = reason
        self.code = code


class IgnavRequestError(CollectorError):
    """Requisição recusada pela API (HTTP 400/404/424): parâmetros ou rota sem resultado."""

    def __init__(self, message: str, code: Optional[str] = None, status_code: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _error_details(response: httpx.Response) -> Dict[str, Any]:
    try:
        return (response.json() or {}).get("error") or {}
    except Exception:
        return {}


def raise_for_ignav_status(response: httpx.Response) -> None:
    """Converte os erros documentados do Ignav nas exceções dos coletores.

    Só 503 (servidor ocupado) e erros de rede são transitórios e retentáveis.
    """
    status = response.status_code
    if status < 400:
        return
    details = _error_details(response)
    code = details.get("code")
    message = details.get("message") or response.text[:200]
    summary = f"Ignav HTTP {status} ({code or 'sem código'}): {message}"

    if status in (401, 403):
        raise CollectorNotAuthorizedError(f"{summary}. Confira IGNAV_API_KEY no .env.")
    if status == 402:
        raise IgnavBillingError(summary, reason="billing_required", code=code)
    if status == 429:
        raise IgnavBillingError(summary, reason="spend_limit_reached", code=code)
    if status == 503:
        raise CollectorRateLimitError(summary)
    raise IgnavRequestError(summary, code=code, status_code=status)


def _parse_local(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def booking_link_url(
    ignav_id: str,
    origin: str,
    destination: str,
    departure_date: str,
    carrier_code: Optional[str],
    flight_number: Optional[str],
) -> str:
    """Link da API do Trivio que resolve o link de compra só quando o usuário clica."""
    query = urlencode({
        "ignav_id": ignav_id,
        "origin": origin,
        "destination": destination,
        "departure_date": departure_date,
        "carrier_code": carrier_code or "",
        "flight_number": flight_number or "",
    })
    return f"{settings.PUBLIC_API_BASE_URL.rstrip('/')}/api/v1/air/booking-link?{query}"


def sellers_url(
    ignav_id: str,
    origin: str,
    destination: str,
    departure_date: str,
    carrier_code: Optional[str],
    flight_number: Optional[str],
) -> str:
    """Endpoint do Trivio que lista os vendedores do voo (consulta paga, só quando o usuário pede)."""
    query = urlencode({
        "ignav_id": ignav_id,
        "origin": origin,
        "destination": destination,
        "departure_date": departure_date,
        "carrier_code": carrier_code or "",
        "flight_number": flight_number or "",
    })
    return f"{settings.PUBLIC_API_BASE_URL.rstrip('/')}/api/v1/air/sellers?{query}"


def parse_ignav_one_way(
    payload: Dict[str, Any],
    origin_iata: str,
    dest_iata: str,
    departure_date: str,
    default_baggage_estimate_brl: float = 110.0,
    checkin_buffer_minutes: int = 90,
    expected_currency: str = "BRL",
) -> List[StandardizedQuote]:
    """Converte a resposta de `/api/fares/one-way` em StandardizedQuote.

    Descarta itinerários sem segmentos, com valor zero (placeholder que a própria
    API pede para não exibir) ou em outra moeda (não convertemos câmbio).
    """
    itineraries = payload.get("itineraries")
    if not isinstance(itineraries, list):
        raise CollectorParsingError("Resposta do Ignav sem a lista 'itineraries'.")

    observed_at = payload.get("observed_at")
    quotes: List[StandardizedQuote] = []
    skipped = {"currency": 0, "zero": 0, "invalid": 0}

    for itinerary in itineraries:
        try:
            price = itinerary.get("price") or {}
            amount = float(price.get("amount") or 0.0)
            currency = str(price.get("currency") or "").upper()
            if amount <= 0.0:
                skipped["zero"] += 1
                continue
            if currency != expected_currency:
                skipped["currency"] += 1
                continue

            outbound = itinerary.get("outbound") or {}
            segments = outbound.get("segments") or []
            if not segments:
                skipped["invalid"] += 1
                continue
            first, last = segments[0], segments[-1]

            departure = _parse_local(first.get("departure_time_local"))
            arrival = _parse_local(last.get("arrival_time_local"))
            if departure is None or arrival is None:
                skipped["invalid"] += 1
                continue

            duration = int(outbound.get("duration_minutes") or 0)
            if duration <= 0:
                duration = max(1, int((arrival - departure).total_seconds() // 60))

            carrier_code = (first.get("marketing_carrier_code") or "").strip().upper() or None
            carrier_name = canonical_carrier_name(carrier_code, outbound.get("carrier"))

            layovers = []
            for current, nxt in zip(segments, segments[1:]):
                arr = _parse_local(current.get("arrival_time_local"))
                dep = _parse_local(nxt.get("departure_time_local"))
                layovers.append({
                    "airport": current.get("arrival_airport"),
                    "arrival_time": current.get("arrival_time_local"),
                    "departure_time": nxt.get("departure_time_local"),
                    "duration_minutes": int((dep - arr).total_seconds() // 60) if arr and dep else None,
                })

            # O preço do Ignav é o total. A régua da ANAC mede a tarifa sem taxa de
            # embarque, então separamos a taxa estimada do aeroporto de origem.
            taxes = min(boarding_fee_brl(origin_iata), amount)
            base = round(amount - taxes, 2)

            ignav_id = itinerary.get("ignav_id")
            flight_number = f"{carrier_code or ''}{first.get('flight_number') or ''}" or None

            metadata = {
                "is_direct": len(segments) == 1,
                "stops_count": len(segments) - 1,
                "layover_airports": [s.get("arrival_airport") for s in segments[:-1]],
                "layover_details": layovers,
                "primary_flight_number": flight_number,
                "all_flight_numbers": [
                    f"{s.get('marketing_carrier_code') or ''}{s.get('flight_number') or ''}" for s in segments
                ],
                "operating_carrier_name": first.get("operating_carrier_name"),
                "has_mixed_carriers": bool(itinerary.get("has_mixed_carriers")),
                "aircraft": first.get("aircraft"),
                "baggage_included": False,          # a busca não informa franquia
                "origin_iata": origin_iata,
                "destination_iata": dest_iata,
                "price_total_brl": round(amount, 2),
                "price_status": price.get("status"),
                "price_observed_at": observed_at,
                "taxes_are_estimated": True,
                "ignav_id": ignav_id,
            }
            if ignav_id:
                link_args = (ignav_id, origin_iata, dest_iata, departure_date, carrier_code, first.get("flight_number"))
                metadata["booking_url"] = booking_link_url(*link_args)
                metadata["sellers_url"] = sellers_url(*link_args)

            quotes.append(StandardizedQuote(
                origin_external_id=origin_iata,
                destination_external_id=dest_iata,
                modal="AIR",
                provider_source=PROVIDER_NAME,
                carrier_name=carrier_name,
                service_class=str(itinerary.get("cabin_class") or "economy").upper(),
                departure_time=departure,
                arrival_time=arrival,
                duration_minutes=duration,
                door_to_door_duration_minutes=duration + checkin_buffer_minutes,
                base_price=base,
                taxes_price=round(taxes, 2),
                baggage_fee_estimate=round(default_baggage_estimate_brl, 2),
                route_metadata=metadata,
            ))
        except Exception as exc:  # um itinerário estranho não derruba o lote
            skipped["invalid"] += 1
            logger.debug(f"[ignav] Itinerário ignorado ({type(exc).__name__}: {exc})")

    if any(skipped.values()):
        logger.info(f"[ignav] {origin_iata}->{dest_iata}: itinerários descartados {skipped}")
    return quotes


# ------------------------------------------------------------------ vendedores (booking links)

SellerType = Literal["airline", "agency", "other"]

_SELLER_TYPES = {"airline": "airline", "third_party": "agency"}


class SellerOffer(BaseModel):
    """Um ponto de venda do voo: companhia ou agência, com o preço que o provedor viu.

    `url` é a página do vendedor como veio do provedor (com esquema). Ela não vai para o
    navegador: o frontend recebe só o `/go/{id}` registrado pelo serviço.
    """

    seller_name: str
    seller_type: SellerType
    provider_type: Optional[str] = None      # valor cru do provedor, para auditoria
    fare_name: Optional[str] = None
    specificity: Optional[str] = None        # 'exact_flight', 'search_results' ou None
    price: Optional[float] = None
    currency: Optional[str] = None
    price_status: Optional[str] = None       # 'verified', 'unverified' ou None (sem preço)
    url: str
    observed_at: str                         # ISO UTC da consulta ao provedor
    go_id: Optional[str] = None              # preenchido pelo serviço ao registrar o link
    # Preenchidos pelo serviço quando o vendedor tem programa de afiliado configurado.
    # Também ficam fora da resposta da API: o navegador só vê o `/go`.
    affiliate_network: Optional[str] = None
    affiliate_url: Optional[str] = None


def normalize_seller_url(raw: Any) -> Optional[str]:
    """URL absoluta http(s) do vendedor ou None. O Ignav às vezes manda sem esquema."""
    if not isinstance(raw, str):
        return None
    url = raw.strip()
    if not url or any(ch in url for ch in "\r\n\t "):
        return None
    if "://" not in url:
        if url.startswith("//") or ":" in url.split("/", 1)[0].split(".")[0]:
            return None   # 'javascript:...', 'data:...' e afins
        url = f"https://{url}"
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname or "." not in parts.hostname:
        return None
    return url


def seller_sort_key(offer: SellerOffer) -> tuple:
    """Preço confirmado primeiro; depois o menor preço; depois voo exato antes de lista de busca.

    Links sem preço vão para o fim (o provedor não garante nada sobre eles). O nome do
    vendedor só desempata, para a ordem ser estável entre consultas.
    """
    return (
        offer.price_status != "verified",
        offer.price is None,
        offer.price if offer.price is not None else 0.0,
        offer.specificity != "exact_flight",
        offer.seller_type != "airline",
        offer.seller_name.lower(),
    )


def parse_booking_links(payload: Dict[str, Any], observed_at: str) -> List[SellerOffer]:
    """Todos os vendedores de `/api/fares/booking-links`, normalizados e ordenados.

    Só ida: os `links` de todas as opções são alternativas para o mesmo voo. Links sem URL
    utilizável (sem host, esquema que não é http/https) são descartados.
    """
    options = payload.get("booking_options")
    if not isinstance(options, list):
        raise CollectorParsingError("Resposta do Ignav sem a lista 'booking_options'.")

    offers: List[SellerOffer] = []
    seen = set()
    dropped = 0
    for option in options:
        for link in (option or {}).get("links") or []:
            if not isinstance(link, dict):
                dropped += 1
                continue
            url = normalize_seller_url(link.get("url"))
            name = str(link.get("provider_name") or "").strip()
            if not url or not name:
                dropped += 1
                continue
            price = link.get("price") if isinstance(link.get("price"), dict) else {}
            amount = price.get("amount")
            try:
                amount = float(amount) if amount is not None else None
            except (TypeError, ValueError):
                amount = None
            if amount is not None and amount <= 0:
                amount = None   # valor zero é placeholder do provedor, não preço
            provider_type = link.get("provider_type")
            offer = SellerOffer(
                seller_name=name,
                seller_type=_SELLER_TYPES.get(provider_type, "other"),
                provider_type=provider_type,
                fare_name=(link.get("fare_name") or None),
                specificity=link.get("specificity"),
                price=round(amount, 2) if amount is not None else None,
                currency=(str(price.get("currency") or "").upper() or None) if amount is not None else None,
                price_status=price.get("status") if amount is not None else None,
                url=url,
                observed_at=observed_at,
            )
            key = (offer.seller_name, offer.fare_name, offer.url)
            if key in seen:
                continue
            seen.add(key)
            offers.append(offer)

    if dropped:
        logger.info(f"[ignav] booking links descartados por URL ou nome inválido: {dropped}")
    return sorted(offers, key=seller_sort_key)


class IgnavClient:
    """Chamadas HTTP à API do Ignav (busca só ida e link de compra)."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        market: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
    ):
        self.api_key = api_key if api_key is not None else settings.IGNAV_API_KEY
        self.base_url = (base_url or settings.IGNAV_BASE_URL).rstrip("/")
        self.market = market or settings.IGNAV_MARKET
        self.timeout_seconds = timeout_seconds or settings.IGNAV_TIMEOUT_SECONDS

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    async def _post(self, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
        if not self.is_configured:
            raise CollectorError("IGNAV_API_KEY não configurada.")
        headers = {"X-Api-Key": self.api_key, "Content-Type": "application/json"}
        try:
            async with get_default_async_client(timeout=self.timeout_seconds, headers=headers) as client:
                response = await client.post(f"{self.base_url}{path}", json=body)
        except httpx.TimeoutException as exc:
            raise CollectorTimeoutError(f"Timeout no Ignav ({path}): {exc}") from exc
        except httpx.NetworkError as exc:
            raise CollectorNetworkError(f"Falha de rede no Ignav ({path}): {exc}") from exc

        raise_for_ignav_status(response)
        try:
            return response.json()
        except ValueError as exc:
            raise CollectorParsingError(f"Resposta não-JSON do Ignav ({path}).") from exc

    async def search_one_way(self, origin: str, destination: str, departure_date: str) -> Dict[str, Any]:
        return await self._post("/api/fares/one-way", {
            "origin": origin.upper(),
            "destination": destination.upper(),
            "departure_date": departure_date,
            "adults": 1,
            "cabin_class": "economy",
            "market": self.market,
        })

    async def booking_links(
        self,
        ignav_id: str,
        origin: str,
        destination: str,
        departure_date: str,
        carrier_code: Optional[str] = None,
        flight_number: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Links de compra de companhias e agências (`allow_third_party`).

        A API aceita UM modo de busca por vez (ignav_id OU dados do voo). Tenta pelo
        `ignav_id`; se ele não existir mais (expira com a busca que o gerou), tenta pelos
        dados do voo, quando informados. No modo manual o padrão é só companhias, então
        `allow_third_party` vai explícito nos dois modos.
        """
        try:
            return await self._post("/api/fares/booking-links", {"ignav_id": ignav_id, "allow_third_party": True})
        except IgnavRequestError as exc:
            if exc.code != "ignav_id_not_found" or not (carrier_code and flight_number):
                raise
        logger.info(f"[ignav] ignav_id expirado; buscando link pelos dados do voo {carrier_code}{flight_number}.")
        return await self._post("/api/fares/booking-links", {
            "origin": origin.upper(),
            "destination": destination.upper(),
            "departure_date": departure_date,
            "outbound_carrier_code": carrier_code,
            "outbound_flight_number": flight_number,
            "adults": 1,
            "market": self.market,
            "allow_third_party": True,
        })


class IgnavCollector(BaseCollector):
    """Coletor de voos só ida via Ignav. Uma chamada de `fetch_quotes` = uma request paga."""

    provider_name = PROVIDER_NAME
    modal = "AIR"

    def __init__(self, client: Optional[IgnavClient] = None):
        self.client = client or IgnavClient()

    @property
    def is_configured(self) -> bool:
        return self.client.is_configured

    async def fetch_quotes(
        self, origin_ext_id: str, dest_ext_id: str, travel_date: str
    ) -> List[StandardizedQuote]:
        # Sem @collector_retry de propósito: cada tentativa pode ser cobrada.
        payload = await self.client.search_one_way(origin_ext_id, dest_ext_id, travel_date)
        return parse_ignav_one_way(
            payload,
            origin_iata=origin_ext_id.upper(),
            dest_iata=dest_ext_id.upper(),
            departure_date=travel_date,
            default_baggage_estimate_brl=settings.DEFAULT_FLIGHT_BAGGAGE_FEE_ESTIMATE_BRL,
            checkin_buffer_minutes=settings.AIRPORT_DOMESTIC_CHECKIN_BUFFER_MINUTES,
        )
