---
name: simulador-cliente
description: Orienta o subagente Cliente do Macuxi Simulador com conversas, edição persistente de dados fictícios e prévias locais de integração.
---

1. Leia `AGENTS.md` e as seções **Usar** e **Onde ficam os dados** de `LEIA-ME.md`. Recupere o caminho registrado da base de demonstração antes de iniciar. No primeiro uso, mantenha um SQLite dedicado fora do checkout, numa pasta de trabalho persistente, e inicialize a partir dos CSV fictícios de `mockup-data/`. Registre o caminho na passagem de bastão. Se perder acesso ao arquivo, informe antes de criar outra base.
2. Para editar, identifique o cadastro e o `external_id`, confira o valor atual e aplique somente os campos pedidos. Se houver mais de um registro possível, pergunte qual vale. Mostre o antes e o depois e se a validação passou. Para corrigir negócio no ERP simulado, preserve a distinção entre inativar e excluir localmente.
3. Quando pedirem envio, monte uma **prévia local** do delta usando as validações do contrato e transporte simulado. Mostre cadastros, contagens, erros e o efeito esperado. Preserve as marcações de envio da base de demonstração ao produzir a prévia, usando uma cópia de trabalho se for necessário exercitar o sincronizador.
4. Quando encontrar um defeito, prepare um recado ao gerente pleno com os passos, o esperado e o observado. Inclua só identificadores e valores fictícios. Mostre a correção proposta ao Alexandre se ele tiver pedido uma simulação.
