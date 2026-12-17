# Macuxi FDV · Simulador do banco do cliente: guia para agentes

Programa para Windows (`v1.0.27`) que faz o papel do **banco de dados do cliente** numa demonstração do **Macuxi ERP** (ADR 0027 + ADR 0035): guarda os 8 cadastros locais (com `arvore_catalogo` embutida em `produto`) e os retornos operacionais/fiscais num SQLite, mostra e edita tudo numa tela enxuta de **2 abas** (`Empresa` e `Endpoints`, com Log e atividade em tempo real integrados), puxa os dados da empresa automaticamente do ERP pela Chave da API, valida os 8 CSVs numa Popup de Conferência antes da importação e sincroniza via **API REST central `/v1/...`** (**12 recursos · 86 endpoints em 44 caminhos · 31 leitura**). Guia do usuário: [LEIA-ME.md](LEIA-ME.md).

Tudo em **português do Brasil**: respostas, commits, docs e textos de tela. Horário para pessoas: **Manaus (UTC−4)**; confira com `TZ=America/Manaus date`.

## Estrutura
- `iniciar.py`: ponto de entrada (roda pelo Python no pacote sem `.exe` e é o que vira o `.exe`).
- `Iniciar Simulador.bat`: abre o `iniciar.py` pelo Python instalado (`pyw`/`pythonw`), no pacote sem `.exe`.
- `simulador/`
  - `app.py`: a tela de **2 abas** (`Empresa` com dropdown de empresas salvas + campos somente leitura do ERP + Popup de Conferência CSV; e `Endpoints` unificada com Catálogo, Dados/JSON e Log + atividade em tempo real + Exportar TXT);
  - `banco.py`: o SQLite (`%APPDATA%\MacuxiFDV-Simulador\banco_cliente.sqlite3`), com modo WAL, `busy_timeout`, `close()`, migração automática `ALTER TABLE` para colunas opcionais (incluindo `arvore_catalogo` em `produto`), `detectar_base_legada()`, `validar_pasta_csv()`, `reiniciar_sincronizacao()` e tabelas de retorno (`pedidos_erp`, `pre_cadastros_erp`, `notas_fiscais_erp`, `titulos_erp`);
  - `config.py`: a configuração da empresa (`empresa.json`, sem a chave), `empresas_salvas`, `formatar_cnpj`, `subdominio_empresa`, `links_ambiente` e gerenciamento de chaves por perfil no `keyring`;
  - `contrato.py`: o contrato da API REST `/v1` (e modo legado `/v1/entrada`), espelhado do Macuxi ERP (`packages/platform-sdk/openapi/v1.openapi.json`, `src/hub-v1.ts` e `src/api-v1.ts`), com 8 cadastros locais e 12 recursos REST;
  - `endpoints.py`: catálogo oficial dos **86 endpoints em 44 caminhos** (**31** leitura) da API REST v1 e gerador de payloads fictícios válidos (incluindo `POST /v1/pedidos/{id}/retorno` e `POST /v1/pedidos/simular-impostos`);
  - `api.py`: cliente HTTP REST, diagnóstico `GET /v1/saude` (`consultar_saude` / `resumir_saude`), `consultar_empresa_conectada()` (`POST /v1/sinal` + `GET /v1/filiais`), `OperadorUnitario`, `Sincronizador` (lotes até 5.000, trava de 30% e callback `ao_progresso`), `SincronizadorRecebimento` (delta + `ao_progresso` + filtros `incluir_itens`, `dias`, `emitida_desde` em `GET /v1/notas-fiscais`) e `SimuladorEndpoints`, com `VERSAO_SIMULADOR` (`"1.0.27"`).
