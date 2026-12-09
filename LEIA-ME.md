# Macuxi FDV · Simulador do banco do cliente (`v1.0.18`)

Programa para Windows que faz o papel do **banco de dados do cliente** numa demonstração do **Macuxi ERP** (alinhado ao contrato REST v1 — ADR 0027 + ADR 0035). Ele guarda os cadastros num banco de verdade (SQLite, um arquivo só), mostra e edita tudo numa tela enxuta de **3 abas** (`Empresa`, `Endpoints` e `Log`), envia cadastros em lote ou de forma unitária pela **API REST central (`/v1/...`)** (86 endpoints em 44 caminhos) e recebe de volta pedidos, pré-cadastros, notas fiscais e títulos do ERP. Também mantém o modo legado (`/v1/entrada`) para transição. Roda no notebook, sem nuvem.

## Instalar
**Pacote em Python (sem .exe), para o PC que bloqueia executável:**
1. Baixe `MacuxiSimulador-python.zip` em **Releases** (link direto: https://github.com/aloirr/macuxifdv-simulador/releases/latest/download/MacuxiSimulador-python.zip).
2. Descompacte numa pasta, por exemplo `C:\MacuxiSimulador`. Ficam lá o `Iniciar Simulador.bat`, o `iniciar.py`, as pastas `simulador`, `bibliotecas` e `mockup-data` e este LEIA-ME.
3. Dê dois cliques no `Iniciar Simulador.bat`. Precisa do **Python 3.12** instalado (python.org, com a opção "tcl/tk" marcada, que já vem marcada). As bibliotecas já estão na pasta `bibliotecas`: não precisa de `pip` nem de internet para instalar nada.
   - Sem o .bat: abra um prompt na pasta e rode `python iniciar.py`.

**Alternativa com .exe** (só no PC que permite executável): baixe `MacuxiSimulador-windows.zip`, descompacte e dê dois cliques no `MacuxiSimulador.exe`. Na primeira vez o Windows pode avisar "editor desconhecido": clique em **Mais informações → Executar assim mesmo**.

Na primeira abertura, o programa carrega sozinho os CSV da pasta `mockup-data`.

## Usar
- **Empresa**: dados da empresa simulada (padrão: Thathyany Autopeças, subdomínio `thathyany` → domínio `@thathyany.macuxifdv.com.br`, sem código da empresa), faixa **Links do ambiente** (`Macuxi ERP`, `Macuxi FDV`, `Biblioteca` e `Webmail`, clicáveis e derivados automaticamente do endereço configurado), resumo da **Base local e sincronização** e dados da integração:
  endereço do ERP (`https://erp.macuxifdv.com.br`), conector (`bancocliente`), **Envio automático**, **Modo da API** (`API REST (/v1)` padrão ou `Legado (/v1/entrada)`), pastas CSV/carga externa e **Chave da API**. Digite a chave e clique em **Salvar configurações** (ou **Testar conexão** para diagnosticar o servidor na hora). Ela vai para o cofre do sistema (`keyring`), nunca para um arquivo, e a tela mostra só os 8 primeiros caracteres.
  - **Troca de servidor ou base**: ao trocar o endereço do ERP, o conector ou a chave da API quando já houver dados de sincronizações anteriores, o Simulador pergunta se você deseja reiniciar a sincronização. Você também pode clicar em **Reiniciar sincronização** no rodapé (limpa lotes pendentes e retornos recebidos mantendo os 8 cadastros locais intactos).
- **Endpoints**: tela unificada com o catálogo oficial dos **86 endpoints** (**44 caminhos**) à esquerda e painel contextual à direita (**Dados** do recurso local/recebido ou **JSON** de requisição/resposta, com suporte a XML NF-e e PDF DANFE):
  - **Enviar**: envia delta ou **Carga completa** (com trava de 30% e opção **Zerar banco local** acima do rodapé), integrando direto a pasta de carga externa quando configurada;
  - **Receber**: sincroniza Pedidos, Pré-cadastros, Notas fiscais (somente leitura — RN-INF-19, com filtros `incluir_itens`, `dias` e `emitida_desde`) e Títulos do ERP por cursor delta;
  - **Testar tudo**: consulta primeiro a saúde do servidor (exibindo faixa com versão, latência, eventual espera de configuração inicial ou indisponibilidade) e depois testa `POST /v1/sinal` e as permissões dos 12 recursos, destacando eventuais bloqueios HTTP 403 sem ecoar chave nem corpo;
  - **Ações ▾**: alterna Dados/JSON, executa o endpoint selecionado, cria/edita/inativa/exclui registros locais, confere formato e importa/exporta CSV;
  - **Parar**: interrompe depois da operação em andamento.
- **Log**: mostra lotes REST/legado, operações unitárias, recebimentos e execuções de endpoints por dia e por endpoint, resumo do período, pendências a enviar, filtro por data (`De:`/`Até:` em `DD/MM/AAAA`, zero presets), botão **Exportar TXT**, erros por linha e confirmação explícita da trava de 30% (`aguardando_confirmacao`).

**Excluir × Inativar**: **Excluir só local** tira só do banco simulado. Para o registro ficar inativo no ERP, use **Inativar no ERP** (`DELETE`, exclusão lógica).

**Atenção**: a primeira vez que você clicar em **Enviar**, vão cerca de 56 mil registros. Se a empresa do ERP estiver ligada ao Macuxi FDV, eles aparecem também no app dos vendedores. Para demonstrar sem esse efeito, use uma empresa de teste sem FDV (troque o subdomínio, o conector e a chave na aba Empresa).

## A pasta `mockup-data`
Um CSV por cadastro, com o nome que a API usa, separado por `;`, em UTF-8 (abre no Excel):

| Arquivo | Cadastro |
|---|---|
| `filial.csv` | Filiais (opcional: `minimo_cif_cents`, `minimo_faturamento_cents`, `modalidade_frete_padrao` em `cif\|fob\|retira\|terceiros`) |
| `vendedor.csv` | Vendedores |
| `forma_pagamento.csv` | Formas de pagamento (`DINHEIRO`, `PIX`, `BOLETO`, `CARTAO_CREDITO`, `CARTAO_DEBITO`) |
| `prazo_pagamento.csv` | Prazos (parcelas em dias: `30/60/90`; à vista = `0`; opcional: `valor_minimo_cents`) |
| `produto.csv` | Produtos (`nome` até 200 chars, `marca` até 80 chars; `unidade` base + Caixa Master embutida `caixa_master_unidade`, `caixa_master_quantidade`, `caixa_master_ean`; NCM 8 dígitos); catálogo embutido (ADR 0035): `arvore_catalogo` (até 8 níveis separados por `\|` ou `>`, cada nível de 1 a 120 chars, ex.: `PEÇAS\|FILTRAÇÃO\|FILTROS DE ÓLEO\|LEVE`; vazio omite e `[]` desvincula), `categoria`, `aplicacao`, `referencia_1..3` + `marca_referencia_1..3`, `oferece_junto`; opcionais Fases 1–3: `desconto_maximo_pct`, `etiquetas`, `similares` |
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
