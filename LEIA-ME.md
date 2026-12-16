# Macuxi ERP · Simulador do banco do cliente (`v1.0.27`)

Programa para Windows que faz o papel do **banco de dados do cliente** numa demonstração do **Macuxi ERP** (alinhado ao contrato REST v1 — ADR 0027 + ADR 0035). Ele guarda os cadastros num banco de verdade (SQLite, um arquivo só), mostra e edita tudo numa tela enxuta de **2 abas** (`Empresa` e `Endpoints`, já com Log e atividade em tempo real integrados), envia cadastros em lote ou de forma unitária pela **API REST central (`/v1/...`)** (86 endpoints em 44 caminhos) e recebe de volta pedidos, pré-cadastros, notas fiscais e títulos do ERP. Roda no notebook, sem nuvem.

## Instalar
**Um único pacote (`MacuxiSimulador.zip`), já com `.exe` e Python juntos:**
1. Baixe `MacuxiSimulador.zip` em **Releases** (link direto: https://github.com/aloirr/macuxifdv-simulador/releases/latest/download/MacuxiSimulador.zip).
2. Descompacte numa pasta, por exemplo `C:\MacuxiSimulador`. Ficam lá o `MacuxiSimulador.exe`, o `Iniciar Simulador.bat`, o `iniciar.py`, as pastas `simulador`, `bibliotecas` e `mockup-data` e este LEIA-ME.
3. Para abrir, escolha o modo que funcionar melhor no seu PC:
   - **Com `.exe` (sem precisar instalar Python):** dê dois cliques em `MacuxiSimulador.exe`. Na primeira vez o Windows pode avisar "editor desconhecido": clique em **Mais informações → Executar assim mesmo**.
   - **Sem `.exe` (para PC que bloqueia executável):** dê dois cliques em `Iniciar Simulador.bat` (usa o **Python 3.12** instalado; as bibliotecas já estão na pasta `bibliotecas`, sem precisar de `pip`). Ou rode `python iniciar.py` no terminal.

Na primeira abertura, o programa carrega os oito CSVs da pasta `mockup-data`. Se faltar um arquivo ou houver uma linha inválida, corrija a pasta e repita a importação. Uma pasta incompleta não substitui a base anterior.

## Usar
- **Empresa**: informe apenas o **Endereço do ERP** (`https://erp.macuxifdv.com.br`), o **Conector** (`bancocliente`), a **Chave da API** e a **Pasta dos CSV**, e clique em **Salvar e conectar**. O Simulador autentica a chave, puxa automaticamente do ERP os dados da empresa (Razão social, Nome fantasia, CNPJ, Cidade/UF, quantidade de filiais e domínio `@subdominio.macuxifdv.com.br`, todos somente leitura) e grava a empresa no dropdown **Empresa salva** para trocar facilmente entre ambientes. A chave fica só no cofre do sistema (`keyring`), nunca em arquivo, e a tela mostra só os 8 primeiros caracteres.
  - **Carregar pasta CSV… (Conferência automática)**: ao escolher uma pasta CSV, abre uma popup que confere os **8 arquivos obrigatórios** (`filial.csv`, `vendedor.csv`, `forma_pagamento.csv`, `prazo_pagamento.csv`, `produto.csv`, `preco.csv`, `estoque.csv`, `cliente.csv`), cabeçalhos e formato das linhas antes de importar. Se algum arquivo estiver ausente ou com erro, o botão **Confirmar e ir para Endpoints** fica bloqueado até corrigir.
  - **Base local e sincronização**: cada perfil usa um SQLite próprio. Trocar de empresa ou conexão carrega o banco do perfil escolhido. **Reiniciar sincronização** limpa lotes pendentes e retornos do perfil ativo, mantendo seus 8 cadastros locais.
- **Endpoints**: tela unificada com barra única de filtros no topo (`Recurso`, `Método`, `De`, `Até` e `Buscar`), catálogo dos **86 endpoints** (**44 caminhos**) à esquerda com status em tempo real, painel contextual **Dados / JSON** no topo direito e **Log e atividade em tempo real** (com barra de progresso, resumo do período, pendências e erros por linha) no quadrante inferior direito:
  - **Enviar tudo**: envia os 8 cadastros em modo delta ou **Carga completa** (inativando registros antigos no ERP, com confirmação no Log acima de 30% apenas em lotes sem recusas). Para cada par filial e produto alterado, o delta de estoque envia a soma dos depósitos ativos, inclusive quando o saldo chega a zero.
  - **Receber tudo**: sincroniza Pedidos, Pré-cadastros, Notas fiscais (somente leitura — RN-INF-19) e Títulos do ERP por cursor delta;
  - **Testar tudo**: consulta a saúde do servidor (`GET /v1/saude`), testa `POST /v1/sinal` e sonda as permissões dos 12 recursos, destacando eventuais bloqueios HTTP 403 sem ecoar chave nem corpo;
  - **Ações ▾**: alterna Dados/JSON, executa o endpoint selecionado (quando em Dados), atualiza pendências, cria/edita/inativa/exclui registros locais, confere formato e abre **Importar pasta CSV…** (com conferência);
  - **Executar este endpoint**: aparece no rodapé no modo JSON para disparar só o endpoint selecionado;
  - **Exportar TXT** / **Limpar filtros** / **Parar**: exporta o log filtrado em `.txt` (sem segredos), limpa os filtros do topo ou interrompe a operação em andamento.

**Excluir × Inativar**: **Excluir só local** tira só do banco simulado. Para o registro ficar inativo no ERP, use **Inativar no ERP** (`DELETE`, exclusão lógica).

**Atenção**: a primeira vez que você clicar em **Enviar tudo**, vão cerca de 56 mil registros. Se a empresa do ERP estiver ligada ao Macuxi FDV, eles aparecem também no app dos vendedores. Para demonstrar sem esse efeito, use uma empresa de teste sem FDV (selecione `+ Nova empresa…` e conecte a chave dela na aba Empresa).

### Edição e conferência de envios

- Use **Novo** para incluir um código livre e **Editar** para alterar uma ficha existente, inclusive quando estiver inativa. Se outra janela tiver alterado a mesma ficha, confira a versão gravada antes de refazer a edição. Ao sair com mudanças, confirme se quer descartá-las.
- O estoque tem uma linha local por depósito. O ERP recebe um saldo por filial e produto. O simulador preserva o código já aceito pelo ERP, mesmo quando muda o depósito que recebeu a última alteração. Para trocar a filial ou o produto, inative o depósito anterior, envie a alteração e crie outro com código novo. Excluir só a linha local não baixa o estoque no ERP.
- Se o ERP recusar parte de um lote, confira o **Log**, corrija as linhas indicadas e retome o envio no mesmo perfil e modo. A pendência fica salva mesmo se o programa for fechado. Se faltar a confirmação do ERP, o simulador consulta o lote já enviado. Evite **Reiniciar sincronização** para resolver uma recusa. Essa ação apaga também as pendências e os vínculos do perfil.
- Para gerar exemplos avulsos de pagamento, consulte `GET /v1/formas-pagamento` e `GET /v1/prazos-pagamento` com os filtros padrão no mesmo perfil. As duas listas precisam estar completas. Se um código como PIX já estiver ocupado, o exemplo usa outra opção livre. Sem opção segura, o Log indica **Não aplicável**.

## A pasta `mockup-data`
Um CSV por cadastro, com o nome que a API usa, separado por `;`, em UTF-8 (abre no Excel):

| Arquivo | Cadastro |
|---|---|
| `filial.csv` | Filiais (opcional: `minimo_cif_cents`, `minimo_faturamento_cents`, `modalidade_frete_padrao` em `cif\|fob\|retira\|terceiros`) |
| `vendedor.csv` | Vendedores |
| `forma_pagamento.csv` | Formas de pagamento (`DINHEIRO`, `PIX`, `BOLETO`, `CARTAO_CREDITO`, `CARTAO_DEBITO`) |
| `prazo_pagamento.csv` | Prazos (parcelas em dias: `30/60/90`; à vista = `0`; opcional: `valor_minimo_cents`) |
| `produto.csv` | Produtos (`nome` até 200 chars, `marca` até 80 chars; `unidade` base + Caixa Master embutida `caixa_master_unidade`, `caixa_master_quantidade`, `caixa_master_ean`; NCM 8 dígitos); catálogo embutido (ADR 0035): `arvore_catalogo` (até 8 níveis separados por `\|` ou `>`, cada nível de 1 a 120 chars, ex.: `PEÇAS\|FILTRAÇÃO\|FILTROS DE ÓLEO\|LEVE`; vazio omite e `[]` desvincula), `categoria`, `aplicacao`, `referencia_1..3` + `marca_referencia_1..3`, `referencias_adicionais`, `oferece_junto`; opcionais Fases 1–3: `desconto_maximo_pct`, `etiquetas`, `similares` |
| `preco.csv` | Preços por unidade obrigatória (`UN`, `CX`, etc.), em centavos (`2899` = R$ 28,99) |
| `estoque.csv` | Saldos por depósito (opcional: `previsao_chegada_em`, `oc_numero`, `oc_quantidade_escala4`) |
| `cliente.csv` | Clientes (`razao_social` e `nome_fantasia` até 160 chars) com os 3 endereços IBGE embutidos (`endereco_principal_*`, `endereco_cobranca_*`, `endereco_entrega_*` com `codigo_uf` 2d e `codigo_municipio` 7d); formas em `BOLETO\|PIX`; opcionais Fases 1–3/Mercos: `credito_disponivel_cents`, `credito_devolucao_cents`, `inscricao_suframa`, `restringir_categorias`, `categorias_liberadas` |

As três primeiras colunas são sempre `external_id` (a chave natural limpa do ERP de origem, estável e amigável a URLs REST `ext:<external_id>`, **sem prefixo de empresa** nem **prefixo de tabela/entidade**), `ativo` (1 ou 0) e `alterado_em` (pode ficar vazio: o programa preenche). Todas as colunas aditivas novas são opcionais e retrocompatíveis com CSVs e bancos SQLite antigos.

### Aplicações e referências de produto

Na ficha, use **Adicionar referência** depois dos três campos iniciais. São até 32 referências por produto. A aplicação comporta até 20.000 caracteres. No CSV do simulador, a coluna opcional `referencias_adicionais` recebe uma lista JSON com até 29 itens, por exemplo `[{"codigo":"R-004","marca_nome":"Exemplo"},{"codigo":"R-005"}]`. Para deixar o produto sem referências, esvazie os três pares iniciais e informe `[]` nessa coluna. Importar um arquivo antigo sem a coluna preserva os adicionais já gravados.

Atualize primeiro o FDV e depois o ERP. Para enviar mais de três referências ou aplicações que ultrapassem o limite antigo, o simulador consulta a capacidade de gravação do ERP em `/v1/openapi.json`. Se não puder confirmar que o conteúdo cabe, ele interrompe o envio antes de transmitir o produto. Confira a conexão e a versão do ERP e retome no mesmo modo.

Confira o limite de aplicação configurado pela empresa. No FDV, cadastre as marcas concorrentes antes da primeira carga. Um código pode vir sem marca. Uma marca informada que o FDV não reconhece gera um aviso e a referência fica de fora do catálogo. Se isso ocorrer, confira o cadastro com o responsável pela integração. Reenviar uma linha idêntica não força nova gravação.

### Padrão oficial de `external_id` (chaves naturais limpas)
- **Filial:** `<codigo>` (ex.: `0101001`)
- **Vendedor:** `<codigo_6d>` (ex.: `000001`)
- **Forma de pagamento:** `<codigo_forma>` (`BOLETO`, `PIX`, `DINHEIRO`, `CARTAO_CREDITO`, `CARTAO_DEBITO`)
- **Prazo / Condição:** `<codigo_condicao>` (ex.: `001`, `016`, `028`)
- **Produto (`oferece_junto` / `similares`):** `<sku>` puro (ex.: `CXD13062`)
- **Tabela de preço:** `<codigo_tabela>` puro (ex.: `AM1`, `PA1`)
- **Preço (item de tabela):** `<filial>-<tabela>-<sku>-<unidade>` quando por filial ou `<tabela>-<sku>-<unidade>` quando geral (ex.: `0101001-AM1-CXD13062-UN`)
- **Depósito e Estoque:** depósito `<filial>-<deposito>` (`0101001-01`) e saldo `<filial>-<deposito>-<sku>` (`0101001-01-CXD13062`)
- **Cliente:** `<codigo>-<loja>` (ex.: `000001-01`)
- **Histórico (VM):** pedido `<filial>-<numero_pedido>`, nota fiscal `<filial>-<serie>-<numero_nf>`, título `<filial>-<serie>-<numero_nf>-<parcela>` e usuário da hierarquia `<codigo_6d>` (ou `GER-<slug>` / `SUP-<slug>` quando não houver código numérico próprio).

### Simulação no formato novo

Use uma **empresa de demonstração vazia** no ERP. Em **Empresa**, escolha **Nova empresa**, informe o endereço do ERP, o conector e a chave dessa empresa. Confira o nome do destino, carregue a pasta `mockup-data` do pacote atual e, em **Endpoints**, marque **Carga completa** e use **Enviar tudo**.

Se o perfil local ainda tiver a simulação anterior, selecione **Carregar pasta CSV…** e a pasta atual. Clique em **Iniciar nova simulação**. O programa abre uma base separada neste computador e desliga o envio automático. A importação é local e mantém a conexão selecionada. Antes de enviar, escolha uma empresa de demonstração vazia e confira a chave desse perfil.

Antes da carga completa e do primeiro envio dos oito cadastros, o simulador confere as filiais, formas de pagamento e produtos. Se encontrar o mesmo CNPJ ou código com outro identificador, interrompe a carga inteira. Use outro destino exclusivo para a demonstração. Trocar a chave na mesma empresa ou reiniciar a sincronização local mantém os dados no ERP. Uma carga completa pode inativar cadastros ausentes e não deve ser usada para limpar outra empresa.

HTTP 200 significa que o ERP respondeu. Veja também a situação e o total de erros de cada lote. Um lote com recusas não permite confirmar inativação no simulador.

A massa que vem pronta é a de uma **autopeças simulada**: o catálogo de produtos do BAP, com **preço e estoque fictícios**, 65 condições de pagamento e 4.466 clientes com nome, CPF/CNPJ e endereço **inventados**. Não há dado pessoal real. Para refazer a massa: `python ferramentas/gerar_mockup.py` (lê `ferramentas/dados/base_bap_catalogo.csv`; também aceita `--catalogo <BASE_BAP_UNIFICADA_PRODUTOS_BAP.xlsx>`).

## Onde ficam os dados
- Bancos por perfil: `%APPDATA%\MacuxiFDV-Simulador\perfis\<id-do-perfil>\banco_cliente.sqlite3`. Na primeira conexão de um perfil, o Simulador copia os cadastros do rascunho daquele endereço e conector. Para recuperar um rascunho preservado, selecione **Nova empresa…**, informe a origem do rascunho e use a exportação de CSV.
- A base antiga `%APPDATA%\MacuxiFDV-Simulador\banco_cliente.sqlite3` é preservada. O Simulador copia a base se houver uma única empresa salva e os cursores ou lotes pendentes identificarem apenas aquele destino. Quando a origem for ambígua, mantenha uma cópia do arquivo antigo e separe os cadastros por empresa antes de reimportar os CSVs.
- Configuração: `%APPDATA%\MacuxiFDV-Simulador\empresa.json`, sem a chave.

## Para desenvolver
```bash
pip install -r requirements.txt pytest
python -m pytest -q tests
python iniciar.py
```
O `.exe` é gerado pela automação `.github/workflows/gerar-exe.yml` (Windows, PyInstaller) a cada push no `main`. A Release sai sozinha: quando o `VERSAO_SIMULADOR` (em `simulador/api.py`) muda e chega ao `main`, a automação cria a tag `vX.Y.Z` e a Release com o `.zip`. Uma tag `vX.Y.Z` enviada à mão também publica.