- `mockup-data/`: um CSV por cadastro (`;`, UTF-8), com a massa de uma autopeças simulada.
- `ferramentas/gerar_mockup.py`: refaz a massa a partir do catálogo do BAP.
- `tests/`: `test_simulador.py` e `test_tela.py` (pytest).
- `.github/workflows/gerar-exe.yml`: testes e a Release com um único pacote `MacuxiSimulador.zip` contendo o `MacuxiSimulador.exe`, o `Iniciar Simulador.bat`, o código Python, as `bibliotecas/`, a `mockup-data/` e o `LEIA-ME.md`.

## Comandos
```bash
pip install -r requirements.txt pytest
python -m pytest -q tests
# Em Linux sem servidor X (evita pular tests/test_tela.py):
xvfb-run -a python -m pytest -q tests
python iniciar.py
```

## Regras
1. **A chave da API** fica só no Gerenciador de Credenciais do Windows (`keyring`). Nunca em arquivo, log, tela (só os 8 primeiros caracteres), commit ou chat. As mensagens de erro do ERP não ecoam o corpo do envio.
2. **Sem dado pessoal real** na `mockup-data`: nomes, CPF/CNPJ e endereços são inventados; preço e estoque são fictícios. A massa se refaz com `python ferramentas/gerar_mockup.py --catalogo <BASE_BAP_UNIFICADA_PRODUTOS_BAP.xlsx>`.
3. **O contrato segue o do ERP.** `contrato.py` e `endpoints.py` espelham `v1.openapi.json`, `hub-v1.ts` e `api-v1.ts` do Macuxi ERP; aplicam só as regras de formato que o ERP confere antes de aceitar a linha; as regras de negócio o ERP confere depois. Mudança de contrato acompanha o Macuxi ERP; não invente campo nem regra.
4. **CSV:** as três primeiras colunas são sempre `external_id`, `ativo` (1 ou 0) e `alterado_em`. Dinheiro em centavos (`2899` = R$ 28,99). Novos campos aditivos entram em `CAMPOS_OPCIONAIS` (`banco.py`) para 100% de retrocompatibilidade.
5. **Excluir × inativar:** excluir tira só do banco simulado; para sumir no ERP, inative (`ativo = 0` / `DELETE /v1/<recurso>/{id}`). Notas fiscais são estritamente somente leitura (`RN-INF-19`).
6. **Versão e Release:** quando o `VERSAO_SIMULADOR` (em `simulador/api.py`) muda e chega ao `main`, a automação cria a tag `vX.Y.Z` e a Release com o `.zip`. Suba a versão só quando a mudança for para o usuário baixar. O portal `Plataforma › Repositórios de programas` do Macuxi ERP (`aloirr/macuxierp`) sincroniza automaticamente a tag da última Release (`releases/latest`); ao subir `VERSAO_SIMULADOR` com mudança de descrição ou escopo, atualize também o seed/fallback em `plataforma.programa_repositorio` no ERP.
7. **Testes antes do PR:** `python -m pytest -q tests` verde. Mudança de tela vai antes como simulação (prints) para aprovação do Alexandre.
8. **Git:** só por branch e PR; nada direto no `main`; sem force push.

## Tudo Local Antes do GitHub · 13/12/2026

Regra fixa do Alexandre para todos os agentes, inclusive Claude, Codex e Google. As revisões cabem a agentes distintos do autor, mesmo quando o projeto não tiver um perfil com o nome da função.

> Tudo Local Antes do GitHub: desenvolver, rodar banco local (Postgres sem Docker), testes, lint, typecheck, build, coord.mjs verificar, revisões independentes (revisor-codigo, corretor-redundancias e, quando houver tela/PDF/e-mail, designer-ux e design-de-marca) e todas as correções 100% localmente antes de abrir PR. Consolidar tudo do mesmo dono na rodada em 1 único PR limpo e subir ao GitHub somente no final (1 commit/push final por PR já revisado e verde localmente), exclusivamente para o CI final obrigatório (ci-ok/conferir), Guardiões, merge e deploy sob as autorizações vigentes. Não usar o GitHub Actions como ambiente de tentativa e erro.

