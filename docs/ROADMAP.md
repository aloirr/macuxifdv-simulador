# Roadmap do Simulador

## Plano até o fim (revisto em 30/11/2026)
> Revisão RM1 (Alexandre, 30/11/2026, ~15h10: "RM1 sim"). Previsões marcadas como **[estimativa do gerente, 30/11]**. Este repositório não tem `.coord/donos.json`; o roadmap foi criado pelo gerente-projetos, a pedido do Alexandre.

**Papel:** alimentar o Macuxi ERP com a massa de uma autopeças simulada, para os testes do ERP e do FDV. Não é produto de cliente.

**Em uso:** v1.0.5 (catálogo da base BAP).

| Marco | Conteúdo | Previsão | Dependência |
|---|---|---|---|
| T-0148 (registrada no ERP; antes T-0057) | Próxima tarefa do Simulador | sem data **[estimativa do gerente, 30/11]** | fila do ERP; prioridade é ERP/FDV |

Sem marcos datados.

**Fim do projeto:** o ERP deixa de depender do Simulador para os testes, quando houver dado real de cliente (piloto real do ERP).

**Pré-requisitos do uso real:** nenhum; o Simulador só roda em demonstração e teste, e o contrato `/v1/entrada` acompanha o do ERP.

**Fora do plano (backlog):** o backlog fica no [Macuxi ERP](https://github.com/aloirr/macuxierp/blob/main/docs/backlog.md).
