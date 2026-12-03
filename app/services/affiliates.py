"""Links de afiliado para a saída ao vendedor (`/go/{id}`): Awin e Travelpayouts.

O link do provedor (Ignav) aponta para o site do vendedor, mas com o rastreio do Google
(`gclid`, `utm_*`): a visita fica atribuída a ele. Quando o vendedor tem programa de
afiliado configurado, a saída passa pela rede de afiliados, e o clique (e a comissão)
fica com o Trivio. Sem configuração, nada muda.

- **Awin:** o link é montado aqui, no formato documentado
  `https://www.awin1.com/cread.php?awinmid=…&awinaffid=…&clickref=…&ued=<URL codificada>`.
- **Travelpayouts:** o link de parceiro vem da API de links
  (`POST https://api.travelpayouts.com/links/v1/create`, até 10 links por request). Só é
  aceito se o domínio devolvido estiver em `TRAVELPAYOUTS_LINK_DOMAINS`.

Regras:
- A ordem dos vendedores não muda: comissão não influencia o ranking.
- O destino continua sendo a URL que veio do provedor (sem os parâmetros de rastreio de
  terceiros); a rede só intermedeia o clique. O `/go` segue sem redirecionamento aberto.
- `clickref`/`sub_id` recebem o id opaco do `/go`, para conciliar cliques e comissões depois.
- Falha da rede de afiliados nunca quebra a lista: o vendedor fica com o link original.
"""

from dataclasses import dataclass
import logging
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, unquote_plus, urlencode, urlsplit, urlunsplit

import httpx

from app.collectors.base import get_default_async_client
from app.config import settings

logger = logging.getLogger("trivio.services.affiliates")

AWIN_BASE_URL = "https://www.awin1.com/cread.php"
TRAVELPAYOUTS_LINKS_URL = "https://api.travelpayouts.com/links/v1/create"
TRAVELPAYOUTS_BATCH_SIZE = 10

# Parâmetros de rastreio de anúncios que atribuiriam a visita a outra origem.
TRACKING_PARAMS = {"gclid", "gbraid", "wbraid", "dclid", "fbclid", "msclkid", "gclsrc"}


@dataclass(frozen=True)
class AffiliateLink:
    network: str        # 'awin' ou 'travelpayouts'
    url: str


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def domain_match(host: str, domains: Sequence[str]) -> Optional[str]:
    """O domínio configurado que cobre o host (o próprio ou um subdomínio), ou None."""
    host = (host or "").lower().rstrip(".")
    for domain in domains:
        clean = (domain or "").lower().strip().lstrip(".")
        if clean and (host == clean or host.endswith("." + clean)):
            return clean
    return None


def strip_tracking(url: str) -> str:
    """Remove o rastreio de anúncios (gclid, utm_*…) e mantém o resto da URL byte a byte.

    Os pares são filtrados sem decodificar e recodificar, para não alterar parâmetros que o
    site do vendedor lê do jeito que vieram (ex.: `vooSelecionado1=G31020|97800BRL` da Gol).
    """
    parts = urlsplit(url)
    if not parts.query:
        return url
    kept = []
    for pair in parts.query.split("&"):
        key = unquote_plus(pair.split("=", 1)[0]).lower()
        if key in TRACKING_PARAMS or key.startswith("utm_"):
            continue
        kept.append(pair)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(kept), parts.fragment))


def awin_url(destination: str, advertiser_id: int, publisher_id: str, clickref: Optional[str] = None) -> str:
    """Deep link da Awin com o destino codificado uma vez só (`ued`), como pede a documentação."""
    params = [("awinmid", str(advertiser_id)), ("awinaffid", publisher_id)]
    if clickref:
        params.append(("clickref", clickref))
    params.append(("ued", destination))
    return f"{AWIN_BASE_URL}?{urlencode(params, quote_via=quote, safe='')}"


