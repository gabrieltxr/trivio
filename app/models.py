"""Trivio ORM Database Models.

Defines the entity hierarchy for multi-modal travel intelligence:
Hub -> Terminal -> ProviderMapping and FareQuote.
"""

from datetime import datetime, timezone
import enum
from sqlalchemy import (
    Column,
    Integer,
    String,
    Float,
    DateTime,
    ForeignKey,
    Enum as SQLEnum,
    Index,
    JSON,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import relationship
from app.database import Base


class ModalType(str, enum.Enum):
    """Travel transport mode."""
    AIR = "AIR"
    ROAD = "ROAD"


class Hub(Base):
    """Município ou Região Metropolitana âncora (Base IBGE)."""
    __tablename__ = "hubs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ibge_code = Column(String(7), unique=True, nullable=False, index=True)
    name = Column(String(120), nullable=False)
    state = Column(String(2), nullable=False, index=True)
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)

    terminals = relationship(
        "Terminal",
        back_populates="hub",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Hub(id={self.id}, name='{self.name}', state='{self.state}')>"


class Terminal(Base):
    """Aeroporto ou Rodoviária específica dentro de um Hub."""
    __tablename__ = "terminals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    hub_id = Column(Integer, ForeignKey("hubs.id"), nullable=False, index=True)
    name = Column(String(150), nullable=False)
    modal = Column(SQLEnum(ModalType), nullable=False, index=True)
    official_code = Column(String(20), index=True)  # Ex: IATA ('GRU', 'POA') ou sigla rodoviária
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    avg_city_center_distance_km = Column(Float, default=10.0)
    estimated_transfer_cost_brl = Column(Float, default=25.0)
    estimated_transfer_minutes = Column(Integer, default=30)

    hub = relationship("Hub", back_populates="terminals")
    provider_mappings = relationship(
        "ProviderMapping",
        back_populates="terminal",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Terminal(id={self.id}, name='{self.name}', modal='{self.modal}', code='{self.official_code}')>"


class ProviderMapping(Base):
    """De-Para de códigos de terminais em cada plataforma/agregador."""
    __tablename__ = "provider_mappings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    terminal_id = Column(Integer, ForeignKey("terminals.id"), nullable=False)
    provider_name = Column(String(50), nullable=False, index=True)  # Ex: 'ignav', 'clickbus'
    external_id = Column(String(100), nullable=False)               # Ex: 'sao-paulo-tiete-sp' ou '4812'

    terminal = relationship("Terminal", back_populates="provider_mappings")

    __table_args__ = (
        UniqueConstraint("provider_name", "external_id", name="uq_provider_external_id"),
    )

    def __repr__(self) -> str:
        return f"<ProviderMapping(provider='{self.provider_name}', external_id='{self.external_id}')>"


class FareQuote(Base):
    """Registro de preço, score de atrito e detalhes técnicos de uma viagem coletada."""
    __tablename__ = "fare_quotes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    dedup_signature = Column(String(120), index=True, nullable=False)  # Hash único: modal+carrier+orig+dest+dep_time
    origin_terminal_id = Column(Integer, ForeignKey("terminals.id"), nullable=False, index=True)
    destination_terminal_id = Column(Integer, ForeignKey("terminals.id"), nullable=False, index=True)
    
    # Sem índice próprio: só dois valores. Sem estatísticas, o SQLite preferia esse índice
    # ao das colunas seletivas (terminais) e varria metade da tabela.
    modal = Column(SQLEnum(ModalType), nullable=False)
    provider_source = Column(String(50), nullable=False)  # Quem forneceu o dado (ex: 'ignav')
    carrier_name = Column(String(100), nullable=False)    # Quem opera (ex: 'Azul', 'Viação Guanabara')
    service_class = Column(String(50))                    # Ex: 'ECONOMY', 'SEMI_LEITO', 'LEITO'
    
    departure_time = Column(DateTime, nullable=False, index=True)
    arrival_time = Column(DateTime, nullable=False)
    duration_minutes = Column(Integer, nullable=False)
    door_to_door_duration_minutes = Column(Integer, nullable=False)
    
    base_price = Column(Float, nullable=False)
    taxes_price = Column(Float, default=0.0)
    baggage_fee_estimate = Column(Float, default=0.0)
    transfer_cost_estimate = Column(Float, default=0.0)
    total_effective_price = Column(Float, nullable=False, index=True)
    
    # Métrica composta do Trivio (Menor valor = Melhor relação Custo x Tempo x Conforto)
    trivio_score = Column(Float, index=True)
    
    # Armazena paradas intermediárias, conexões, termômetro de preço e prós/contras gerados
    route_metadata = Column(JSON, default=dict)
    
    collected_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    expires_at = Column(DateTime, nullable=False, index=True)  # Controlado pelo Smart Cache TTL Policy

    origin_terminal = relationship("Terminal", foreign_keys=[origin_terminal_id])
    destination_terminal = relationship("Terminal", foreign_keys=[destination_terminal_id])

    def __repr__(self) -> str:
        return (
            f"<FareQuote(id={self.id}, carrier='{self.carrier_name}', modal='{self.modal}', "
            f"price={self.total_effective_price}, score={self.trivio_score})>"
        )


class RouteMonthlyFare(Base):
    """Preço médio ponderado de uma rota, classe e mês de viagem, num mês de emissão.

    É a série que alimenta o Termômetro. Duas fontes oficiais:

    - ANTT/Monitriip (ROAD): rota entre municípios; os percentis são calculados
      sobre as médias dos meses de viagem.
    - ANAC/tarifas domésticas (AIR): rota entre aeroportos ICAO (origin_city e
      destination_city guardam o código, ex: 'SBSP'); trip_month e emission_period
      são o mesmo mês de VENDA; e os percentis ponderados por assento vêm prontos
      em p10_brl..p90_brl, porque a dispersão dentro do mês é o que importa.
    """
    __tablename__ = "route_monthly_fares"

    id = Column(Integer, primary_key=True, autoincrement=True)

    route_key = Column(String(160), nullable=False, index=True)
    origin_city = Column(String(120), nullable=False)
    origin_state = Column(String(2))
    destination_city = Column(String(120), nullable=False)
    destination_state = Column(String(2))

    # Sem índice próprio (ver ensure_schema): só dois valores, ~300 mil linhas ROAD. Sem
    # estatísticas, o SQLite o escolhia no lugar do índice único de route_key (56 ms x 0,15 ms).
    modal = Column(SQLEnum(ModalType), nullable=False, default=ModalType.ROAD)
    service_class = Column(String(50), nullable=False)

    trip_month = Column(String(7), nullable=False, index=True)       # 'AAAA-MM'
    emission_period = Column(String(7), nullable=False, index=True)  # 'AAAA-MM'
    source = Column(String(50), nullable=False, default="antt_monitriip")

    sample_size = Column(Integer, nullable=False)  # bilhetes
    mean_brl = Column(Float, nullable=False)
    min_brl = Column(Float, nullable=False)
    max_brl = Column(Float, nullable=False)

    # Percentis ponderados pela amostra (assentos, na ANAC). Nulos na série da ANTT.
    p10_brl = Column(Float, nullable=True)
    p25_brl = Column(Float, nullable=True)
    p50_brl = Column(Float, nullable=True)
    p75_brl = Column(Float, nullable=True)
    p90_brl = Column(Float, nullable=True)

    imported_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        UniqueConstraint(
            "route_key", "service_class", "trip_month", "emission_period", "source",
            name="uq_route_monthly_fare",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<RouteMonthlyFare(route='{self.route_key}', class='{self.service_class}', "
            f"viagem={self.trip_month}, emissao={self.emission_period}, n={self.sample_size})>"
        )


class ProviderQuery(Base):
    """Uma consulta feita (ou evitada) a um provedor pago de preços ao vivo.

    Faz três papéis:
      - cache: uma consulta 'ok' ou 'empty' ainda válida é respondida daqui, sem
        nova request. Guardar a consulta vazia evita pagar de novo por uma rota
        sem voos;
      - orçamento: as linhas 'ok'/'empty' do mês são as requests cobradas;
      - auditoria: erros ficam registrados (não contam no orçamento nem viram cache).

    As cotações guardadas aqui expiram junto com a consulta; o histórico
    permanente (FareQuote) é controlado por AIR_PERSIST_LIVE_QUOTES.
    """
    __tablename__ = "provider_queries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    provider = Column(String(50), nullable=False, index=True)
    kind = Column(String(30), nullable=False, default="search")  # 'search' ou 'booking_link'
    query_key = Column(String(64), nullable=False, index=True)    # SHA-256 dos parâmetros normalizados
    origin = Column(String(10))
    destination = Column(String(10))
    travel_date = Column(String(10))                             # 'AAAA-MM-DD'
    requested_at = Column(DateTime, nullable=False, index=True, default=lambda: datetime.now(timezone.utc))
    expires_at = Column(DateTime, nullable=True, index=True)
    status = Column(String(20), nullable=False)                  # 'ok', 'empty', 'error'
    billed = Column(Integer, nullable=False, default=0)          # 1 quando a request conta como cobrada
    quotes_count = Column(Integer, nullable=False, default=0)
    elapsed_ms = Column(Float)
    error = Column(String(500))
    payload = Column(JSON)                                       # cotações serializadas (cache) ou link

    def __repr__(self) -> str:
        return (
            f"<ProviderQuery({self.provider} {self.kind} {self.origin}->{self.destination} "
            f"{self.travel_date} status={self.status} n={self.quotes_count})>"
        )


class SellerLink(Base):
    """Link de um vendedor (companhia ou agência) devolvido pelo provedor, registrado para o `/go`.

    A rota de saída só redireciona para URLs que estão aqui, gravadas a partir da resposta
    do provedor: o navegador recebe apenas o `id` opaco, nunca a URL, então o `/go` não
    vira redirecionador aberto. O link expira em `expires_at` (o preço envelhece).
    """
    __tablename__ = "seller_links"

    id = Column(String(32), primary_key=True)                     # token aleatório, URL-safe
    provider = Column(String(50), nullable=False)                 # quem devolveu o link ('ignav')
    seller_name = Column(String(120), nullable=False)
    seller_type = Column(String(20), nullable=False)              # 'airline', 'agency', 'other'
    origin = Column(String(10))
    destination = Column(String(10))
    travel_date = Column(String(10))
    price = Column(Float)                                         # preço exibido ao usuário
    currency = Column(String(3))
    price_status = Column(String(20))
    url = Column(String(2048), nullable=False)
    # Link de afiliado (Awin/Travelpayouts) para o mesmo destino, quando o vendedor tem
    # programa configurado; o `/go` prefere este. Montado pelo Trivio ou devolvido pela API
    # da rede, sempre validado (app/services/affiliates.py).
    affiliate_url = Column(String(2048))
    affiliate_network = Column(String(20))                        # 'awin', 'travelpayouts' ou nulo
    created_at = Column(DateTime, nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False, index=True)


class OutboundClick(Base):
    """Um clique em "Ir para o site" do vendedor.

    LGPD: sem dados pessoais. Nada de IP, user agent, cookie ou identificador do usuário;
    só o vendedor, a rota, o preço que estava na tela e o horário.
    """
    __tablename__ = "outbound_clicks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    link_id = Column(String(32), ForeignKey("seller_links.id", ondelete="SET NULL"), index=True)
    seller_name = Column(String(120), nullable=False)
    seller_type = Column(String(20), nullable=False)
    origin = Column(String(10))
    destination = Column(String(10))
    travel_date = Column(String(10))
    displayed_price = Column(Float)
    currency = Column(String(3))
    affiliate_network = Column(String(20))                        # rede usada na saída, se houve
    clicked_at = Column(DateTime, nullable=False, index=True)


class BusSchedule(Base):
    """Horário de partida de uma linha interestadual de ônibus (ANTT, dados abertos, CC-BY).

    Fonte: conjunto "Horários" (SIGMA) do portal de dados abertos da ANTT. Cada linha da
    tabela é uma partida no sentido da viagem (`route_key` = 'ORIGEM-UF|DESTINO-UF'),
    com a classe de serviço e os dias da semana e meses em que opera. Só cobre linhas
    interestaduais e internacionais; não traz duração nem preço.
    """
    __tablename__ = "bus_schedules"

    id = Column(Integer, primary_key=True, autoincrement=True)
    route_key = Column(String(160), nullable=False, index=True)
    origin_city = Column(String(120), nullable=False)
    origin_state = Column(String(2), nullable=False)
    destination_city = Column(String(120), nullable=False)
    destination_state = Column(String(2), nullable=False)

    company_name = Column(String(150), nullable=False)
    company_cnpj = Column(String(20))
    line_prefix = Column(String(20), nullable=False)
    service_class = Column(String(30), nullable=False, index=True)

    departure_time = Column(String(5), nullable=False)   # 'HH:MM', hora local da origem
    weekdays = Column(String(7), nullable=False)         # seg..dom, '1' = opera
    months = Column(String(12), nullable=False)          # jan..dez, '1' = opera

    source_period = Column(String(7), nullable=False, index=True)   # 'AAAA-MM' do arquivo
    # Feed de origem: NULL = ANTT (interestadual); 'artesp', ... = GTFS (app/collectors/gtfs/feeds.py)
    feed = Column(String(40), nullable=True)
    imported_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    # Unicidade (uq_bus_schedule_feed, abaixo da classe) inclui o feed: a mesma partida pode
    # vir da ANTT e de um feed GTFS no mesmo período. COALESCE porque o feed da ANTT é NULL e,
    # em SQL, NULLs nunca colidem: sem ele, duas linhas da ANTT iguais passariam.

    def __repr__(self) -> str:
        return (
            f"<BusSchedule({self.route_key} {self.departure_time} {self.service_class} "
            f"{self.company_name} {self.line_prefix})>"
        )


BUS_SCHEDULE_UNIQUE_INDEX = Index(
    "uq_bus_schedule_feed",
    BusSchedule.route_key,
    BusSchedule.line_prefix,
    BusSchedule.service_class,
    BusSchedule.departure_time,
    BusSchedule.source_period,
    func.coalesce(BusSchedule.feed, ""),
    unique=True,
)


class GtfsRouteFare(Base):
    """Tarifa de uma linha de um feed GTFS (tarifa regulada/cadastrada, não preço de venda)."""
    __tablename__ = "gtfs_route_fares"

    id = Column(Integer, primary_key=True, autoincrement=True)
    feed = Column(String(40), nullable=False, index=True)
    source_period = Column(String(7), nullable=False, index=True)
    route_id = Column(String(40), nullable=False)
    route_name = Column(String(255), nullable=False)
    route_key = Column(String(160), nullable=False, index=True)
    price_brl = Column(Float, nullable=False)
    currency = Column(String(3), nullable=False, default="BRL")
    imported_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        UniqueConstraint("feed", "source_period", "route_id", name="uq_gtfs_route_fare"),
    )

    def __repr__(self) -> str:
        return f"<GtfsRouteFare({self.feed} {self.route_key} R$ {self.price_brl})>"
