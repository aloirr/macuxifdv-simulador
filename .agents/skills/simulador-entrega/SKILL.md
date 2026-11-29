---
name: simulador-entrega
description: Valida mudanças do Macuxi Simulador, prepara PR e verifica a entrega Windows pela automação gerar-exe.
---

1. Confira os critérios de aceite, o escopo do diff e o SHA em revisão. Teste com Python 3.12, as dependências de `requirements.txt` e pytest. Rode `python -m pytest -q -ra tests`. Para validar a tela em Linux, use Tkinter com um display ou `xvfb-run -a python -m pytest -q -ra tests`. Registre testes pulados e o motivo.
2. Em mudanças de dados ou sincronização, confira importação repetida, delta, validação e distinção entre exclusão local e inativação. Use transporte simulado nos testes locais. Para o piloto Windows da T-0057, siga o escopo autorizado e confira a amostra fictícia e o acesso ao ERP isolado. Compare as contagens da massa com a revisão de origem e explique divergências antes de aceitar a entrega.
3. O gerente abre o PR comum quando escopo, testes locais, donos e pareceres cabíveis estiverem conferidos. Informe origem do pedido, escopo, resultados e, quando houver tela, a prévia aprovada. Faça o merge comum após CI do PR e da base verde, pareceres liberados no SHA final e verificação do head. A diretriz de Alexandre permite esse fluxo automático. Alteração posterior exige revisão do novo SHA. Preserve as autorizações específicas e as proteções vigentes de governança, publicação e produção.
4. Quando uma entrega Windows for autorizada, acompanhe `gerar-exe` e confira o pacote `MacuxiSimulador-windows.zip`. A automação vigente pode criar a tag e a Release pelo número de versão no `main`. Confira a versão, o SHA e a Release antes de considerar qualquer operação manual de tag. Se falhar, faça a correção em nova revisão e acompanhe a execução correspondente.
5. Entregue ao gerente sênior o SHA, o link do PR, o resultado dos testes e do CI e, se publicada, a tag e o link da Release com o pacote. Dê um roteiro curto de demonstração e explicite o que depende de acesso ou de decisão.
