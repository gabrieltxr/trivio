# Trivio — Travel Intelligence & Intermodal Mobility Platform

> **O primeiro comparador de viagens de longa distância do Brasil que coloca Avião e Ônibus na mesma régua.**  
> Cálculo de Custo Efetivo Real de porta a porta, **Trivio Score** (Índice de Agonia com bônus de sono produtivo no leito noturno), **Hacker Fares**, **Virtual Interlining** e streaming em tempo real via WebSockets.

---

## 🎯 Visão Geral do Produto

O mercado brasileiro de mobilidade de passageiros sofre com assimetria de informações e custos ocultos:
- Uma passagem aérea de **R$ 200** frequentemente ultrapassa **R$ 550** ao somar taxas de embarque, franquia de bagagem de 23kg e transporte urbano até aeroportos distantes (ex: Viracopos ou Guarulhos).
- Voos com conexões curtas geram alto risco de perda e estresse desnecessário.
- Por outro lado, um ônibus **Leito Cama Noturno** permite dormir com conforto pleno, economizar uma diária de hotel e chegar ao centro da cidade no início da manhã.

O **Trivio** resolve essa assimetria através de um pipeline algorítmico avançado:
1. **Custo Efetivo Real Porta a Porta:** Desagrega e recalcula taxas ANAC/ANTT, estimativas de bagagem e deslocamentos urbanos.
2. **Trivio Score (Agony Index):** Métrica proprietária que quantifica tempo, custo, cansaço físico e conveniência horária.
3. **Termômetro de Preços (Polars Engine):** Identificação instantânea de tarifas (*LOW*, *MEDIUM*, *HIGH*) baseadas em quartis estatísticos (P25/P50/P75).
4. **Virtual Interlining & Conexões Híbridas:** Combinação de trechos que viabiliza rotas combinadas (ônibus regional + voo de capital) com garantia de tempo mínimo de conexão (MCT).
5. **Hacker Fares:** Geração automática de opções desdobradas (ex: ida de avião e volta de leito noturno), desbloqueando economias de até 60%.

As fórmulas e os limiares de cada etapa estão em [`docs/algoritmos.md`](docs/algoritmos.md).

> **Fase atual: pré-lançamento.** O protótipo roda localmente, com voos ao vivo e ônibus estimado.
> O que está pronto e os próximos passos estão em [`docs/roteiro.md`](docs/roteiro.md).

---

## 🏗️ Arquitetura do Sistema

```mermaid
flowchart TD
    subgraph Frontend["Frontend (Next.js 16 App Router)"]
        UI["Interface White Clean
(Tailwind CSS + Lucide)"]
        WSClient["useSearchWebSocket
(Hook Reativo)"]
    end

    subgraph API["Backend API (FastAPI)"]
        WS["WebSocket /ws/search
(orquestra a busca)"]
        REST["REST API v1
(autocomplete, hubs, catchment,
aéreo, vendedores, projeção rodoviária)"]
        Go["/go/{id}
(saída para o vendedor,
clique sem dados pessoais)"]
        Resolver["Entity Resolver
(HUB:código, terminal ou nome)"]
    end

    subgraph Sources["Fontes por modal"]
        Road["Ônibus estimado
(projeção ANTT ou GTFS, sem custo)"]
        Air["AirQuoteService
(cache, orçamento, coalescência)"]
        Ignav["Ignav API
(aéreo ao vivo, request paga)"]
    end

    subgraph Engines["Pipeline de inteligência"]
        Pipeline["Quote Pipeline + Deduplicator
(transfer urbano, porta a porta, SHA-256)"]
        Evaluator["Route Evaluator
(Prós, Contras & Contratempos)"]
        Thermometer["Price Thermometer
(régua ANAC / ANTT, Polars)"]
        Scorer["Trivio Scorer
(Índice de Agonia & Hacker Fares)"]
        Interliner["Virtual Interlining
(ônibus até o hub + voo do hub)"]
        Reference["Referência histórica ANTT
(faixa de preço, fora do ranking)"]
    end

    subgraph Storage["Banco (SQLite / PostgreSQL, SQLAlchemy 2.0)"]
        DB[("Hubs e terminais · séries ANTT/ANAC
horários ANTT/GTFS · cache de consultas
links de vendedores · cliques de saída")]
    end

    Importers["scripts/import_*.py
(dados abertos ANTT, ANAC e GTFS)"] --> DB
    UI --> WSClient
    UI --> REST
    UI -->|Ir para o site| Go
    Go --> DB
    WSClient <-->|Streaming em tempo real| WS
    WS --> Resolver
    WS --> Road
    WS --> Air
    Air --> Ignav
    Road --> DB
    Air --> DB
    Road & Air --> Pipeline
    Pipeline --> Evaluator --> Thermometer --> Scorer
    Scorer --> WS
    Road & Air --> Interliner --> WS
    WS --> Reference --> DB
```