No Simulador, valide o SQLite local e execute os testes de tela com ambiente gráfico. Aplique a verificação de coordenação nos repositórios que oferecem `scripts/coord.mjs`. O CI final deste projeto é `gerar-exe`.

## Regra fixa de execução e retomada · 16/12/2026

Vale para todos os agentes e tarefas abertas, inclusive após compactação ou troca de sessão.

- Antes de começar ou retomar, leia o último registro da tarefa e confira as mudanças desde então. Compare o código, os PRs, as execuções em curso e a versão publicada. Uma tarefa aberta pode aguardar apenas validação. Separe implementação, revisão, publicação e comprovação em uso.
- Mantenha um único registro no quadro, na tarefa ou no PR existente. Ao avançar, parar ou transferir, atualize responsável, revisão, evidências e IDs, bloqueio e próxima ação. Omita segredos e dados pessoais. Retome a execução existente pelo ID. Se houver dúvida sobre um disparo, confira o histórico antes de agir.
- Confira espaço, dependências, acessos e verificações acionadas pelos arquivos antes de trabalhar. Divida o trabalho sem sobrepor responsáveis. Execute em paralelo as etapas independentes e reúna as revisões aplicáveis sobre a mesma revisão final.
- Faça uma vez cada verificação local exigida para a revisão. Antes de repetir, registre o motivo e o alcance da repetição. Mudança relevante, evidência inválida, falha comprovada ou controle obrigatório justificam nova execução. Repita só o necessário e preserve o histórico. Em falha externa, confirme a recuperação antes da nova tentativa permitida.
- Respeite a regra Tudo Local Antes do GitHub, o CI final obrigatório, os Guardiões e as autorizações. Informe tempo medido, espera externa e economia estimada separadamente. Não prometa prazo de serviço indisponível.

## Regra fixa de integração contínua · 13/12/2026

Alexandre definiu este padrão para os projetos atuais e novos do ecossistema Macuxi e BAP.

- Medir o tempo total, a fila e as etapas mais lentas antes e depois da mudança. Comparar execuções verdes de escopo equivalente. Registrar os tempos reais e distinguir estimativas.
- Executar etapas independentes em paralelo quando houver ganho. Dividir suítes longas por duração, mantendo testes que compartilham estado no mesmo grupo. Isolar bancos, diretórios e artefatos. Respeitar a memória, a capacidade dos executores e o orçamento.
- Preservar escopo, testes, Guardiões, revisões e aprovações. Comprovar que a divisão cobre cada caso uma única vez, inclusive testes novos. Manter a verificação final obrigatória e bloquear falha, cancelamento ou ausência de qualquer etapa exigida para o escopo.
- Cancelar somente execuções superadas do mesmo PR. Separar chaves de cache por ferramenta e grupo. Não reutilizar credenciais, dados de clientes ou resultados de outra revisão como evidência.
- Manter publicação, migrações e deploy sob as autorizações próprias. Ao iniciar um projeto, incluir estas regras nas instruções do repositório e validar o CI no primeiro PR.

## Regra fixa de definição de entrega em produção · 16/12/2026

Regra fixa do Alexandre para todos os agentes e sessões, inclusive após compactação ou troca de sessão.

- Uma correção ou melhoria somente é considerada entregue quando estiver publicada em produção, disponível para uso e com funcionamento verificado após a publicação. Integrar o código ao `main` não encerra a tarefa.
- Cumprir o ciclo completo autorizado dos sistemas alterados: implementação, testes locais completos, revisões independentes obrigatórias, abertura de PR, CI e Guardiões verdes, merge, preparação da versão, publicação/deploy, conferência da versão publicada e comprovação do funcionamento em produção.
- Não solicitar novamente autorizações já concedidas pelo Alexandre. Quando um controle exigir aprovação específica (governança ou deploy nominal), apresentar imediatamente a solicitação consolidada e prosseguir com as demais etapas liberadas.
- Executar testes físicos em aparelho apenas por solicitação expressa do Alexandre e preservar dados, credenciais, histórico e integrações existentes.
