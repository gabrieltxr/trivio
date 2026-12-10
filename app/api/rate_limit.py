"""Limite de uso por cliente nos caminhos que gastam request paga do Ignav.

Janela deslizante em memória, por processo: reiniciar zera a contagem e, com vários workers
ou instâncias, cada um conta o seu. Por isso a API roda com **uma única instância e um único
worker**. O teto global (por dia e por mês) fica no `AirQuoteService`, contado no banco, e
vale mesmo assim.

Três limites por cliente:
- `search_limiter`: buscas por hora (WebSocket).
- `booking_link_limiter`: vendedores e links de compra por hora (REST).
- `air_live_limiter`: requests ao vivo do Ignav por hora, somando tudo. É conferido pelo
  `AirQuoteService` só quando a consulta vai mesmo ao provedor (cache não conta); o cliente
  da busca em andamento chega até ele por `current_client`.
"""

from contextvars import ContextVar
import time
from collections import defaultdict, deque
from threading import Lock
from typing import Callable, Deque, Dict, Optional

from app.config import settings

WINDOW_SECONDS = 3600.0


class RateLimiter:
    """Permite até `limit()` eventos por chave a cada `WINDOW_SECONDS`. Limite 0 desliga."""

    def __init__(self, limit: Callable[[], int], clock: Callable[[], float] = time.monotonic):
        self._limit = limit
        self._clock = clock
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        """Registra uma tentativa e informa se ela cabe no limite."""
        limit = self._limit()
        if limit <= 0:
            return True
        now = self._clock()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] >= WINDOW_SECONDS:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


search_limiter = RateLimiter(lambda: settings.SEARCH_RATE_LIMIT_PER_HOUR)
booking_link_limiter = RateLimiter(lambda: settings.BOOKING_LINK_RATE_LIMIT_PER_HOUR)
air_live_limiter = RateLimiter(lambda: settings.AIR_LIVE_REQUESTS_PER_CLIENT_PER_HOUR)

# Cliente (IP) da busca ou da rota em andamento. As tarefas e threads criadas a partir dela
# (asyncio.create_task, asyncio.to_thread) herdam o valor.
current_client: ContextVar[Optional[str]] = ContextVar("trivio_current_client", default=None)


def client_key(conn) -> str:
    """IP do cliente de uma `Request` ou `WebSocket` do Starlette.

    Atrás do proxy da plataforma, o IP da conexão é o do proxy: todos os usuários dividiriam
    o mesmo limite. Com `TRUSTED_PROXY_HOPS = N`, vale o N-ésimo endereço do fim do
    `X-Forwarded-For`, o que os proxies confiáveis acrescentaram. Os itens à esquerda vêm do
    cliente e são ignorados, então não dá para escapar do limite forjando o cabeçalho.
    """
    hops = settings.TRUSTED_PROXY_HOPS
    if hops > 0:
        headers = getattr(conn, "headers", None)
        values = headers.getlist("x-forwarded-for") if headers is not None else []
        parts = [part.strip() for value in values for part in value.split(",") if part.strip()]
        if len(parts) >= hops:
            return parts[-hops]
    client = getattr(conn, "client", None)
    return getattr(client, "host", None) or "unknown"