A ClickBus (`app/collectors/road/clickbus.py`) continua no código, mas está desligada
(`ROAD_OFFERS_ENABLED = False`) até a liberação da API B2B. Ver *Estado atual dos provedores*.

---

## 🛠️ Stack Tecnológica

### Backend (Python 3.13)
- **Framework Web:** FastAPI (com ciclo de vida assíncrono via `lifespan` e suporte a WebSockets).
- **ORM & Banco de Dados:** SQLAlchemy 2.0 (sessões síncronas), compatível com SQLite e PostgreSQL.
- **Engenharia de Dados:** Polars (cálculo vetorial ultrarrápido de quartis estatísticos de preços).
- **Geolocalização:** Geopy (distâncias geodésicas e raios de abrangência regional).
- **Resolução de Entidades:** RapidFuzz (busca aproximada de cidades e terminais pelo nome).
- **Resiliência de Rede:** HTTPX + Tenacity (exponential backoff com jitter e isolamento bulkhead).
- **Conformidade de Coleta:** Protego (robots.txt pela spec do Google), agente identificado e respeito a `Crawl-delay` / `Retry-After`.
- **Qualidade & Testes:** Pytest, Pytest-Asyncio.

### Frontend (Node.js 20.9+ / Next.js 16)
- **Arquitetura:** Next.js 16 (App Router, Turbopack) com React 19.
- **Linguagem:** TypeScript com tipagem estrita de contratos de API e WebSockets.
- **Estilização:** Tailwind CSS (tema corporativo *White Clean* com esquema oficial de cores da marca).
- **Ícones & UI:** Lucide React.

---

## 🤝 Política de Coleta de Dados

O Trivio só obtém preços de fontes que autorizam o acesso. Toda requisição a sites de
terceiros passa por [`app/collectors/compliance.py`](app/collectors/compliance.py), que garante:

| Princípio | Como é aplicado |
|---|---|
| **Identificação honesta** | `User-Agent: TrivioBot/1.0 (+url; contato)`. Nunca imitamos um navegador. |
| **Autorização** | O `robots.txt` de cada host é verificado antes da requisição, com `protego`. Não há chave de configuração que desligue essa checagem. |
| **Ritmo educado** | Respeita `Crawl-delay`, intervalo mínimo por host e `Retry-After` (HTTP 429). |
| **Obediência a recusas** | HTTP 401/403 encerra a coleta. Sem retentativa, sem navegador headless, sem contorno. |

> ⚠️ **Não use `urllib.robotparser`.** A implementação da stdlib aplica a *primeira* regra que
> casa, então um `Allow: /` no topo do arquivo anula todos os `Disallow` seguintes — ela chega a
> liberar `/login` e `/checkout/`. A spec do Google usa a regra *mais específica*, que é o que o
> `protego` implementa.

Se um provedor recusa acesso automatizado, o desbloqueio é **comercial** (API oficial ou programa
de parceiros), nunca técnico.

### Estado atual dos provedores

| Provedor | Modal | Situação |
|---|---|---|
| **Ignav** | Aéreo (preço ao vivo) | ✅ API contratada, com chave (`IGNAV_API_KEY`) e cobrança por request. Não é raspagem. Ver *Preços aéreos ao vivo*. |
| **ANAC** (microdados de tarifas) | Aéreo (régua do Termômetro) | ✅ Dados abertos oficiais, sem chave. Ver *Régua aérea*. |
| **ANTT (dados abertos)** | Rodoviário | ✅ Público e sem chave. Tarifas **históricas reais** sob CC-BY (a API CKAN é proibida pelo `robots.txt`; usamos os caminhos permitidos). |
| **ClickBus** | Rodoviário | ⛔ Sem autorização. O `robots.txt` proíbe as páginas de resultado (`Disallow: /*?departureDate=`) e o WAF responde 403 ao endpoint interno. Depende da API B2B de parceiros. |

> **Regra para APIs contratadas.** Provedores como o Ignav são acessados com chave e contrato. O
> cliente identificado de APIs não consulta `robots.txt`, porque o acesso já é autorizado pelo
> contrato. Isso não vale para sites: raspagem continua passando pelo `CompliantHTTPClient`.

### Preços aéreos ao vivo (Ignav)