class AffiliateLinker:
    """Troca o link do vendedor pelo link de afiliado quando há programa configurado."""

    def __init__(self, config: Any = None, client_factory: Optional[Callable[..., httpx.AsyncClient]] = None):
        self.config = config or settings
        self.client_factory = client_factory or get_default_async_client

    # --- configuração --------------------------------------------------------
    def _awin_advertiser(self, host: str) -> Optional[int]:
        if not self.config.AWIN_PUBLISHER_ID:
            return None
        advertisers = self.config.AWIN_ADVERTISERS or {}
        domain = domain_match(host, list(advertisers))
        return advertisers.get(domain) if domain else None

    def _travelpayouts_ready(self) -> bool:
        c = self.config
        return bool(c.TRAVELPAYOUTS_TOKEN and c.TRAVELPAYOUTS_MARKER and c.TRAVELPAYOUTS_TRS
                    and c.TRAVELPAYOUTS_BRAND_DOMAINS)

    @property
    def enabled(self) -> bool:
        awin = bool(self.config.AWIN_PUBLISHER_ID and self.config.AWIN_ADVERTISERS)
        return awin or self._travelpayouts_ready()

    # --- conversão -----------------------------------------------------------
    async def convert(self, items: Sequence[Tuple[str, str]]) -> Dict[str, AffiliateLink]:
        """Links de afiliado por id do `/go`. `items` = [(go_id, url do vendedor), ...]."""
        result: Dict[str, AffiliateLink] = {}
        if not self.enabled:
            return result

        pending_tp: List[Tuple[str, str]] = []
        for go_id, url in items:
            host = _host(url)
            advertiser = self._awin_advertiser(host)
            if advertiser is not None:
                result[go_id] = AffiliateLink(
                    "awin", awin_url(strip_tracking(url), advertiser, self.config.AWIN_PUBLISHER_ID, go_id),
                )
            elif self._travelpayouts_ready() and domain_match(host, self.config.TRAVELPAYOUTS_BRAND_DOMAINS):
                pending_tp.append((go_id, strip_tracking(url)))

        for start in range(0, len(pending_tp), TRAVELPAYOUTS_BATCH_SIZE):
            result.update(await self._travelpayouts_batch(pending_tp[start:start + TRAVELPAYOUTS_BATCH_SIZE]))
        return result

    async def _travelpayouts_batch(self, batch: List[Tuple[str, str]]) -> Dict[str, AffiliateLink]:
        c = self.config
        body = {
            "trs": c.TRAVELPAYOUTS_TRS,
            "marker": c.TRAVELPAYOUTS_MARKER,
            "shorten": True,
            "links": [{"url": url, "sub_id": go_id} for go_id, url in batch],
        }
        headers = {"X-Access-Token": c.TRAVELPAYOUTS_TOKEN, "Content-Type": "application/json"}
        try:
            async with self.client_factory(timeout=c.TRAVELPAYOUTS_TIMEOUT_SECONDS, headers=headers) as client:
                response = await client.post(TRAVELPAYOUTS_LINKS_URL, json=body)
            response.raise_for_status()
            links = (response.json().get("result") or {}).get("links") or []
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            # Sem o token no log: só o tipo do erro e o status, quando houver.
            status = getattr(getattr(exc, "response", None), "status_code", None)
            logger.warning(f"Travelpayouts: links de parceiro indisponíveis ({type(exc).__name__}, status={status})")
            return {}

        converted: Dict[str, AffiliateLink] = {}
        for (go_id, sent_url), item in zip(batch, links):
            if not isinstance(item, dict) or item.get("code") != "success":
                message = item.get("message") if isinstance(item, dict) else None
                logger.info(f"Travelpayouts: link não convertido para {_host(sent_url)} ({message})")
                continue
            partner_url = item.get("partner_url")
            if self._valid_partner_url(partner_url):
                converted[go_id] = AffiliateLink("travelpayouts", partner_url)
            else:
                logger.warning(f"Travelpayouts: link de parceiro recusado (domínio {_host(str(partner_url))})")
        return converted

    def _valid_partner_url(self, url: Any) -> bool:
        if not isinstance(url, str) or len(url) > 2048 or any(ch in url for ch in "\r\n\t "):
            return False
        parts = urlsplit(url)
        return parts.scheme == "https" and bool(domain_match(parts.hostname or "", self.config.TRAVELPAYOUTS_LINK_DOMAINS))


_default_linker: Optional[AffiliateLinker] = None


def get_affiliate_linker() -> AffiliateLinker:
    global _default_linker
    if _default_linker is None:
        _default_linker = AffiliateLinker()
    return _default_linker
