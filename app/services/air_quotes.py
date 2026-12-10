"""Preços aéreos ao vivo com cache de consultas, saldo de requests e coalescência.

Toda request ao provedor aéreo é paga. Este serviço fica entre a busca e o
coletor e decide, nesta ordem:

  1. Cache   — há consulta igual ainda válida em `provider_queries`? Responde dela.
  2. Saldo   — o saldo lido no painel do Ignav, menos o que foi cobrado desde a leitura,
               chegou à margem de segurança? Não chama.
  3. Coalescência — a mesma consulta já está em andamento? Espera a mesma chamada.
  4. Coletor — faz a request, registra o resultado e guarda as cotações no cache.

Falhas viram `AirProviderUnavailableError` (sem chave, sem orçamento, desligado)
ou `CollectorError` (erro do provedor), para a busca avisar o frontend em vez de
mostrar zero voos como se fosse sucesso.
"""

import asyncio
from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import secrets
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.rate_limit import RateLimiter, air_live_limiter, current_client
from app.cache.ttl_policy import calculate_ttl
from app.collectors.air.ignav import (
    IgnavCollector,
    IgnavRequestError,
    SellerOffer,
    parse_booking_links,
)
from app.collectors.base import CollectorError, StandardizedQuote
from app.config import settings
from app.database import SessionLocal
from app.models import ProviderQuery, SellerLink
from app.services.affiliates import AffiliateLinker, get_affiliate_linker

logger = logging.getLogger("trivio.services.air_quotes")

# Erros do provedor que significam "não há voos para isso", e não falha: viram
# consulta vazia em cache (não vale repetir). Nenhum deles é cobrado pelo Ignav.
EMPTY_RESULT_CODES = {"route_not_found", "unsupported_search"}

BOOKING_LINK_TTL_SECONDS = 1800   # o Ignav reaproveita resultados por até 30 min

# Quanto tempo um `/go/{id}` continua redirecionando. Maior que o cache dos vendedores
# (30 min) para a lista em cache nunca apontar para link já expirado; depois disso o
# preço exibido está velho demais e o usuário deve pesquisar de novo.
SELLER_LINK_TTL_SECONDS = 24 * 3600

# 404 sem vendedor para o itinerário: o Ignav documenta que não cobra a request.
NO_SELLERS_CODES = {"itinerary_not_found"}

# Com menos voos que isso, um preço repetido pode ser coincidência; a partir daqui, é suspeito.
UNIFORM_PRICE_MIN_FLIGHTS = 3


def flag_uniform_prices(quotes: List[StandardizedQuote]) -> List[StandardizedQuote]:
    """Marca a lista quando o provedor devolve o mesmo preço para voos distintos.

    Caso visto em 17/11 (CGH->SDU): 55 voos com R$ 2.737 cada, marcados como
    'verified' pelo Ignav. Não corrigimos o preço; só sinalizamos para o usuário.
    """
    prices = {q.route_metadata.get("price_total_brl") for q in quotes}
    suspect = len(quotes) >= UNIFORM_PRICE_MIN_FLIGHTS and len(prices) == 1 and None not in prices
    for quote in quotes:
        quote.route_metadata["price_suspect"] = suspect
        if suspect:
            quote.route_metadata["price_suspect_flights"] = len(quotes)
    if suspect:
        logger.warning(f"[ignav] {len(quotes)} voos com o mesmo preço ({next(iter(prices))}): suspeito")
    return quotes


class AirProviderUnavailableError(CollectorError):
    """O aéreo ao vivo não foi consultado: sem chave, desligado ou orçamento esgotado."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        # 'not_configured', 'disabled', 'budget_exhausted', 'daily_cap', 'monthly_cap',
        # 'client_rate_limited'
        self.reason = reason


def _utcnow() -> datetime:
    """UTC sem fuso: é como o SQLite devolve as datas, e comparamos sempre assim."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_as_of(value: Any) -> datetime:
    """Momento da leitura do saldo no painel (UTC, sem fuso, como o SQLite guarda)."""
    if isinstance(value, datetime):
        moment = value
    else:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment


def build_query_key(provider: str, kind: str, params: Dict[str, Any]) -> str:
    raw = json.dumps({"provider": provider, "kind": kind, **params}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


_QUOTE_FIELDS = {f.name for f in fields(StandardizedQuote)}


def quote_from_dict(data: Dict[str, Any]) -> StandardizedQuote:
    """Reconstrói uma StandardizedQuote a partir de `to_dict()`."""
    values = {key: value for key, value in data.items() if key in _QUOTE_FIELDS}
    for key in ("departure_time", "arrival_time"):
        if isinstance(values.get(key), str):
            values[key] = datetime.fromisoformat(values[key])
    values["route_metadata"] = json.loads(json.dumps(values.get("route_metadata") or {}))
    return StandardizedQuote(**values)


@dataclass
class SellersResult:
    """Vendedores de um voo, já com o `go_id` de cada link registrado."""

    offers: List[SellerOffer]
    observed_at: str                      # ISO UTC da consulta ao provedor
    tier: str                             # 'live', 'cache' ou 'coalesced'
    cache_age_seconds: Optional[int] = None


class AirQuoteService:
    """Busca de voos só ida com cache, orçamento e coalescência."""

    modal = "AIR"

    _inflight: Dict[str, "asyncio.Future[List[Dict[str, Any]]]"] = {}
    _inflight_sellers: Dict[str, "asyncio.Future[Dict[str, Any]]"] = {}

    def __init__(
        self,
        collector: Optional[IgnavCollector] = None,
        session_factory: Callable[[], Session] = SessionLocal,
        requests_remaining: Optional[int] = None,
        remaining_as_of: Optional[Any] = None,
        safety_margin: Optional[int] = None,
        cache_max_seconds: Optional[int] = None,
        now: Callable[[], datetime] = _utcnow,
        affiliate_linker: Optional[AffiliateLinker] = None,
        daily_cap: Optional[int] = None,
        monthly_cap: Optional[int] = None,
        client_limiter: Optional[RateLimiter] = None,
    ):
        self.collector = collector or IgnavCollector()
        self.affiliate_linker = affiliate_linker or get_affiliate_linker()
        self.provider_name = self.collector.provider_name
        self.session_factory = session_factory
        self.requests_remaining = (
            settings.AIR_REQUESTS_REMAINING if requests_remaining is None else requests_remaining
        )
        self.remaining_as_of = _parse_as_of(
            settings.AIR_REQUESTS_REMAINING_AS_OF if remaining_as_of is None else remaining_as_of
        )
        self.safety_margin = (
            settings.AIR_REQUESTS_SAFETY_MARGIN if safety_margin is None else safety_margin
        )
        self.cache_max_seconds = (
            settings.AIR_LIVE_CACHE_MAX_SECONDS if cache_max_seconds is None else cache_max_seconds
        )
        self.daily_cap = settings.AIR_DAILY_REQUEST_CAP if daily_cap is None else daily_cap
        self.monthly_cap = settings.AIR_MONTHLY_REQUEST_CAP if monthly_cap is None else monthly_cap
        self.client_limiter = client_limiter or air_live_limiter
        self._now = now

    # ------------------------------------------------------------------ saldo

    def _billed_since(self, session: Session, moment: datetime) -> int:
        stmt = select(func.coalesce(func.sum(ProviderQuery.billed), 0)).where(
            ProviderQuery.provider == self.provider_name,
            ProviderQuery.requested_at >= moment,
        )
        return int(session.execute(stmt).scalar() or 0)

    def requests_used_since_snapshot(self, session: Session) -> int:
        """Requests cobradas desde a leitura do saldo no painel do Ignav."""
        return self._billed_since(session, self.remaining_as_of)

    def _day_start(self) -> datetime:
        return self._now() - timedelta(hours=24)

    def _month_start(self) -> datetime:
        return self._now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def requests_left(self, session: Session) -> int:
        return self.requests_remaining - self.requests_used_since_snapshot(session)

    def _ensure_available(self, session: Session) -> None:
        if not self.collector.is_configured:
            raise AirProviderUnavailableError(
                "not_configured",
                "Aéreo ao vivo desligado: IGNAV_API_KEY não está configurada no .env.",
            )
        if self.requests_remaining <= 0:
            raise AirProviderUnavailableError(
                "disabled", "Aéreo ao vivo desligado (AIR_REQUESTS_REMAINING=0)."
            )
        left = self.requests_left(session)
        if left <= self.safety_margin:
            raise AirProviderUnavailableError(
                "budget_exhausted",
                f"Saldo de requests do Ignav na margem de segurança ({left} restantes; "
                f"margem {self.safety_margin}). Confira o painel e atualize AIR_REQUESTS_REMAINING.",
            )
        # Tetos globais, contados no banco: valem entre reinícios e entre instâncias. Consultas
        # distintas em paralelo podem passar juntas do teto por poucas requests.
        if self.daily_cap > 0 and self._billed_since(session, self._day_start()) >= self.daily_cap:
            raise AirProviderUnavailableError(
                "daily_cap",
                f"Teto de {self.daily_cap} requests do Ignav nas últimas 24 horas atingido (AIR_DAILY_REQUEST_CAP).",
            )
        if self.monthly_cap > 0 and self._billed_since(session, self._month_start()) >= self.monthly_cap:
            raise AirProviderUnavailableError(
                "monthly_cap",
                f"Teto de {self.monthly_cap} requests do Ignav no mês atingido (AIR_MONTHLY_REQUEST_CAP).",
            )
        # Por último, para não gastar a cota do cliente quando a consulta nem sairia.
        client = current_client.get()
        if client is not None and not self.client_limiter.allow(client):
            raise AirProviderUnavailableError(
                "client_rate_limited",
                "Limite de consultas aéreas ao vivo por hora atingido. Tente de novo mais tarde.",
            )

    def usage(self) -> Dict[str, Any]:
        """Saldo estimado de requests do Ignav, para a rota de status."""
        with self.session_factory() as session:
            used = self.requests_used_since_snapshot(session)
            used_24h = self._billed_since(session, self._day_start())
            used_month = self._billed_since(session, self._month_start())
        left = self.requests_remaining - used
        return {
            "provider": self.provider_name,
            "configured": self.collector.is_configured,
            "requests_remaining_at_snapshot": self.requests_remaining,
            "snapshot_as_of": self.remaining_as_of.isoformat(),
            "requests_used_since_snapshot": used,
            "requests_left": max(0, left),
            "safety_margin": self.safety_margin,
            "requests_last_24h": used_24h,
            "daily_cap": self.daily_cap,
            "requests_this_month": used_month,
            "monthly_cap": self.monthly_cap,
        }

    # ------------------------------------------------------------------ cache

    def _ttl_seconds(self, travel_date: str) -> int:
        tiered = calculate_ttl(travel_date, reference_date=self._now().date())
        return min(tiered or self.cache_max_seconds, self.cache_max_seconds)

    def _cached(self, session: Session, kind: str, query_key: str) -> Optional[ProviderQuery]:
        stmt = (
            select(ProviderQuery)
            .where(
                ProviderQuery.provider == self.provider_name,
                ProviderQuery.kind == kind,
                ProviderQuery.query_key == query_key,
                ProviderQuery.status.in_(("ok", "empty")),
                ProviderQuery.expires_at > self._now(),
            )
            .order_by(ProviderQuery.requested_at.desc())
            .limit(1)
        )
        return session.execute(stmt).scalars().first()

    def _record(self, session: Session, **values: Any) -> None:
        session.add(ProviderQuery(provider=self.provider_name, requested_at=self._now(), **values))
        session.commit()

    # As consultas abaixo são SQLAlchemy síncrono: rodam numa thread (asyncio.to_thread),
    # cada uma com a sua Session, para não travar o event loop da busca.

    def _lookup_or_check_budget(
        self, kind: str, query_key: str, require_payload: bool = False
    ) -> Optional[Tuple[Any, int]]:
        """Resposta em cache como (payload, idade em s); sem cache, confere o saldo e devolve None.

        Levanta AirProviderUnavailableError quando não há cache e a consulta ao vivo não pode sair.
        """
        with self.session_factory() as session:
            cached = self._cached(session, kind, query_key)
            if cached is not None and (cached.payload or not require_payload):
                age = round((self._now() - cached.requested_at).total_seconds())
                return cached.payload, age
            self._ensure_available(session)
            return None

    def _record_in_new_session(self, **values: Any) -> None:
        with self.session_factory() as session:
            self._record(session, **values)

    async def _record_async(self, **values: Any) -> None:
        await asyncio.to_thread(self._record_in_new_session, **values)

    # ------------------------------------------------------------------ busca

    async def get_quotes(self, origin: str, destination: str, travel_date: str) -> List[StandardizedQuote]:
        """Voos só ida de `origin` a `destination` (IATA) na data, ao vivo ou do cache."""
        origin, destination = origin.strip().upper(), destination.strip().upper()
        params = {"origin": origin, "destination": destination, "travel_date": travel_date,
                  "adults": 1, "cabin": "economy", "market": settings.IGNAV_MARKET}
        query_key = build_query_key(self.provider_name, "search", params)
        started = time.perf_counter()

        # A checagem e o registro do future acontecem no loop, sem await no meio, ANTES de
        # consultar o cache: quem chegar enquanto esta busca lê o cache, consulta o Ignav ou
        # grava o resultado espera por ela. Se o registro viesse depois da leitura do cache
        # (que roda numa thread), uma busca idêntica poderia escapar e pagar outra request.
        inflight = self._inflight.get(query_key)
        if inflight is not None:
            data = await asyncio.shield(inflight)
            return await asyncio.to_thread(self._materialize, data, "coalesced", started)

        future: "asyncio.Future[List[Dict[str, Any]]]" = asyncio.get_running_loop().create_future()
        self._inflight[query_key] = future
        tier, age = "live", None
        try:
            hit = await asyncio.to_thread(self._lookup_or_check_budget, "search", query_key)
            if hit is not None:
                payload, age = hit
                tier, data = "cache", list(payload or [])
                logger.info(f"[{self.provider_name}] cache {origin}->{destination} {travel_date}: {len(data)} voos ({age}s)")
            else:
                data = await self._fetch_and_record(origin, destination, travel_date, query_key)
            future.set_result(data)
        except BaseException as exc:
            future.set_exception(exc)
            future.exception()   # marca como observada; quem espera recebe a mesma exceção
            raise
        finally:
            self._inflight.pop(query_key, None)
        return await asyncio.to_thread(self._materialize, data, tier, started, age)

    async def _fetch_and_record(
        self, origin: str, destination: str, travel_date: str, query_key: str
    ) -> List[Dict[str, Any]]:
        started = time.perf_counter()
        base = dict(kind="search", query_key=query_key, origin=origin, destination=destination,
                    travel_date=travel_date)
        try:
            quotes = await self.collector.fetch_quotes(origin, destination, travel_date)
        except IgnavRequestError as exc:
            elapsed = round((time.perf_counter() - started) * 1000, 1)
            if exc.code in EMPTY_RESULT_CODES:
                await self._record_async(**base, status="empty", billed=0, quotes_count=0, elapsed_ms=elapsed,
                                         error=str(exc)[:500], payload=[],
                                         expires_at=self._now() + timedelta(seconds=self._ttl_seconds(travel_date)))
                return []
            await self._record_async(**base, status="error", billed=0, elapsed_ms=elapsed, error=str(exc)[:500])
            raise
        except Exception as exc:
            elapsed = round((time.perf_counter() - started) * 1000, 1)
            await self._record_async(**base, status="error", billed=0, elapsed_ms=elapsed,
                                     error=f"{type(exc).__name__}: {exc}"[:500])
            raise

        elapsed = round((time.perf_counter() - started) * 1000, 1)
        data = [quote.to_dict() for quote in quotes]
        await self._record_async(
            **base,
            status="ok" if data else "empty", billed=1, quotes_count=len(data), elapsed_ms=elapsed,
            payload=data, expires_at=self._now() + timedelta(seconds=self._ttl_seconds(travel_date)),
        )
        logger.info(f"[{self.provider_name}] ao vivo {origin}->{destination} {travel_date}: {len(data)} voos em {elapsed}ms")
        return data

    def _materialize(
        self, data: List[Dict[str, Any]], tier: str, started: float, cache_age_seconds: Optional[int] = None
    ) -> List[StandardizedQuote]:
        """Cópias novas das cotações (o termômetro e o pipeline alteram os metadados)."""
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        quotes = flag_uniform_prices([quote_from_dict(item) for item in data])
        for quote in quotes:
            stats = quote.route_metadata.setdefault("collector_stats", {})
            stats.update({"provider": self.provider_name, "tier": tier, "latency_ms": elapsed})
            if cache_age_seconds is not None:
                stats["cache_age_seconds"] = cache_age_seconds
        return quotes

    # ------------------------------------------------------------------ vendedores e link de compra

    def _iso_now(self) -> str:
        return self._now().replace(microsecond=0).isoformat() + "Z"

    async def get_sellers(self, ignav_id: str, origin: str, destination: str, departure_date: str,
                          carrier_code: Optional[str] = None, flight_number: Optional[str] = None) -> SellersResult:
        """Todos os vendedores do voo (companhias e agências), ordenados.

        Custa uma request ao provedor; fica em cache por 30 min, respeita o saldo e junta
        cliques simultâneos numa só chamada. Cada link sai registrado em `seller_links`
        para o `/go/{id}`.
        """
        query_key = build_query_key(self.provider_name, "sellers", {"ignav_id": ignav_id, "allow_third_party": True})

        # Mesmo cuidado da busca: o future é registrado antes de qualquer await.
        inflight = self._inflight_sellers.get(query_key)
        if inflight is not None:
            payload = await asyncio.shield(inflight)
            return self._sellers_from_payload(payload, "coalesced")

        future: "asyncio.Future[Dict[str, Any]]" = asyncio.get_running_loop().create_future()
        self._inflight_sellers[query_key] = future
        try:
            hit = await asyncio.to_thread(self._lookup_or_check_budget, "sellers", query_key, True)
            if hit is not None:
                payload, age = hit
                result = self._sellers_from_payload(payload, "cache", age)
            else:
                payload = await self._fetch_sellers(
                    query_key, ignav_id, origin.upper(), destination.upper(), departure_date, carrier_code, flight_number,
                )
                result = self._sellers_from_payload(payload, "live")
            future.set_result(payload)
        except BaseException as exc:
            future.set_exception(exc)
            future.exception()
            raise
        finally:
            self._inflight_sellers.pop(query_key, None)
        return result

    @staticmethod
    def _sellers_from_payload(payload: Dict[str, Any], tier: str, age: Optional[int] = None) -> SellersResult:
        offers = [SellerOffer(**item) for item in payload.get("offers") or []]
        return SellersResult(offers=offers, observed_at=payload.get("observed_at") or "", tier=tier,
                             cache_age_seconds=age)

    async def _fetch_sellers(self, query_key: str, ignav_id: str, origin: str, destination: str,
                             departure_date: str, carrier_code: Optional[str],
                             flight_number: Optional[str]) -> Dict[str, Any]:
        started = time.perf_counter()
        base = dict(kind="sellers", query_key=query_key, origin=origin, destination=destination,
                    travel_date=departure_date)
        observed_at = self._iso_now()

        def elapsed() -> float:
            return round((time.perf_counter() - started) * 1000, 1)

        try:
            response = await self.collector.client.booking_links(
                ignav_id, origin, destination, departure_date, carrier_code, flight_number,
            )
        except IgnavRequestError as exc:
            if exc.code in NO_SELLERS_CODES:
                payload = {"observed_at": observed_at, "offers": []}
                await self._record_async(**base, status="empty", billed=0, quotes_count=0, elapsed_ms=elapsed(),
                                         error=str(exc)[:500], payload=payload,
                                         expires_at=self._now() + timedelta(seconds=BOOKING_LINK_TTL_SECONDS))
                return payload
            await self._record_async(**base, status="error", billed=0, elapsed_ms=elapsed(), error=str(exc)[:500])
            raise
        except Exception as exc:
            await self._record_async(**base, status="error", billed=0, elapsed_ms=elapsed(),
                                     error=f"{type(exc).__name__}: {exc}"[:500])
            raise

        try:
            offers = parse_booking_links(response, observed_at)
        except CollectorError as exc:
            # A request saiu e foi cobrada; registramos para o saldo não ficar otimista.
            await self._record_async(**base, status="error", billed=1, elapsed_ms=elapsed(), error=str(exc)[:500])
            raise

        await self._attach_affiliate_links(offers)
        payload = await asyncio.to_thread(self._register_sellers, base, offers, observed_at, elapsed())
        logger.info(f"[{self.provider_name}] vendedores {origin}->{destination} {departure_date}: "
                    f"{len(offers)} em {elapsed()}ms")
        return payload

    async def _attach_affiliate_links(self, offers: List[SellerOffer]) -> None:
        """Dá a cada vendedor o id do `/go` e, se houver programa configurado, o link de afiliado.

        O id sai antes da conversão para servir de `clickref`/`sub_id` na rede (conciliação).
        A ordem dos vendedores não muda. Falha da rede deixa o link original.
        """
        for offer in offers:
            offer.go_id = secrets.token_urlsafe(16)
        try:
            links = await self.affiliate_linker.convert([(offer.go_id, offer.url) for offer in offers])
        except Exception as exc:   # rede de afiliados nunca derruba a lista de vendedores
            logger.warning(f"Links de afiliado indisponíveis ({type(exc).__name__})")
            return
        for offer in offers:
            link = links.get(offer.go_id)
            if link is not None:
                offer.affiliate_network = link.network
                offer.affiliate_url = link.url

    def _register_sellers(self, base: Dict[str, Any], offers: List[SellerOffer], observed_at: str,
                          elapsed_ms: float) -> Dict[str, Any]:
        """Grava os links para o `/go` e a consulta (cache + saldo) numa transação só."""
        now = self._now()
        with self.session_factory() as session:
            for offer in offers:
                offer.go_id = offer.go_id or secrets.token_urlsafe(16)
                session.add(SellerLink(
                    id=offer.go_id, provider=self.provider_name, seller_name=offer.seller_name[:120],
                    seller_type=offer.seller_type, origin=base["origin"], destination=base["destination"],
                    travel_date=base["travel_date"], price=offer.price, currency=offer.currency,
                    price_status=offer.price_status, url=offer.url[:2048],
                    affiliate_url=offer.affiliate_url, affiliate_network=offer.affiliate_network, created_at=now,
                    expires_at=now + timedelta(seconds=SELLER_LINK_TTL_SECONDS),
                ))
            payload = {"observed_at": observed_at, "offers": [offer.model_dump() for offer in offers]}
            session.add(ProviderQuery(
                provider=self.provider_name, requested_at=now, **base,
                status="ok" if offers else "empty", billed=1, quotes_count=len(offers), elapsed_ms=elapsed_ms,
                payload=payload, expires_at=now + timedelta(seconds=BOOKING_LINK_TTL_SECONDS),
            ))
            session.commit()
        return payload

    async def get_booking_url(self, ignav_id: str, origin: str, destination: str, departure_date: str,
                              carrier_code: Optional[str] = None, flight_number: Optional[str] = None) -> str:
        """URL de compra preferida do voo (redirecionamento direto, usado pela conexão hacker).

        Sai da mesma consulta de vendedores, então divide cache e custo com `get_sellers`.
        """
        result = await self.get_sellers(ignav_id, origin, destination, departure_date, carrier_code, flight_number)
        url = pick_booking_url(result.offers)
        if not url:
            raise CollectorError("O provedor não devolveu link de compra para este voo.")
        return url


def pick_booking_url(offers: List[SellerOffer]) -> Optional[str]:
    """Link para o redirecionamento direto: companhia com o voo já selecionado, depois voo exato.

    Usa o link de afiliado do vendedor escolhido quando existe (a escolha não depende dele).

    Dentro de cada grupo vale a ordem de `parse_booking_links` (preço confirmado e menor preço).
    """
    if not offers:
        return None
    ranked = sorted(offers, key=lambda o: (o.specificity != "exact_flight", o.seller_type != "airline"))
    return ranked[0].affiliate_url or ranked[0].url


_default_service: Optional[AirQuoteService] = None


def get_air_quote_service() -> AirQuoteService:
    """Instância compartilhada (a coalescência e o cliente valem para o processo todo)."""
    global _default_service
    if _default_service is None:
        _default_service = AirQuoteService()
    return _default_service