A busca aérea consulta a [Ignav Flight Prices API](https://ignav.com/docs) em BRL (`IGNAV_MARKET=BR`)
e devolve voos só de ida, de LATAM, GOL e Azul, com `observed_at` e o status do preço
(`verified` ou `unverified`).

Toda request ao Ignav é paga. Por isso, qualquer consulta passa pelo `AirQuoteService`
([`app/services/air_quotes.py`](app/services/air_quotes.py)), nesta ordem:

1. **Cache de consultas** (tabela `provider_queries`): consultas iguais válidas por até 2 h, ou
   30 min para voos próximos, respondem sem nova request. Consultas vazias também são guardadas.
2. **Saldo de requests** (`AIR_REQUESTS_REMAINING`, lido no painel do Ignav em
   `AIR_REQUESTS_REMAINING_AS_OF`): o Trivio desconta as requests cobradas desde a leitura e, ao chegar
   em `AIR_REQUESTS_SAFETY_MARGIN` (padrão 20), para de consultar e a interface recebe um
   `PROVIDER_ERROR` com `reason: "budget_exhausted"`. O plano gratuito do Ignav tem 1.000 requests
   únicas, que não renovam por mês.
3. **Coalescência:** buscas idênticas simultâneas dividem uma única request.
4. **Coletor** (`app/collectors/air/ignav.py`): uma chamada = uma request paga.

Motivos de falha informados ao frontend, em vez de uma lista vazia com aparência de sucesso:

| `reason` | Quando |
|---|---|
| `not_configured` | `IGNAV_API_KEY` ausente |
| `disabled` | `AIR_REQUESTS_REMAINING=0` |
| `budget_exhausted` | Saldo estimado na margem de segurança (`AIR_REQUESTS_REMAINING` menos o cobrado desde a leitura) |
| `billing_required` | Ignav respondeu HTTP 402: conta sem crédito ou sem cartão cadastrado. Não há retry; regularize no painel do Ignav |
| `spend_limit_reached` | Ignav respondeu HTTP 429: teto de gasto mensal da própria conta Ignav atingido |
| `provider_error` | Outro erro do provedor (timeout, 503, etc.) |

**Custo.** O Ignav oferece 1.000 requests grátis, uma única vez. Depois disso, cada 1.000
requests bem-sucedidas custam US$ 2, cobrados por mês. Um cartão de crédito precisa estar
cadastrado na conta para que as requests continuem. Sem ele, a API responde HTTP 402.

**Quantas requests cada busca gasta.** Uma consulta cobre um sentido, então a busca de ida e volta
gasta **2 requests** (uma para a ida e uma para a volta). Uma busca só de ida gasta 1. Buscas
repetidas na mesma janela de cache não gastam nada. Abrir a lista de vendedores de um voo custa
1 request, também guardada em cache.
Com o teto padrão de 800 por mês, cabem cerca de 400 buscas de ida e volta novas.

**Preço e taxas.** O Ignav devolve o total do bilhete, com taxas. A régua da ANAC mede só a tarifa,
então o Trivio separa uma taxa de embarque estimada (`DEFAULT_DOMESTIC_BOARDING_FEE_BRL`, padrão
R$ 40) para comparar. Os valores por aeroporto ficam em
[`boarding_fees.py`](app/collectors/air/boarding_fees.py) e ainda não estão preenchidos.

**Vendedores e link de compra.** A busca não traz links. Eles são consultados só quando o usuário
abre a lista de vendedores do voo. Ver *Metabuscador: vendedores e saída para o site*.

**Histórico.** Cotações ao vivo não são gravadas no histórico permanente (`FareQuote`) por padrão,
porque os termos de uso do provedor ainda não foram conferidos. Isso é controlado por
`AIR_PERSIST_LIVE_QUOTES`.

**Consumo.** `GET /api/v1/air/usage` mostra o saldo estimado: o valor lido no painel menos as requests
cobradas desde então, contadas pelo próprio Trivio. Cada banco conta só as próprias requests; o saldo
oficial é o do painel do Ignav, e vale atualizar `AIR_REQUESTS_REMAINING` ao conferi-lo.

**Proteção do saldo.** Nenhuma entrada inválida vira request paga: a busca recusa data de ida no
passado ou além de `SEARCH_MAX_DAYS_AHEAD`, volta antes da ida e valor da hora ou raio fora da faixa
(`SEARCH_ERROR` com `reason: "invalid_params"`). Cada IP tem um limite de buscas e de links de compra
por hora (`reason: "rate_limited"` na busca, HTTP 429 no link) e um limite de requests ao vivo do Ignav
por hora (`AIR_LIVE_REQUESTS_PER_CLIENT_PER_HOUR`), que soma busca, conexões, vendedores e link, porque
uma busca com conexões gasta várias requests (`reason: "client_rate_limited"`). Acima de tudo isso há
tetos globais contados no banco, que valem entre reinícios: `AIR_DAILY_REQUEST_CAP` nas últimas 24 horas
e `AIR_MONTHLY_REQUEST_CAP` no mês (`reason: "daily_cap"` / `"monthly_cap"`).

O WebSocket só aceita conexões vindas das origens de `CORS_ORIGINS`, para que outro site não dispare
buscas pelo navegador de quem o visita. Em desenvolvimento, clientes sem `Origin`, como a CLI, passam;
com `ENVIRONMENT=production`, o `Origin` é obrigatório.

**Em produção:** atrás do proxy da plataforma de hospedagem, defina `TRUSTED_PROXY_HOPS=1`; sem isso,
todos os usuários chegam com o IP do proxy e dividem o mesmo limite. Não use
`--forwarded-allow-ips="*"` no uvicorn, que aceitaria um `X-Forwarded-For` forjado pelo cliente. Os
limites por IP ficam em memória: rode **uma única instância com um único worker** (com mais, cada uma
conta o seu, e reiniciar zera a contagem; os tetos globais continuam valendo).

**Virtual Interlining.** O voo do hub só é consultado depois que o trecho de ônibus até o hub
trouxe resultado. Assim, não se paga por uma rota híbrida que não se forma.

### Metabuscador: vendedores e saída para o site

O Trivio não vende passagens. Cada card de voo tem o botão **"Ver vendedores"**, que lista quem
vende aquele voo (a companhia e as agências), com preço, selo de preço ao vivo e o botão
**"Ir para o site"**. A compra é feita no site do vendedor.

- **`GET /api/v1/air/sellers`** consulta os *booking links* do Ignav com `allow_third_party: true`.
  É chamado só quando o painel abre, não na busca. Custa 1 request, fica em cache por 30 min e
  respeita o saldo, a coalescência e o mesmo limite por IP do link de compra.
- **Ordem da lista:** preço confirmado primeiro, depois o menor preço, o voo exato antes da página
  de busca do vendedor e a companhia antes das agências.
- **A URL do vendedor nunca sai da API.** Cada link recebe um id aleatório (tabela `seller_links`,
  válido por 24 h), e o navegador só vê `/go/{id}`.
- **`GET /go/{id}`** registra o clique e redireciona (302) para a URL que veio do provedor. Não
  aceita URL em nenhum parâmetro, então não serve de redirecionamento aberto. Id desconhecido
  responde 404; link vencido, 410.
- **Cliques sem dados pessoais (LGPD):** a tabela `outbound_clicks` guarda vendedor, rota, preço
  exibido, rede de afiliado usada e horário. Não guarda IP, navegador nem cookie.
- **Links de afiliado** ([`app/services/affiliates.py`](app/services/affiliates.py)): quando o
  vendedor tem programa configurado, o `/go` sai pela rede de afiliados, e o clique fica atribuído
  ao Trivio em vez do Google.
  - **Awin:** o link é montado no formato documentado
    (`awin1.com/cread.php?awinmid=…&awinaffid=…&clickref=…&ued=…`), por domínio do vendedor
    (`AWIN_ADVERTISERS`).
  - **Travelpayouts:** o link vem da
    [API de links de parceiro](https://support.travelpayouts.com/hc/en-us/articles/25289759198226-API-for-Travelpayouts-partner-links)
    (até 10 por request), só para os domínios de `TRAVELPAYOUTS_BRAND_DOMAINS`, e só é aceito se
    apontar para `TRAVELPAYOUTS_LINK_DOMAINS`.
  - O destino continua sendo a página do vendedor que veio do provedor, sem `gclid` e `utm_*`.
    O id do `/go` vai como `clickref`/`sub_id`, para conciliar cliques e comissões.
  - A comissão **não muda a ordem** dos vendedores. Os parceiros aparecem marcados, e o painel
    avisa que o Trivio pode receber comissão. Se a rede falhar, fica o link original.
  - Sem configuração, nada muda. Cada vendedor só entra depois de aprovado no programa dele.

`GET /api/v1/air/booking-link` continua disponível e reaproveita a mesma consulta, preferindo a
companhia aérea quando ela oferece o voo exato. O card de Hacker Fare ainda usa esse link direto,
sem passar pelo `/go`, então esse clique não é registrado.

### Régua aérea (ANAC)

O Termômetro de Preço classifica voos com as **tarifas domésticas efetivamente vendidas**,
publicadas pela ANAC desde 2002 (Resolução ANAC nº 437/2017). Os microdados vêm de
`sas.anac.gov.br/sas/tarifadomestica/`, com cerca de um mês de defasagem.

```bash
# Ver os meses publicados
python scripts/import_anac_fares.py --list

# Importar os 12 meses mais recentes (janela usada pelo Termômetro)
python scripts/import_anac_fares.py --months 12
```

Cada rota é aeroporto a aeroporto (ex.: `SBSP→SBRJ`), com a média ponderada e os percentis
P10 a P90 ponderados por assento, guardados por mês de venda. A régua combina os 12 meses mais
recentes e exige pelo menos **3 meses** e **300 assentos** na janela.

Os microdados não separam compras com muita e com pouca antecedência, e o mês é o da venda,
não o do voo. Por isso, a régua mostra se a tarifa é cara ou barata para a rota, mas não prevê
o preço de uma data específica.

> A régua compara só a **tarifa base**, porque o valor da ANAC não inclui taxa de embarque nem
> bagagem. O Termômetro ignora taxas e franquias ao classificar uma cotação aérea.

### Tarifas históricas reais (ANTT / Monitriip)

O [Portal de Dados Abertos da ANTT](https://dados.antt.gov.br) publica, sob licença Creative
Commons Attribution, os **bilhetes efetivamente comercializados** no transporte rodoviário
interestadual e internacional (conjunto `monitriip-bilhetes-de-passagem`, um CSV por mês desde
2019, atualizado mensalmente).

O portal roda CKAN e teria uma Action API em `/api/`, mas o `robots.txt` dele a proíbe
(`Disallow: /api/`). Então a descoberta dos arquivos é feita pela **página pública do conjunto**
e o download pelas **URLs de recurso**, ambas permitidas. O `Crawl-Delay: 10` do portal é
respeitado, o que deixa a importação propositalmente lenta.

O Trivio usa essa série para alimentar o **Termômetro de Preço** com percentis reais por
corredor, em vez de depender de um histórico próprio que leva meses para acumular:

```bash
# Ver os arquivos mensais publicados
python scripts/import_antt_fares.py --list

# Conferir o cabeçalho real antes de importar (o esquema da ANTT já mudou entre safras)
python scripts/import_antt_fares.py --inspect venda_passagem_09_2024.csv

# Baixar e importar os 3 meses mais recentes
python scripts/import_antt_fares.py --months 3
```

Os bilhetes individuais **não** são persistidos. O importador grava uma série mensal por rota,
classe e mês de viagem (tabela `route_monthly_fares`), com o preço médio ponderado pela quantidade
de bilhetes. Só a **tarifa normal** entra: gratuidades e descontos de grupo ficam de fora.

O Termômetro calcula os percentis sobre os **meses de viagem** da rota, e só classifica quando há
pelo menos **6 meses** (`MIN_OFFICIAL_MONTHS`). Abaixo disso, recorre ao histórico coletado pelo
próprio Trivio ou mostra `INSUFFICIENT_DATA`. Um arquivo mensal sozinho quase não cobre rota
nenhuma: a cobertura cresce com cada mês importado.

> A comparação usa o **preço do bilhete** (tarifa + taxas), não o custo efetivo porta a porta:
> a ANTT mede a passagem, então somar transfer urbano classificaria toda cotação como cara.

**Limite:** a ANTT cobre o histórico, não a disponibilidade. Preço comprável em tempo real
continua dependendo de acordo com um distribuidor.

### Ônibus na busca: estimativas, não ofertas

Sem distribuidor autorizado, o ônibus da busca é sempre uma **estimativa** montada a partir do banco:

1. **Projeção ANTT** (`app/services/road_quotes.py`): preço médio pago na rota e classe, projetado
   para o mês da viagem, com horários da grade da ANTT quando importada.
2. **GTFS** (`app/services/gtfs_road_quotes.py`): quando a rota não tem série da ANTT, usa o horário
   e a tarifa cadastrada da linha no feed (tarifa regulada, não o preço de venda).
3. **Sem nenhum dos dois:** a busca não inventa preço. A interface recebe um `PROVIDER_ERROR` com
   `reason: "no_antt_data"`.

Essas cotações e as conexões ônibus + avião vêm marcadas como estimativa (`is_simulated`), aparecem
na interface com o selo *"Estimativa ANTT"* ou *"Estimativa"*, não têm link de compra e **nunca são
gravadas no banco**, para não contaminar o histórico do Termômetro de Preço.

---

## 📁 Estrutura de Diretórios

```
trivio/
├── app/
│   ├── analyzers/              # Motores de Inteligência do Trivio
│   │   ├── interliner.py       # Virtual Interlining (ônibus + voo)
│   │   ├── price_thermometer.py# Termômetro de preços com Polars (régua ANAC / ANTT)
│   │   ├── road_fare_projection.py # Projeção da tarifa rodoviária para o mês da viagem
│   │   ├── road_reference.py   # Faixa histórica de preço por rota e classe (fora do ranking)
│   │   ├── route_evaluator.py  # Avaliador de prós, contras e contratempos
│   │   └── trivio_scorer.py    # Algoritmo do Trivio Score e Hacker Fares
│   ├── api/                    # Camada de Apresentação e Comunicação
│   │   ├── main.py             # Instância do FastAPI, Lifespan e CORS
│   │   ├── routes.py           # REST: hubs, terminais, autocomplete, catchment, aéreo, projeção
│   │   ├── schemas.py          # Schemas de validação Pydantic v2
│   │   └── websocket.py        # Orquestrador de streaming em tempo real (/ws/search)
│   ├── cache/                  # Camada de Cache Inteligente
│   │   ├── deduplicator.py     # Deduplicação cross-broker e assinaturas SHA-256
│   │   └── ttl_policy.py       # Política dinâmica de TTL conforme antecedência
│   ├── collectors/             # Coletores e importadores de dados
│   │   ├── base.py             # Classe abstrata, retries e modelo StandardizedQuote
│   │   ├── compliance.py       # robots.txt, User-Agent identificado, ritmo e recusas
│   │   ├── air/
│   │   │   ├── ignav.py        # Coletor aéreo ao vivo (Ignav): cliente HTTP e parser
│   │   │   ├── carriers.py     # Nomes canônicos das companhias (LATAM, GOL, Azul...)
│   │   │   └── boarding_fees.py# Taxa de embarque estimada por aeroporto de origem
│   │   ├── anac/               # Microdados de tarifas aéreas da ANAC (régua)
│   │   │   ├── portal.py       # Descoberta e download na listagem da ANAC
│   │   │   ├── airfares.py     # Leitura e agregação por rota e mês (percentis ponderados)
│   │   │   └── airports.py     # De-para IATA <-> ICAO dos aeroportos
│   │   ├── antt/               # Dados abertos da ANTT
│   │   │   ├── portal.py       # Descoberta e download pelos caminhos permitidos
│   │   │   ├── monitriip.py    # Detecção de esquema e agregação de tarifas
│   │   │   ├── monthly.py      # Série mensal por rota, classe e mês de viagem
│   │   │   └── schedules.py    # Grade de horários interestaduais ("Horários - SIGMA")
│   │   ├── gtfs/               # Feeds GTFS de órgãos e operadores
│   │   │   ├── feeds.py        # Fontes conhecidas (ex.: ARTESP)
│   │   │   └── generic.py      # Leitura de horários e tarifas por linha
│   │   └── road/
│   │       ├── clickbus.py     # Coletor ClickBus (desligado até a API B2B)
│   │       └── taxonomy.py     # Normalização de classes (Leito, Semi-Leito, …)
│   ├── geo/                    # Inteligência Geográfica
│   │   ├── catchment.py        # Identificação de aeroportos/rodoviárias vizinhas
│   │   └── entity_resolver.py  # Códigos de hub (HUB:SAO), IATA/terminais e busca por nome
│   ├── services/               # Orquestração do Pipeline de Dados
│   │   ├── air_quotes.py       # Aéreo ao vivo e vendedores: cache de consultas, orçamento e coalescência
│   │   ├── outbound.py         # /go/{id}: resolve o link do vendedor e registra o clique
│   │   ├── affiliates.py       # Links de afiliado (Awin e Travelpayouts) para a saída ao vendedor
│   │   ├── road_quotes.py      # Ônibus estimado pela série da ANTT
│   │   ├── gtfs_road_quotes.py # Ônibus a partir de horários e tarifas GTFS
│   │   └── quote_pipeline.py   # Resolução canônica, transfer urbano, dedup e persistência
│   ├── config.py               # Configurações centralizadas Pydantic Settings
│   ├── database.py             # Sessões do SQLAlchemy 2.0 e migração leve de colunas
│   └── models.py               # Hub, Terminal, FareQuote, RouteMonthlyFare, ProviderQuery, BusSchedule, GtfsRouteFare, SellerLink, OutboundClick
├── frontend/                   # Aplicação Web Next.js 16
│   ├── src/
│   │   ├── app/                # App Router (page.tsx, layout.tsx, globals.css)
│   │   ├── components/         # SearchBar, LocationAutocomplete, QuoteCard, SellersPanel, HackerFareCard, ...
│   │   ├── data/               # Cliente do autocomplete (localidades vêm só da API)
│   │   ├── hooks/              # useSearchWebSocket (streaming reativo)
│   │   └── types/              # Interfaces TypeScript unificadas
│   └── public/                 # Logotipos (logo_clean.png, logo_icon.png)
├── scripts/                    # Seed, importadores e CLI (ver scripts/README.md)
│   ├── init_db.py              # Cria as tabelas e carrega os hubs da semente
│   ├── hub_candidates.py       # Hubs fora da semente (FLN, CNF, BSB), aplicados sob demanda
│   ├── import_antt_fares.py    # Tarifas históricas reais da ANTT (Monitriip)
│   ├── import_antt_schedules.py# Grade de horários interestaduais da ANTT
│   ├── import_anac_fares.py    # Tarifas aéreas domésticas vendidas (régua da ANAC)
│   ├── import_gtfs.py          # Importa um feed GTFS
│   ├── report_hub_coverage.py  # Cobertura de dados rodoviários até os hubs
│   └── test_collector.py       # A busca do site no terminal (mesmo /ws/search, sem gastar Ignav por padrão)
├── tests/                      # Suíte completa de testes automatizados
│   └── fixtures/               # Respostas reais do Ignav (busca e vendedores), com identificadores fictícios
├── .env.example                # Template de configuração de variáveis de ambiente
├── .gitignore                  # Regras de exclusão para Git
├── docs/
│   ├── roteiro.md              # Fase atual, o que está pronto e os próximos passos
│   ├── algoritmos.md           # TTL do cache, Trivio Score, interlining e formato do route_metadata
│   ├── fontes-rodoviarias.md   # Avaliação técnica das fontes de preço de ônibus
│   └── historico/              # Roteiro inicial do projeto (arquivado)
└── requirements.txt            # Dependências Python
```

---

## 🚀 Como Executar Localmente

### Pré-requisitos
- **Python 3.11+** (recomendado Python 3.13)
- **Node.js 20.9+** (exigido pelo Next.js 16)
- **Git**

---

### 1. Configuração do Backend (Python)

1. Clone o repositório ou acesse a pasta raiz:
   ```bash
   cd trivio
   ```

2. Crie e ative o ambiente virtual:
   ```bash
   # Windows (PowerShell)
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1

   # Linux / macOS
   python3 -m venv .venv
   source .venv/bin/activate
   ```

3. Instale as dependências:
   ```bash
   pip install -r requirements.txt
   ```

4. Configure as variáveis de ambiente:
   ```bash
   cp .env.example .env
   ```
   No `.env`, vale preencher:
   - `IGNAV_API_KEY` — chave da [Ignav Flight Prices API](https://ignav.com). **Sem ela o aéreo ao vivo
     fica desligado** (`reason: "not_configured"`). Ver *Preços aéreos ao vivo*.
   - `AIR_REQUESTS_REMAINING` / `AIR_REQUESTS_REMAINING_AS_OF` — saldo do painel do Ignav e o momento da
     leitura (UTC); `AIR_REQUESTS_SAFETY_MARGIN` — margem em que o aéreo para (padrão 20). `0` desliga.
   - `AIR_LIVE_CACHE_MAX_SECONDS` — validade máxima do cache de consultas aéreas (padrão 7200).
   - `AIR_PERSIST_LIVE_QUOTES` — `false` por padrão: cotações ao vivo não entram no histórico permanente.
   - `DEFAULT_DOMESTIC_BOARDING_FEE_BRL` — taxa de embarque estimada para separar tarifa e taxa (padrão 40).
   - `PUBLIC_API_BASE_URL` — endereço público da API, usado nos links de compra e nos links `/go/{id}` dos vendedores (padrão `http://localhost:8000`).
   - `AWIN_PUBLISHER_ID` / `AWIN_ADVERTISERS` e `TRAVELPAYOUTS_TOKEN` / `TRAVELPAYOUTS_MARKER` /
     `TRAVELPAYOUTS_TRS` / `TRAVELPAYOUTS_BRAND_DOMAINS` — links de afiliado na saída para o vendedor.
     Vazios, a saída usa o link do provedor. Ver *Metabuscador*.
   - `BOT_INFO_URL` / `BOT_CONTACT_EMAIL` — identificam o robô do Trivio no `User-Agent`
     e dão aos sites um canal de contato. Veja *Política de Coleta de Dados* acima.
   - `DATABASE_URL` — troque para PostgreSQL em produção.
   - `ENVIRONMENT` / `CORS_ORIGINS` — em produção, `ENVIRONMENT=production` e o domínio do frontend em
     `CORS_ORIGINS`. O frontend local (`localhost:3000`) só é aceito em `development`. A mesma lista
     vale para o WebSocket de busca.
   - `DEBUG` — `false` por padrão. Ligado, um erro não tratado devolve o traceback ao cliente.
   - `SEARCH_RATE_LIMIT_PER_HOUR` / `BOOKING_LINK_RATE_LIMIT_PER_HOUR` — buscas e consultas de link de
     compra ou de vendedores por IP por hora (padrão 30; `0` desliga). Atrás de proxy, rode o uvicorn com `--proxy-headers`.
   - `SEARCH_MAX_DAYS_AHEAD` — até quantos dias à frente a data de ida é aceita (padrão 365).

   O `.env.example` traz todas as variáveis com os valores padrão.

5. Inicialize o banco de dados e faça a carga dos hubs nacionais (SP, Rio, Curitiba, etc.):
   ```bash
   python scripts/init_db.py
   ```
   A busca usa esses hubs; os testes não (criam um banco temporário próprio). Para ter a régua
   aérea completa, rode também `python scripts/import_anac_fares.py --months 12`. A ordem completa
   dos scripts está em [`scripts/README.md`](scripts/README.md).

   **Hubs fora da semente.** Os hubs de Florianópolis (FLN), Belo Horizonte (CNF) e Brasília (BSB)
   **não estão** em `scripts/init_db.py`, então não são carregados por padrão e não aparecem na busca
   de uma instalação nova. Eles estão em `scripts/hub_candidates.py` e são aplicados explicitamente:
   ```bash
   python scripts/hub_candidates.py --check   # valida a lista, sem gravar
   python scripts/hub_candidates.py --apply   # grava os que ainda não existem
   ```
   A aplicação é idempotente. Os dados das rodoviárias desses hubs (nomes e coordenadas) são
   aproximações e precisam de confirmação antes de uso em produção.

   **Dados rodoviários.** O ônibus da busca vem de três fontes, todas importadas por script:
   - ANTT, tarifas (projeção sobre a série de vendas): `scripts/import_anac_fares.py` e `scripts/import_antt_fares.py`;
   - ANTT, grade de horários das linhas interestaduais: `python scripts/import_antt_schedules.py --file <CSV "Horários - SIGMA">`;
   - GTFS de um órgão ou operador (horário e tarifa regulada por linha): `python scripts/import_gtfs.py --feed artesp --file <zip>`.
     As fontes conhecidas ficam em `app/collectors/gtfs/feeds.py`.

   Para avaliar quais cidades têm dados até os hubs atuais, rode `python scripts/report_hub_coverage.py --out relatorio.csv`.

6. Inicie o servidor FastAPI:
   ```bash
   uvicorn app.api.main:app --reload --port 8000
   ```
   - Swagger / Documentação Interativa: `http://localhost:8000/docs`
   - Healthcheck: `http://localhost:8000/health`
   - WebSocket de busca: `ws://localhost:8000/ws/search`

   **Códigos de origem e destino.** `HUB:CWB` é a cidade inteira (aeroportos e rodoviárias);
   `CWB` sozinho é só o aeroporto Afonso Pena, porque vários hubs têm o mesmo código do próprio
   aeroporto. Códigos sem terminal homônimo (`SAO`, `RIO`) também resolvem para a cidade. Um código
   que não está cadastrado (ex.: `SSA`) é recusado, em vez de cair numa cidade parecida.

   Para rodar a mesma busca no terminal, sem navegador:
   ```bash
   python scripts/test_collector.py --origin HUB:SAO --dest HUB:RIO --date 2026-12-18
   ```
   Sem `--live-air` o Ignav não é consultado; com ele, cada sentido gasta uma request paga.

---

### 2. Configuração do Frontend (Next.js)

1. Em um novo terminal, entre na pasta do frontend:
   ```bash
   cd frontend
   ```

2. Instale as dependências:
   ```bash
   npm install
   ```

3. Inicie o servidor de desenvolvimento:
   ```bash
   npm run dev
   ```
   - Acesse a plataforma no navegador: `http://localhost:3000`

---

## 🧪 Execução de Testes Automatizados

O projeto conta com cobertura de testes unitários e de integração cobrindo coletores, motores de inteligência, banco de dados, API REST e canais WebSocket.

### Testes do Backend
```bash
pytest tests/ -v
```
*(Todos os testes devem passar com 100% de sucesso. Não é preciso rodar `scripts/init_db.py` antes: a suíte cria um banco SQLite temporário e o semeia sozinha, em `tests/conftest.py`, sem tocar no `trivio_dev.db`.)*

### Verificação e Build do Frontend
```bash
cd frontend
npm run build
```
*(Valida tipagem TypeScript, ESLint e geração estática do App Router sem erros)*

---

## 📜 Licença

Distribuído sob licença comercial proprietária. Todos os direitos reservados à Trivio Travel Intelligence.
