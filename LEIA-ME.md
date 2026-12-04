# Macuxi FDV · Simulador do banco do cliente

Programa para Windows que faz o papel do **banco de dados do cliente** numa demonstração do Macuxi ERP. Ele guarda os cadastros num banco de verdade (SQLite, um arquivo só), mostra e edita tudo numa tela e envia ao ERP pela API de entrada (`/v1/entrada`), do mesmo jeito que o sistema de um cliente real faria. Roda no notebook, sem nuvem.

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
  endereço do ERP, código do conector (`bancocliente`) e a **chave da API**. Digite a chave e clique em **Salvar**. Ela vai para o Gerenciador de Credenciais do Windows, nunca para um arquivo, e a tela mostra só o começo dela.
- **Dados**: escolha o cadastro, busque, e use **Novo**, **Editar** (ou dois cliques), **Inativar** e **Excluir**.
  - **Conferir** aplica as mesmas regras de formato do ERP e mostra o que seria recusado.
  - **Importar pasta CSV** relê a `mockup-data`; só o que mudou entra no próximo envio.
  - **Exportar CSV** grava o banco atual em CSV.
- **Integração**:
  - **Testar conexão** manda o sinal ao ERP;
  - **Ver pendências** mostra quantos registros de cada cadastro ainda não foram ao ERP;
  - **Enviar agora** manda só o que mudou desde o último envio, em ordem e em lotes de até 5.000;
  - **Ligar envio automático** repete a cada N minutos (aba Empresa);
  - **Parar** interrompe depois do lote em andamento.
- **Histórico**: cada lote com situação e contagens. Dois cliques mostram os erros por linha que o ERP devolveu.

**Excluir × Inativar**: excluir tira só do banco simulado. Para o registro sumir no ERP, use **Inativar** (o ERP recebe `ativo = 0`).

**Atenção**: a primeira vez que você clicar em **Enviar agora**, vão cerca de 56 mil registros. Se a empresa do ERP estiver ligada ao Macuxi FDV, eles aparecem também no app dos vendedores. Para demonstrar sem esse efeito, use uma empresa de teste sem FDV (troque o código, o conector e a chave na aba Empresa).

## A pasta `mockup-data`
Um CSV por cadastro, com o nome que a API usa, separado por `;`, em UTF-8 (abre no Excel):

| Arquivo | Cadastro |
|---|---|
| `filial.csv` | Filiais |
| `vendedor.csv` | Vendedores |
| `forma_pagamento.csv` | Formas de pagamento (`DINHEIRO`, `PIX`, `BOLETO`, `CARTAO_CREDITO`, `CARTAO_DEBITO`) |
| `prazo_pagamento.csv` | Prazos (parcelas em dias: `30/60/90`; à vista = `0`) |
| `catalogo_no.csv` | Árvore do catálogo (CATEGORIA › SISTEMA › FAMILIA › LINHA): `pai_external_id` vazio na raiz, `nivel` de 1 a 8; o pai vem antes do filho |
| `produto.csv` | Produtos (unidade de 1 a 4 letras maiúsculas; NCM com 8 dígitos); catálogo: `catalogo_no_external_id` (nó folha), `categoria`, `aplicacao`, `referencia_1..3` + `marca_referencia_1..3` e `oferece_junto` (até 3 códigos de produto separados por `\|`) |
| `produto_unidade.csv` | Embalagens (caixa com 10 etc.) |
| `preco.csv` | Preços (em centavos: `2899` = R$ 28,99) |
| `estoque.csv` | Saldos por depósito |
| `cliente.csv` | Clientes (o endereço principal nas colunas `endereco_*`; formas em `BOLETO|PIX`) |
| `cliente_endereco.csv` | Endereços extras (entrega, cobrança) |

As três primeiras colunas são sempre `external_id` (o código do registro, estável), `ativo` (1 ou 0) e `alterado_em` (pode ficar vazio: o programa preenche).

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
