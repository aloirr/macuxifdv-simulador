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
