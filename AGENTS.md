# Macuxi FDV · Simulador do banco do cliente: guia para agentes (Codex)

Programa para Windows que faz o papel do **banco de dados do cliente** numa demonstração do **Macuxi ERP**: guarda os cadastros num SQLite, mostra e edita tudo numa tela (Tkinter) e envia ao ERP pela API de entrada `/v1/entrada`, como o sistema de um cliente real faria. Guia do usuário: [LEIA-ME.md](LEIA-ME.md).

Tudo em **português do Brasil**: respostas, commits, docs e textos de tela. Horário para pessoas: **Manaus (UTC−4)**; confira com `TZ=America/Manaus date`.

## Estrutura
- `iniciar.py`: ponto de entrada (roda pelo Python no pacote sem `.exe` e é o que vira o `.exe`).
- `Iniciar Simulador.bat`: abre o `iniciar.py` pelo Python instalado (`pyw`/`pythonw`), no pacote sem `.exe`.
- `simulador/`
  - `app.py`: a tela (abas Empresa, Dados, Integração e Histórico);
  - `banco.py`: o SQLite (`%APPDATA%\MacuxiFDV-Simulador\banco_cliente.sqlite3`);
  - `config.py`: a configuração da empresa (`empresa.json`, sem a chave);
  - `contrato.py`: o contrato da `/v1/entrada`, espelhado do Macuxi ERP (`packages/platform-sdk/src/hub-v1.ts` e `entrada.ts`);
  - `api.py`: o cliente HTTP e o sincronizador (envio por delta, um lote por vez, até 5.000 registros), com `VERSAO_SIMULADOR`.
- `mockup-data/`: um CSV por cadastro (`;`, UTF-8), com a massa de uma autopeças simulada.
- `ferramentas/gerar_mockup.py`: refaz a massa a partir do catálogo do BAP.
- `tests/`: `test_simulador.py` e `test_tela.py` (pytest).
- `.github/workflows/gerar-exe.yml`: testes, os dois pacotes e a Release: `MacuxiSimulador-python.zip` (principal, sem `.exe`, com as bibliotecas na pasta `bibliotecas`, para o PC que bloqueia executável) e `MacuxiSimulador-windows.zip` (`.exe` do PyInstaller, alternativa).

## Comandos
```bash
pip install -r requirements.txt pytest
python -m pytest -q tests
python iniciar.py
```

## Regras
1. **A chave da API** fica só no Gerenciador de Credenciais do Windows (`keyring`). Nunca em arquivo, log, tela (só os 8 primeiros caracteres), commit ou chat. As mensagens de erro do ERP não ecoam o corpo do envio.
2. **Sem dado pessoal real** na `mockup-data`: nomes, CPF/CNPJ e endereços são inventados; preço e estoque são fictícios. A massa se refaz com `python ferramentas/gerar_mockup.py --catalogo <BASE_BAP_UNIFICADA_PRODUTOS_BAP.xlsx>`.
3. **O contrato segue o do ERP.** `contrato.py` aplica só as regras de formato que o ERP confere antes de aceitar a linha; as regras de negócio o ERP confere depois e devolve por linha. Mudança de contrato acompanha o Macuxi ERP; não invente campo nem regra.
4. **CSV:** as três primeiras colunas são sempre `external_id`, `ativo` (1 ou 0) e `alterado_em`. Dinheiro em centavos (`2899` = R$ 28,99).
5. **Excluir × inativar:** excluir tira só do banco simulado; para sumir no ERP, inative (`ativo = 0`).
6. **Versão e Release:** quando o `VERSAO_SIMULADOR` (em `simulador/api.py`) muda e chega ao `main`, a automação cria a tag `vX.Y.Z` e a Release com o `.zip`. Suba a versão só quando a mudança for para o usuário baixar.
7. **Testes antes do PR:** `python -m pytest -q tests` verde. Mudança de tela vai antes como simulação (prints) para aprovação do Alexandre.
8. **Git:** só por branch e PR; nada direto no `main`; sem force push.

## Trabalho por subagentes

| Subagente | Responsabilidade | Skill |
|---|---|---|
| simulador-gerente-projetos | Recebe diretrizes, organiza tarefas e delega ao time | `$simulador-gestao` |
| simulador-cliente | Conversa com Alexandre e opera uma base de demonstração | `$simulador-cliente` |

No Codex, os papéis estão em `.codex/agents/` e as skills em `.agents/skills/`. No Claude, use os papéis e as skills em `.claude/` e invoque as skills com `/` no lugar de `$`. A gerência sênior delega a coordenação ao subagente gerente, que distribui as tarefas entre Engenharia, Validação e Cliente conforme o escopo. O subagente Cliente informa os defeitos ao gerente com passos reproduzíveis e dados fictícios. Os recados desta frente ficam no canal [Macuxi ERP](https://github.com/aloirr/macuxierp-recados).

## Regras de coordenação e demonstração

- Escreva em português do Brasil, use horário de Manaus (UTC−4) e marque premissas com **[SUPOSIÇÃO]**. Escreva **BAP AUTOPARTS** dessa forma.
- Use somente dados fictícios. Preserve os valores digitados até que Alexandre peça uma alteração específica. Se duas contagens ou valores divergirem, informe a origem de cada um e resolva a diferença antes de usá-los.
- As demonstrações do subagente Cliente e os testes automatizados usam banco isolado e transporte simulado. O piloto Windows da T-0057 tem [autorização própria](https://github.com/aloirr/macuxierp-recados/blob/main/recados/todos/R-20261128-230358-gerente-projetos.md) para usar a amostra fictícia conferida e o ERP isolado. A gerência valida o resultado por linha e preserva a base do Cliente. A produção fica fora do piloto. Nunca inclua chaves, credenciais ou dados pessoais em código, chat, logs ou recados.
- “Simule” pede uma prévia para aprovação antes do PR. Registre pedido no backlog apenas se Alexandre disser “backlog”.
- Use o checkout deste repositório para as tarefas do Simulador. Se uma tarefa autorizada de geração de massa precisar da base do Catálogo, consulte-a somente para leitura. O gerador está em `ferramentas/gerar_mockup.py`.
- O pedido original de v1.0.0 é histórico. A primeira implementação consta no commit `8d79f4c`. Para entregas futuras, confira o histórico vigente e use `$simulador-entrega`.

## Continuidade entre Codex e Claude

O Codex é o ambiente de trabalho principal. O Claude retoma pelo `CLAUDE.md`, pelas skills e pelos agentes em `.claude/`. Atualize `AGENTS.md` e `CLAUDE.md` juntos quando mudar uma diretriz. Espelhe as skills em `.agents/skills/` e `.claude/skills/`; mantenha os papéis em `.codex/agents/` e `.claude/agents/` equivalentes.

No fim de um lote ou ao pausar, atualize [a passagem de bastão](.claude/continuidade.md) com a origem das decisões, branch e SHA, tarefa ou PR, testes, bloqueios e o próximo passo. Registre a localização da base fictícia e como retomá-la. Só declare a base disponível no outro ambiente depois de confirmar o acesso ao mesmo arquivo. Caso seja preciso transportar a base, combine com Alexandre onde guardar uma cópia autorizada. Mantenha bancos, segredos e dados pessoais fora do Git.
