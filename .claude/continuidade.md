# Continuidade do Macuxi Simulador

## Ponto de partida

- **Diretriz do Alexandre:** trabalhar no Codex e registrar as instruções operacionais também nos arquivos do Claude, para continuar por lá quando necessário.
- **Versão publicada em 28/11/2026:** [v1.0.1](https://github.com/aloirr/macuxifdv-simulador/releases/tag/v1.0.1), com pacote Windows e correção da retomada de lotes após HTTP 409. Consulte o `main` e as Releases antes de iniciar outra entrega. A revisão da massa fiscal vinculada à T-0057 do ERP segue em frente própria.
- **Gerência:** acionar o subagente **simulador-gerente-projetos** com a skill `simulador-gestao`. Traga as diretrizes do gerente sênior e confirme tarefas e PRs existentes.
- **Operação:** acionar o subagente **simulador-cliente** com a skill `simulador-cliente`. O primeiro atendimento define o caminho do SQLite de demonstração e inicia a base fictícia. A prévia da integração usa transporte local simulado. A gerência conduz o piloto Windows da T-0057 no ERP isolado segundo a [autorização de Alexandre](https://github.com/aloirr/macuxierp-recados/blob/main/recados/todos/R-20261128-230358-gerente-projetos.md) e os [insumos registrados](https://github.com/aloirr/macuxierp-recados/issues/20).

## Validação local inicial em 28/11/2026, Manaus

- A primeira checagem de preparação foi feita em `94753db`. Confirme as condições da sessão e do banco na revisão atual.
- No checkout local, cinco testes passaram em Python 3.12. O teste de tela foi pulado por falta de display. A demonstração prática reabriu o SQLite, confirmou uma edição de preço validada pelo contrato e manteve vazio o histórico de envios.
- A massa do checkout tem 55.523 registros em dez cadastros, com 32.732 preços e 13.084 saldos. O pedido histórico previa 32.781 preços e 13.121 saldos. Use as contagens da revisão que estiver demonstrando e investigue a diferença antes de regenerar a massa.
- A base usada na validação inicial foi descartável. Registre na passagem de bastão a localização do SQLite de demonstração do Cliente e confirme o acesso antes de retomar.

## Diretrizes operacionais registradas em 28/11/2026

- Origem: conversa de Alexandre no Codex, rodada de acompanhamento de 28/11/2026 (Manaus). Diretriz literal sobre PR e merge: “Eu nao preciso autorizar merge nem pr. pode fazer automaticamente”.
- Aplique a autonomia aos PRs e merges comuns, com os requisitos da skill `simulador-entrega`. Autorizações de governança, publicação e operações de produção seguem o protocolo próprio.
- A gerência sênior delega ao subagente gerente. O gerente coordena donos em paralelo e registra Engenharia, Testes, Redundância, UX e Marca, conforme o escopo.
- O boletim reúne versão publicada, versão em trabalho, próxima entrega, previsão em Manaus, bloqueios e decisões. O intervalo histórico dessa rodada foi de 15 minutos. Para as rodadas atuais, siga a diretriz abaixo. Decisões vão em um bloco único com linhas curtas.
- A coordenação desta frente usa o canal de recados do ERP. Registre o ID ou o impedimento.

## Diretriz de coordenação de 29/11/2026

Alexandre registrou: “nao temos sessoes fixas. é tudo feito via subagente.” A gerência acompanha as tarefas a cada 10 minutos durante a execução. O subagente Cliente preserva a base identificada na passagem de bastão e os valores já digitados.

## Para registrar ao pausar ou fechar um lote

1. Data e hora de Manaus, responsável, decisão literal quando houver autorização e origem do pedido.
2. Tarefa, branch, SHA, PR, testes executados e seus resultados.
3. Pendência, responsável, próximo passo e o que precisa de decisão.
4. Para o subagente Cliente, caminho da base, última operação validada e situação de acesso ao arquivo. Use registros fictícios e mantenha credenciais fora desta passagem.
