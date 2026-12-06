# Macuxi FDV · Simulador do banco do cliente (`v1.0.13`)

Programa para Windows que faz o papel do **banco de dados do cliente** numa demonstração do **Macuxi ERP** (alinhado ao contrato REST v1 da versão **`v0.3.58`**). Ele guarda os cadastros num banco de verdade (SQLite, um arquivo só), mostra e edita tudo numa tela, envia cadastros em lote ou de forma unitária pela **API REST central (`/v1/...`)** (ADR 0027 · 93 endpoints em 47 caminhos) e recebe de volta pedidos, pré-cadastros, notas fiscais e títulos do ERP. Também mantém o modo legado (`/v1/entrada`) para transição. Roda no notebook, sem nuvem.

## Instalar
**Pacote em Python (sem .exe), para o PC que bloqueia executável:**
1. Baixe `MacuxiSimulador-python.zip` em **Releases** (link direto: https://github.com/aloirr/macuxifdv-simulador/releases/latest/download/MacuxiSimulador-python.zip).
2. Descompacte numa pasta, por exemplo `C:\MacuxiSimulador`. Ficam lá o `Iniciar Simulador.bat`, o `iniciar.py`, as pastas `simulador`, `bibliotecas` e `mockup-data` e este LEIA-ME.
3. Dê dois cliques no `Iniciar Simulador.bat`. Precisa do **Python 3.12** instalado (python.org, com a opção "tcl/tk" marcada, que já vem marcada). As bibliotecas já estão na pasta `bibliotecas`: não precisa de `pip` nem de internet para instalar nada.
   - Sem o .bat: abra um prompt na pasta e rode `python iniciar.py`.

**Alternativa com .exe** (só no PC que permite executável): baixe `MacuxiSimulador-windows.zip`, descompacte e dê dois cliques no `MacuxiSimulador.exe`. Na primeira vez o Windows pode avisar "editor desconhecido": clique em **Mais informações → Executar assim mesmo**.

Na primeira abertura, o programa carrega sozinho os CSV da pasta `mockup-data`.

## Usar
- **Empresa**: dados da empresa simulada (padrão: Thathyany Autopeças, AM2808) e da integração:
  endereço do ERP, código do conector (`bancocliente`), **Modo da API** (`API REST (/v1)` padrão ou `Legado (/v1/entrada)`) e a **chave da API**. Digite a chave e clique em **Salvar configurações**. Ela vai para o Gerenciador de Credenciais do Windows (`keyring`), nunca para um arquivo, e a tela mostra só os 8 primeiros caracteres.
- **Dados**: escolha entre **Cadastros locais (9)** e **Recebidos do ERP (mão dupla: Pedidos, Pré-cadastros, Notas fiscais — somente leitura — e Títulos)**, busque e use a barra única no rodapé: **Novo (POST)**, **Editar (PATCH)** (ou dois cliques), **Enviar só este registro (PUT)**, **Conferir**, **Importar pasta CSV**, **Exportar CSV**, **Simular endpoints**, **Inativar (DELETE)** e **Excluir local**.
  - **Conferir** aplica as mesmas regras de formato do ERP e mostra o que seria recusado.
  - **Importar pasta CSV** relê a `mockup-data`; só o que mudou entra no próximo envio.
  - **Exportar CSV** grava o banco atual em CSV.
  - **Notas fiscais (ERP)** é estritamente somente leitura (RN-INF-19); a listagem `GET /v1/notas-fiscais` suporta os filtros `incluir_itens`, `dias` (1 a 3650) e `emitida_desde`.
- **Integração**:
  - **Sincronizar cadastros (Enviar)** manda só o que mudou desde o último envio, em ordem e em lotes de até 5.000 (`POST /v1/<recurso>/lotes`);
  - **Buscar pedidos, notas e títulos (Receber)** sincroniza Pedidos, Pré-cadastros, Notas fiscais e Títulos do ERP por cursor delta (`GET /v1/...`);
  - **Testar conexão e permissões** manda o sinal ao ERP e preenche o **Quadro de permissões da chave** (13 recursos, exibindo erro amigável de HTTP 403 quando faltar escopo, sem ecoar chave nem corpo);
  - **Ver pendências** mostra quantos registros de cada cadastro ainda não foram ao ERP;
  - **Ligar envio automático** repete a cada N minutos (aba Empresa);
  - **Parar** interrompe depois da operação em andamento.
- **Endpoints (93)**: lista e executa todos os **93 endpoints oficiais** (**47 caminhos**) da API REST v1 do Macuxi ERP `v0.3.58` — incluindo `POST /v1/pedidos/{id}/retorno` (estágio operacional, críticas e itens cortados) e `POST /v1/pedidos/simular-impostos` (ICMS-ST, IPI e Desconto SUFRAMA) — com filtros por recurso/método/busca, parâmetros e corpo JSON pré-preenchidos com dados fictícios válidos, suporte a resposta JSON, XML (NF-e) e PDF (DANFE), e baterias **Simular todos · Leitura (33)** e **Ciclo completo (93)**.
- **Histórico**: mostra lotes REST/legado, operações unitárias (`POST`/`PATCH`/`PUT`/`DELETE`), recebimentos (`GET`) e simulações de endpoints, com filtro por data (`De:`/`Até:` em `DD/MM/AAAA`), botão **Exportar TXT**, erros por linha e confirmação explícita da trava de 30% (`aguardando_confirmacao`).

**Excluir × Inativar**: **Excluir local** tira só do banco simulado. Para o registro ficar inativo no ERP, use **Inativar (DELETE)** (exclusão lógica).

**Atenção**: a primeira vez que você clicar em **Sincronizar cadastros (Enviar)**, vão cerca de 56 mil registros. Se a empresa do ERP estiver ligada ao Macuxi FDV, eles aparecem também no app dos vendedores. Para demonstrar sem esse efeito, use uma empresa de teste sem FDV (troque o código, o conector e a chave na aba Empresa).

## A pasta `mockup-data`
Um CSV por cadastro, com o nome que a API usa, separado por `;`, em UTF-8 (abre no Excel):

| Arquivo | Cadastro |
|---|---|
| `filial.csv` | Filiais (opcional: `minimo_cif_cents`, `minimo_faturamento_cents`, `modalidade_frete_padrao` em `cif\|fob\|retira\|terceiros`) |
| `vendedor.csv` | Vendedores |
| `forma_pagamento.csv` | Formas de pagamento (`DINHEIRO`, `PIX`, `BOLETO`, `CARTAO_CREDITO`, `CARTAO_DEBITO`) |
| `prazo_pagamento.csv` | Prazos (parcelas em dias: `30/60/90`; à vista = `0`; opcional: `valor_minimo_cents`) |
| `catalogo_no.csv` | Árvore do catálogo (CATEGORIA › SISTEMA › FAMILIA › LINHA): `pai_external_id` vazio na raiz, `nivel` de 1 a 8; o pai vem antes do filho |
| `produto.csv` | Produtos (`nome` até 200 chars, `marca` até 80 chars; `unidade` base + Caixa Master embutida `caixa_master_unidade`, `caixa_master_quantidade`, `caixa_master_ean`; NCM 8 dígitos); catálogo: `catalogo_no_external_id`, `categoria`, `aplicacao`, `referencia_1..3` + `marca_referencia_1..3`, `oferece_junto`; opcionais Fases 1–3: `desconto_maximo_pct`, `etiquetas`, `similares` |
| `preco.csv` | Preços por unidade obrigatória (`UN`, `CX`, etc.), em centavos (`2899` = R$ 28,99) |
| `estoque.csv` | Saldos por depósito (opcional: `previsao_chegada_em`, `oc_numero`, `oc_quantidade_escala4`) |
| `cliente.csv` | Clientes (`razao_social` e `nome_fantasia` até 160 chars) com os 3 endereços IBGE embutidos (`endereco_principal_*`, `endereco_cobranca_*`, `endereco_entrega_*` com `codigo_uf` 2d e `codigo_municipio` 7d); formas em `BOLETO\|PIX`; opcionais Fases 1–3/Mercos: `credito_disponivel_cents`, `credito_devolucao_cents`, `inscricao_suframa`, `restringir_categorias`, `categorias_liberadas` |

As três primeiras colunas são sempre `external_id` (o código do registro, estável), `ativo` (1 ou 0) e `alterado_em` (pode ficar vazio: o programa preenche). Todas as colunas aditivas novas são opcionais e retrocompatíveis com CSVs e bancos SQLite antigos.

A massa que vem pronta é a de uma **autopeças simulada**: o catálogo de produtos do BAP, com **preço e estoque fictícios**, 65 condições de pagamento e 4.466 clientes com nome, CPF/CNPJ e endereço **inventados**. Não há dado pessoal real. Para refazer a massa: `python ferramentas/gerar_mockup.py` (lê `ferramentas/dados/base_bap_catalogo.csv`; também aceita `--catalogo <BASE_BAP_UNIFICADA_PRODUTOS_BAP.xlsx>`).

## Onde ficam os dados
- Banco: `%APPDATA%\MacuxiFDV-Simulador\banco_cliente.sqlite3`. Para começar do zero, feche o programa e apague esse arquivo.
- Configuração: `%APPDATA%\MacuxiFDV-Simulador\empresa.json`, sem a chave.

## Para desenvolver
```bash
pip install -r requirements.txt pytest
python -m pytest -q tests
python iniciar.py
```
O `.exe` é gerado pela automação `.github/workflows/gerar-exe.yml` (Windows, PyInstaller) a cada push no `main`. A Release sai sozinha: quando o `VERSAO_SIMULADOR` (em `simulador/api.py`) muda e chega ao `main`, a automação cria a tag `vX.Y.Z` e a Release com o `.zip`. Uma tag `vX.Y.Z` enviada à mão também publica.
