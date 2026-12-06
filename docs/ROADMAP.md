# Roadmap do Simulador

## Situação atual (atualizado em 06/12/2026)

**Papel:** alimentar o Macuxi ERP com a massa de uma autopeças simulada e validar o contrato completo da **API REST Central (`/v1`)** (ADR 0027), para demonstrações e testes ponta a ponta do ERP e do FDV. Não é produto de cliente.

**Em uso:** **`v1.0.13`** — alinhada 100% ao contrato REST v1 do **Macuxi ERP `v0.3.58`** (**93 endpoints em 47 caminhos**), mantendo compatibilidade com o modo legado `/v1/entrada`.

## Marcos entregues

| Versão | Conteúdo | Situação |
|---|---|---|
| `v1.0.5` | Massa de autopeças simulada (catálogo da base BAP) e envio em lote (`/v1/entrada`) | Entregue |
| `v1.0.6` – `v1.0.11` | Migração para API REST Central `/v1`, mão dupla (pedidos, pré-cadastros, NF-e somente leitura, títulos), aba Endpoints, filtro por data e exportação TXT no Histórico, pré-condições esperadas | Entregue |
| `v1.0.12` | Frente B: 3 endereços IBGE no cliente, Caixa Master embutida no produto, preços por unidade (`UN` + `CX`), 91 endpoints / 46 caminhos | Entregue |
| `v1.0.13` | Alinhamento ao Macuxi ERP `v0.3.58`: **93 endpoints / 47 caminhos** (`POST /v1/pedidos/{id}/retorno` e `POST /v1/pedidos/simular-impostos`), novos limites (`160`/`200`/`80`), campos aditivos Fases 1–3 + Benchmark Mercos (`valor_minimo_cents`, `desconto_maximo_pct`, `etiquetas`, `similares`, `previsao_chegada_em`, `oc_numero`, `oc_quantidade_escala4`, `minimo_cif_cents`, `minimo_faturamento_cents`, `modalidade_frete_padrao`, `credito_disponivel_cents`, `credito_devolucao_cents`, `inscricao_suframa`, `restringir_categorias`, `categorias_liberadas`) e filtros de `GET /v1/notas-fiscais` (`incluir_itens`, `dias`, `emitida_desde`) | Entregue |

## Continuidade

- **Manutenção contínua:** acompanhar sempre evoluções aditivas do contrato REST v1 (`packages/platform-sdk/openapi/v1.openapi.json`) do Macuxi ERP sem quebrar retrocompatibilidade com bancos SQLite e CSVs existentes.
- **Fim do projeto:** o ERP deixa de depender do Simulador para testes quando houver dado real de cliente em piloto.
- **Pré-requisitos do uso real:** nenhum; o Simulador só roda em demonstração e teste, e acompanha o contrato REST `/v1` do ERP.
- **Fora do plano (backlog):** o backlog fica no [Macuxi ERP](https://github.com/aloirr/macuxierp/blob/main/docs/backlog.md).
