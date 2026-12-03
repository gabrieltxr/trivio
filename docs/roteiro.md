# Roteiro do Trivio

Atualizado em dezembro de 2026. O roteiro inicial (novembro de 2026) está arquivado em
[`historico/roteiro_trivio.md`](historico/roteiro_trivio.md); este documento descreve o estado real
do código e o que vem a seguir.

## Fase atual: pré-lançamento

O protótipo funciona de ponta a ponta, mas roda só localmente (SQLite, sem deploy público).

| Área | Situação |
|---|---|
| Busca intermodal | Pronta: WebSocket `/ws/search`, hubs por cidade, resolução de origem e destino |
| Aéreo | Preço ao vivo pelo Ignav, com cache, controle de saldo e selo de preço ao vivo |
| Ônibus | Estimativa (projeção da série ANTT ou tarifa GTFS), marcada como tal na interface |
| Inteligência | Trivio Score, Termômetro de Preço (régua ANAC e ANTT), Hacker Fares e Virtual Interlining |
| Metabuscador | Fase 1 pronta (vendedores e saída pelo `/go/{id}`); fase 2 pronta no código (links de afiliado), aguardando aprovação nos programas |
| Cobertura | 10 hubs e 23 terminais na base local |

## Pronto

- **Fundação:** modelos, importadores de dados abertos (ANTT, ANAC, GTFS) e política de coleta
  (`robots.txt`, agente identificado, sem contorno de bloqueio).
- **Motores:** Trivio Score, Termômetro de Preço, avaliador de prós e contras, Hacker Fares e
  conexões ônibus + avião. Fórmulas em [`algoritmos.md`](algoritmos.md).
- **Aéreo ao vivo (Ignav):** cache de consultas, saldo com margem de segurança, coalescência,
  proteção contra entradas inválidas e limite por IP.
- **Selos de origem do preço:** "Preço ao vivo" com a idade da consulta, e selos de estimativa
  para ônibus e conexões.
- **Metabuscador, fase 1:** `GET /api/v1/air/sellers` sob demanda, painel "Ver vendedores" no card,
  `GET /go/{id}` com redirecionamento só para URLs do provedor e registro de cliques sem dados
  pessoais. Detalhes no [README](../README.md#metabuscador-vendedores-e-saída-para-o-site).
- **Metabuscador, fase 2 (código):** links de afiliado pela Awin (montados pelo Trivio) e pelo
  Travelpayouts (API de links de parceiro), ligados por configuração. A comissão não muda a ordem
  dos vendedores, os parceiros aparecem marcados e o painel avisa sobre a comissão.

## Próximos passos

### Metabuscador

- **Fase 2, ativação:** entrar nos programas de afiliados dos vendedores e preencher os ids no
  `.env`. Até lá, a saída usa o link do provedor.
- **Hacker Fare pelo `/go`:** o card de Hacker Fare ainda abre o link de compra direto, sem
  registrar o clique.
- **Fase 3, comissão:** relatório de cliques por vendedor e conciliação com os programas de
  afiliados.

### Fontes de preço

- **Aéreo:** avaliar uma API de metabuscador com programa de afiliados como segunda fonte de preço
  ao vivo e de vendedores, ao lado do Ignav. O Score já é independente do provedor (todas as
  fontes entregam `StandardizedQuote`), então uma fonte nova é um coletor novo.
- **Ônibus ao vivo:** depende de um distribuidor autorizado. A avaliação técnica das opções está
  em [`fontes-rodoviarias.md`](fontes-rodoviarias.md).
- **Sem raspagem:** fontes que proíbem coleta automatizada ficam de fora, inclusive por meio de
  intermediários que vendem dados raspados.

### Dados para o card

- **Contratempos:** histórico de atrasos e cancelamentos por voo e rota, a partir do VRA (Voo
  Regular Ativo), publicado mensalmente pela ANAC como dado aberto.
- **Bagagem:** custo de bagagem por família tarifária, para o preço efetivo deixar de assumir
  bagagem zero no aéreo.
- **Calendário de datas mais baratas:** o Ignav consulta até 31 datas numa request; dá para mostrar
  os dias mais baratos em volta da data pesquisada.

### Lançamento

- Deploy da API e do frontend, com PostgreSQL e domínio próprio (`ENVIRONMENT=production`,
  `CORS_ORIGINS`, `PUBLIC_API_BASE_URL`).
- Trocar o controle de saldo do Ignav (pensado para a cota grátis) por um teto de gasto mensal.
- Medir buscas, aberturas do painel de vendedores e cliques de saída para dimensionar custo e
  receita.
