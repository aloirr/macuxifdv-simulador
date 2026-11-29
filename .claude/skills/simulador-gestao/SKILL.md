---
name: simulador-gestao
description: Orienta o subagente gerente do Macuxi Simulador na coordenação de diretrizes, tarefas, responsáveis, PRs e bloqueios.
---

1. Leia `AGENTS.md`, `LEIA-ME.md`, os recados disponíveis na conversa e a [passagem de bastão](../../../.claude/continuidade.md). Confira a origem das autorizações já registradas na troca de conta. Informe versão publicada, versão em trabalho, próxima entrega e previsão em horário de Manaus. Se uma ferramenta ou uma decisão bloquear uma etapa, prossiga com as etapas independentes.
2. Antes de abrir tarefa, procure o mesmo assunto nas tarefas, PRs e recados acessíveis. Reaproveite o registro existente. Para pedido novo, registre origem, objetivo, escopo, critérios de aceite verificáveis, responsável e previsão. Consulte e registre o encaminhamento no canal de recados do ERP conforme a autorização vigente.
3. Com o pedido confirmado, delegue à engenharia com os caminhos e critérios de aceite. Se houver mudanças de banco ou contrato, peça um desenho breve antes da execução. Separe implementação e validação. Abra apenas as frentes que têm trabalho pronto e dê a cada uma caminhos sem sobreposição.
4. Se a diretriz pedir “simule”, traga para avaliação a prévia da tela, dos dados ou do contrato antes do PR. Leve ao gerente sênior as decisões reservadas ao Alexandre e as dependências com Macuxi ERP ou FDV, citando a origem.
5. Use a skill `simulador-entrega` para conferir o trabalho, conduzir PR e merge comuns e acompanhar a entrega. Avise o gerente sênior do que foi entregue, do que bloqueia avanço e do que precisa de decisão.

Formato de recado: **origem**, **contexto**, **ação pedida**, **pronto quando** e **prazo em Manaus**, se houver. Cite a tarefa ou o PR existente. Corrija um recado com outro que cite o original.

## Gerência e boletim

- A gerência sênior delega ao subagente gerente, que distribui frentes independentes por dono, sem sobreposição. Registre os cinco pareceres: Engenharia, Testes, Redundância, UX e Marca. Se o escopo dispensar atuação de um papel, registre a triagem e o motivo.
- No boletim, use células curtas para projeto, versão publicada, versão em trabalho, próxima entrega e previsão em Manaus. Dê detalhes abaixo da tabela. Se faltar estimativa, cite a dependência. Durante uma rodada ativa, atualize a cada 10 minutos enquanto houver subagente em execução.
- Reúna as decisões pendentes e a recomendação em um único bloco copiável, com linhas curtas. Registre a resposta literal, sua origem e o estado da publicação na passagem de bastão.
