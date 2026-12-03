"""Rota de saída para o site do vendedor (`/go/{id}`).

Só redireciona para links registrados em `seller_links`, que o serviço aéreo grava a partir
da resposta do provedor. O navegador conhece apenas o id opaco; não existe parâmetro com
URL, então a rota não pode ser usada como redirecionador aberto.

Quando o vendedor tem programa de afiliado configurado, o destino é o link de afiliado
registrado junto (Awin ou Travelpayouts, ver `app/services/affiliates.py`), que leva ao
mesmo site do vendedor.

Cada clique vira uma linha em `outbound_clicks` sem dado pessoal (LGPD): vendedor, rota,
preço exibido, rede de afiliado usada e horário.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Callable, Optional

from sqlalchemy.orm import Session

from app.config import settings
from app.models import OutboundClick, SellerLink

GO_ID_PATTERN = r"^[A-Za-z0-9_-]{16,32}$"
_GO_ID_RE = re.compile(GO_ID_PATTERN)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def go_url(go_id: str) -> str:
    return f"{settings.PUBLIC_API_BASE_URL.rstrip('/')}/go/{go_id}"


@dataclass
class GoResolution:
    status: str                 # 'ok', 'not_found', 'expired'
    url: Optional[str] = None


def resolve_and_record_click(db: Session, go_id: str, now: Callable[[], datetime] = _utcnow) -> GoResolution:
    """URL do vendedor para o id registrado, gravando o clique; nada é gravado se o link não vale."""
    if not _GO_ID_RE.match(go_id or ""):
        return GoResolution("not_found")
    link = db.get(SellerLink, go_id)
    if link is None:
        return GoResolution("not_found")
    moment = now()
    if link.expires_at <= moment:
        return GoResolution("expired")
    db.add(OutboundClick(
        link_id=link.id, seller_name=link.seller_name, seller_type=link.seller_type,
        origin=link.origin, destination=link.destination, travel_date=link.travel_date,
        displayed_price=link.price, currency=link.currency, affiliate_network=link.affiliate_network,
        clicked_at=moment,
    ))
    db.commit()
    return GoResolution("ok", link.affiliate_url or link.url)
