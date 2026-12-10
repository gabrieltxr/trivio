"""Trivio Configuration Settings.

Uses pydantic-settings to validate and load environment variables with robust
defaults for local development and production.
"""

from functools import lru_cache
from typing import Dict, List, Optional
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # General App Settings
    PROJECT_NAME: str = "Trivio"
    ENVIRONMENT: str = "development"
    # Com DEBUG ligado, um erro não tratado devolve o traceback ao cliente. Só para depurar.
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    CORS_ORIGINS: List[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    # Limite por IP de buscas e de links de compra por hora (cada um pode gastar request paga
    # do Ignav). 0 desliga. Atrás de proxy, rode o uvicorn com --proxy-headers para o IP real.
    SEARCH_RATE_LIMIT_PER_HOUR: int = 30
    BOOKING_LINK_RATE_LIMIT_PER_HOUR: int = 30
    # Requests ao vivo do Ignav por IP por hora, somando busca, conexões, vendedores e link de
    # compra (uma busca com conexões ônibus + avião gasta várias). 0 desliga.
    AIR_LIVE_REQUESTS_PER_CLIENT_PER_HOUR: int = 40
    # Quantos proxies confiáveis ficam na frente da API (o da plataforma de hospedagem = 1).
    # Com N > 0, o IP do cliente é o N-ésimo item do fim do X-Forwarded-For, o que o proxy
    # da plataforma acrescentou; o resto do cabeçalho vem do cliente e pode ser forjado.
    # 0 = usa o IP da conexão (desenvolvimento local, sem proxy).
    TRUSTED_PROXY_HOPS: int = 0
    # Busca aceita ida de hoje até este número de dias à frente.
    SEARCH_MAX_DAYS_AHEAD: int = 365

    # Database Configuration
    DATABASE_URL: str = "sqlite:///./trivio_dev.db"
    DB_ECHO: bool = False

    # Identificação e Conformidade da Coleta Automatizada
    # O Trivio se identifica honestamente; nunca se passa por um navegador.
    # Preencha BOT_INFO_URL/BOT_CONTACT_EMAIL para que os sites possam falar com você.
    BOT_NAME: str = "TrivioBot"
    BOT_VERSION: str = "1.0"
    BOT_INFO_URL: str = ""        # Ex: https://trivio.com.br/bot
    BOT_CONTACT_EMAIL: str = ""   # Ex: bot@trivio.com.br
    DEFAULT_CRAWL_DELAY_SECONDS: float = 2.0  # Usado quando o robots.txt não declara Crawl-delay

    # Engine Heuristics & Mathematical Defaults (Trivio Score & Geodesic Radius)
    DEFAULT_HOURLY_TIME_VALUE_BRL: float = 35.0  # R$ 35,00/h base
    DEFAULT_CATCHMENT_RADIUS_KM: float = 120.0  # Raio geodésico de busca
    AIRPORT_DOMESTIC_CHECKIN_BUFFER_MINUTES: int = 90  # Antecedência aeroporto
    BUS_TERMINAL_CHECKIN_BUFFER_MINUTES: int = 20  # Antecedência rodoviária
    DEFAULT_FLIGHT_BAGGAGE_FEE_ESTIMATE_BRL: float = 110.0  # Estimativa bagagem 23kg

    # Endereço público da API, usado para montar links que o navegador abre
    # (ex: o link de compra do aéreo, resolvido sob demanda).
    PUBLIC_API_BASE_URL: str = "http://localhost:8000"

    # Preços aéreos ao vivo (Ignav Flight Prices API)
    IGNAV_API_KEY: Optional[str] = None
    IGNAV_BASE_URL: str = "https://ignav.com"
    IGNAV_MARKET: str = "BR"                  # Mercado brasileiro: preços em BRL
    IGNAV_TIMEOUT_SECONDS: float = 30.0

    # Saldo de requests do Ignav lido no painel do provedor. O plano gratuito tem 1.000
    # requests únicas (não renovam por mês). O Trivio desconta as requests cobradas desde
    # a leitura (busca, link de compra) e para de consultar ao chegar na margem de
    # segurança, avisando o frontend. Ao conferir o painel, atualize os dois valores.
    # 0 desliga o aéreo ao vivo.
    AIR_REQUESTS_REMAINING: int = 980
    AIR_REQUESTS_REMAINING_AS_OF: str = "2026-11-10T23:54:36"   # UTC, momento da leitura
    AIR_REQUESTS_SAFETY_MARGIN: int = 20
    # Tetos globais de requests cobradas, contados no banco (valem entre reinícios e
    # instâncias): nas últimas 24 horas e no mês corrente (UTC). 0 desliga cada um.
    AIR_DAILY_REQUEST_CAP: int = 200
    AIR_MONTHLY_REQUEST_CAP: int = 3000
    # Teto de validade do cache de consultas aéreas, acima das faixas por data de viagem.
    AIR_LIVE_CACHE_MAX_SECONDS: int = 7200
    # Grava as cotações ao vivo no histórico permanente (FareQuote). Desligado até
    # confirmar que os termos de uso do provedor permitem guardar preços.
    AIR_PERSIST_LIVE_QUOTES: bool = False

    # Taxa de embarque doméstica estimada, para separar tarifa e taxa no preço total
    # do provedor (a régua da ANAC usa a tarifa sem taxa). Os valores de 2026 ficam
    # entre R$ 33 e R$ 55 conforme o aeroporto; por aeroporto em app/collectors/air/boarding_fees.py.
    DEFAULT_DOMESTIC_BOARDING_FEE_BRL: float = 40.0

    # Links de afiliado na saída para o vendedor (/go). Sem os ids, a saída usa o link do
    # provedor como veio. Cada vendedor só entra depois de aprovado no programa dele.
    # Awin: id de publisher e, por domínio do vendedor, o id do anunciante (awinmid).
    #   ex.: AWIN_ADVERTISERS={"voegol.com.br": 12345}
    AWIN_PUBLISHER_ID: Optional[str] = None
    AWIN_ADVERTISERS: Dict[str, int] = Field(default_factory=dict)
    # Travelpayouts: token da API, marker (id do parceiro), trs (id do projeto) e os
    # domínios dos vendedores cujos programas o projeto assinou. O link de parceiro vem da
    # API de links; só são aceitos os domínios de TRAVELPAYOUTS_LINK_DOMAINS.
    TRAVELPAYOUTS_TOKEN: Optional[str] = None
    TRAVELPAYOUTS_MARKER: Optional[int] = None
    TRAVELPAYOUTS_TRS: Optional[int] = None
    TRAVELPAYOUTS_BRAND_DOMAINS: List[str] = Field(default_factory=list)
    TRAVELPAYOUTS_LINK_DOMAINS: List[str] = Field(default_factory=lambda: ["tp.st", "tp.media"])
    TRAVELPAYOUTS_TIMEOUT_SECONDS: float = 5.0

    @field_validator("TRAVELPAYOUTS_MARKER", "TRAVELPAYOUTS_TRS", mode="before")
    @classmethod
    def _empty_int_is_none(cls, value):
        """Linha vazia no .env (`TRAVELPAYOUTS_MARKER=`) significa 'não configurado'."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("IGNAV_API_KEY", "TRAVELPAYOUTS_TOKEN", "AWIN_PUBLISHER_ID", mode="before")
    @classmethod
    def _strip_secret(cls, value):
        """Remove espaços e quebras de linha (ex: .env salvo com CRLF); vazio vira None."""
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None


    def allowed_origins(self) -> List[str]:
        """Origens aceitas pelo CORS e pelo WebSocket. O frontend local só entra em desenvolvimento."""
        origins = list(self.CORS_ORIGINS)
        if self.ENVIRONMENT == "development":
            for local in ("http://localhost:3000", "http://127.0.0.1:3000"):
                if local not in origins:
                    origins.append(local)
        return origins


@lru_cache()
def get_settings() -> Settings:
    """Return a cached instance of application settings."""
    return Settings()


settings = get_settings()
