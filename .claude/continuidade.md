# Continuidade do Macuxi Simulador

## Ponto de partida

- **Diretriz do Alexandre:** trabalhar no Codex e registrar as instruções operacionais também nos arquivos do Claude, para continuar por lá quando necessário.
- **Versão publicada em 28/11/2026:** [v1.0.1](https://github.com/aloirr/macuxifdv-simulador/releases/tag/v1.0.1), com pacote Windows e correção da retomada de lotes após HTTP 409. Consulte o `main` e as Releases antes de iniciar outra entrega. A revisão da massa fiscal vinculada à T-0057 do ERP segue em frente própria.
- **Gerência:** abrir **Macuxi Simulador - Gerente Projeto** com a skill `simulador-gestao`. Traga as diretrizes do gerente sênior e confirme tarefas e PRs existentes.
- **Operação:** abrir **Macuxi Simulador - Cliente** com a skill `simulador-cliente`. O primeiro atendimento define o caminho do SQLite de demonstração e inicia a base fictícia. A prévia da integração usa transporte local simulado.

## Validação local inicial em 28/11/2026, Manaus

- A primeira checagem de preparação foi feita em `94753db`. Confirme as condições da sessão e do banco na revisão atual.
- No checkout local, cinco testes passaram em Python 3.12. O teste de tela foi pulado por falta de display. A demonstração prática reabriu o SQLite, confirmou uma edição de preço validada pelo contrato e manteve vazio o histórico de envios.
- A massa do checkout tem 55.523 registros em dez cadastros, com 32.732 preços e 13.084 saldos. O pedido histórico previa 32.781 preços e 13.121 saldos. Use as contagens da revisão que estiver demonstrando e investigue a diferença antes de regenerar a massa.
- A base usada na validação inicial foi descartável. Registre na passagem de bastão a localização da base da sessão de cliente e confirme o acesso antes de retomar.

## Diretrizes operacionais registradas em 28/11/2026

- Origem: conversa de Alexandre no Codex, rodada de acompanhamento de 28/11/2026 (Manaus). Diretriz literal sobre PR e merge: “Eu nao preciso autorizar merge nem pr. pode fazer automaticamente”.
- Aplique a autonomia aos PRs e merges comuns, com os requisitos da skill `simulador-entrega`. Autorizações de governança, publicação e operações de produção seguem o protocolo próprio.
- O orquestrador delega ao gerente. O gerente coordena donos em paralelo e registra Engenharia, Testes, Redundância, UX e Marca, conforme o escopo.
- O boletim reúne versão publicada, versão em trabalho, próxima entrega, previsão em Manaus, bloqueios e decisões. Durante execução ativa com subagente em andamento, use intervalos de 15 minutos. Decisões vão em um bloco único com linhas curtas.
- Use o canal de recados do projeto quando disponível e registre o ID ou o impedimento.

## Para registrar ao pausar ou fechar um lote

1. Data e hora de Manaus, responsável, decisão literal quando houver autorização e origem do pedido.
2. Tarefa, branch, SHA, PR, testes executados e seus resultados.
3. Pendência, responsável, próximo passo e o que precisa de decisão.
4. Na sessão de cliente, caminho da base, última operação validada e situação de acesso ao arquivo. Use registros fictícios e mantenha credenciais fora desta passagem.
