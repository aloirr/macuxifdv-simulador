#!/usr/bin/env node
/**
 * Implantação controlada na VM do Macuxi ERP: zeragem opcional + hierarquia comercial
 * (Gerente -> Supervisores -> Vendedores) + histórico de pedidos, notas (Homologação) e títulos.
 *
 * 100% genérico e agnóstico a prefixo de `external_id`: nenhum dado pessoal ou comercial real fica neste script.
 * Os dados vêm exclusivamente do arquivo JSON privado gerado fora do Git pelo Simulador.
 *
 * ATENÇÃO — Migração de chaves legadas (`THA-*` / `BAP-*`) para chaves naturais limpas:
 * Antes de recarregar um tenant de homologação que já possuía registros com chaves prefixadas (`THA-*`/`BAP-*`),
 * execute obrigatoriamente o Passo A (`--somente-zerar`, automaticamente bloqueado pela trava fiscal quando o
 * tenant possuir qualquer nota em `ambiente = 'producao'`) para evitar duplicação entre chaves antigas e limpas.
 *
 * Uso na VM do ERP (recomendado fazer backup via `dbctl` antes):
 *   1) Conferência seca (não altera nada):
 *      DATABASE_URL=... node implantar_vm_thathyany.mjs --empresa thathyany --pacote /tmp/pacote_vm_thathyany.json --seco
 *
 *   2) Passo A — Zerar base anterior de homologação (preserva tenant, admin, credenciais API e FDV; bloqueado em produção):
 *      DATABASE_URL=... node implantar_vm_thathyany.mjs --empresa thathyany --somente-zerar --executar --confirmar-empresa thathyany
 *
 *   3) Passo B — No PC, clique em "Enviar" na aba Endpoints do Simulador (sobe os 8 cadastros via REST /v1).
 *
 *   4) Passo C — Aplicar hierarquia + pedidos históricos + notas (Homologação) + títulos:
 *      DATABASE_URL=... node implantar_vm_thathyany.mjs --empresa thathyany --pacote /tmp/pacote_vm_thathyany.json --executar --confirmar-empresa thathyany
 */
import { createHash, randomUUID } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);

function carregarPg() {
  const caminhos = ['pg', '/srv/macuxierp/node_modules/pg', '/opt/macuxierp/node_modules/pg'];
  for (const c of caminhos) {
    try {
      return require(c);
    } catch {
      // tenta próximo caminho
    }
  }
  throw new Error(
    'Biblioteca "pg" não encontrada. Execute com NODE_PATH=/srv/macuxierp/node_modules node implantar_vm_thathyany.mjs ...',
  );
}

function parseArgs(argv) {
  const args = {
    empresa: '',
    pacote: '',
    seco: true,
    executar: false,
    zerar: false,
    somenteZerar: false,
    confirmarEmpresa: '',
  };
  for (let i = 2; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--empresa') args.empresa = (argv[++i] || '').trim();
    else if (a === '--pacote') args.pacote = (argv[++i] || '').trim();
    else if (a === '--confirmar-empresa') args.confirmarEmpresa = (argv[++i] || '').trim();
    else if (a === '--seco') { args.seco = true; args.executar = false; }
    else if (a === '--executar') { args.executar = true; args.seco = false; }
    else if (a === '--zerar') { args.zerar = true; }
    else if (a === '--somente-zerar') { args.somenteZerar = true; args.zerar = true; }
    else if (a === '--ajuda' || a === '-h') {
      console.log(
        'Uso: DATABASE_URL=... node implantar_vm_thathyany.mjs --empresa <subdominio|slug|uuid> ' +
        '[--pacote <arquivo.json>] [--seco | --executar --confirmar-empresa <subdominio|slug|uuid>] [--zerar | --somente-zerar]',
      );
      process.exit(0);
    }
  }
  return args;
}

function digitoChaveNfe(base43) {
  let peso = 2;
  let soma = 0;
  for (let i = base43.length - 1; i >= 0; i -= 1) {
    soma += Number(base43[i]) * peso;
    peso = peso === 9 ? 2 : peso + 1;
  }
  const resto = soma % 11;
  return resto < 2 ? '0' : String(11 - resto);
}

function montarChaveNfeHomologacao({ ufCod, emitidaEm, cnpj14, serie, numero, externalId }) {
  const dt = new Date(emitidaEm || Date.now());
  const aamm = String(dt.getUTCFullYear()).slice(-2) + String(dt.getUTCMonth() + 1).padStart(2, '0');
  const cNf = String(parseInt(createHash('sha256').update(externalId).digest('hex').slice(0, 8), 16) % 90_000_000 + 10_000_000).padStart(8, '0');
  const mod = '55';
  const ser3 = String(serie).padStart(3, '0');
  const num9 = String(numero).padStart(9, '0');
  const tpEmis = '1';
  const base43 = `${ufCod}${aamm}${cnpj14}${mod}${ser3}${num9}${tpEmis}${cNf}`;
  const dv = digitoChaveNfe(base43);
  return { chave: base43 + dv, cNf };
}

const UF_IBGE = {
  RO: '11', AC: '12', AM: '13', RR: '14', PA: '15', AP: '16', TO: '17',
  MA: '21', PI: '22', CE: '23', RN: '24', PB: '25', PE: '26', AL: '27',
  SE: '28', BA: '29', MG: '31', ES: '32', RJ: '33', SP: '35', PR: '41',
  SC: '42', RS: '43', MS: '50', MT: '51', GO: '52', DF: '53',
};

async function localizarTenant(client, identificador) {
  const idLimpo = identificador.trim();
  const temSub = await client.query(
    `SELECT 1 FROM information_schema.columns
      WHERE table_schema = 'plataforma' AND table_name = 'tenant' AND column_name = 'slug_subdominio'
      LIMIT 1`,
  );
  const filtroSub = temSub.rows.length > 0 ? `OR lower(coalesce(slug_subdominio, '')) = lower($1)` : '';
  const r = await client.query(
    `SELECT id, slug, nome
       FROM plataforma.tenant
      WHERE deleted_at IS NULL
        AND (lower(slug) = lower($1) ${filtroSub} OR lower(coalesce(external_id, '')) = lower($1) OR id::text = $1)
      LIMIT 2`,
    [idLimpo],
  );
  if (r.rows.length === 0) {
    throw new Error(`Empresa "${idLimpo}" não encontrada em plataforma.tenant.`);
  }
  if (r.rows.length > 1) {
    throw new Error(`Mais de uma empresa corresponde a "${idLimpo}". Informe o subdomínio exato ou UUID.`);
  }
  return r.rows[0];
}

async function verificarAmbienteNaoProducao(client, tenantId) {
  const r = await client.query(
    `SELECT count(*)::int AS prod_notas
       FROM faturamento.nota
      WHERE tenant_id = $1 AND ambiente = 'producao'`,
    [tenantId],
  );
  if ((r.rows[0]?.prod_notas ?? 0) > 0) {
    throw new Error(
      'TRAVA FISCAL: este tenant já possui notas fiscais em ambiente de PRODUÇÃO. Zeragem/implantação histórica abortada.',
    );
  }
}

async function contarEstadoAtual(client, tenantId) {
  const tabelas = [
    ['cadastros.filial', 'filiais'],
    ['cadastros.vendedor', 'vendedores'],
    ['cadastros.condicao_pagamento', 'condicoes_pagamento'],
    ['cadastros.catalogo_no', 'catalogo_nos'],
    ['cadastros.produto', 'produtos'],
    ['cadastros.tabela_preco', 'tabelas_preco'],
    ['cadastros.tabela_preco_item', 'precos'],
    ['cadastros.estoque_saldo', 'estoques'],
    ['cadastros.cliente', 'clientes'],
    ['pedido.pedido', 'pedidos'],
    ['faturamento.nota', 'notas'],
    ['faturamento.titulo', 'titulos'],
  ];
  const res = {};
  for (const [tbl, chave] of tabelas) {
    const existe = await client.query(`SELECT to_regclass($1) AS r`, [tbl]);
    if (!existe.rows[0]?.r) continue;
    const q = await client.query(`SELECT count(*)::int AS n FROM ${tbl} WHERE tenant_id = $1`, [tenantId]);
    res[chave] = q.rows[0]?.n ?? 0;
  }
  return res;
}

async function executarZeragemCompleta(client, tenantId) {
  // Verifica trava fiscal (nunca apaga tenant com nota de produção)
  await verificarAmbienteNaoProducao(client, tenantId);

  const resumo = {};
  // Desabilita apenas gatilhos de usuário nas tabelas fiscais de homologação dentro da transação atual
  await client.query(`SET LOCAL session_replication_role = 'replica'`);
  const ordemDelete = [
    'faturamento.titulo_baixa',
    'faturamento.titulo',
    'faturamento.titulo_geracao',
    'faturamento.nota_evento',
    'faturamento.nota_item',
    'faturamento.nota_xml',
    'faturamento.transmissao',
    'faturamento.inutilizacao',
    'faturamento.contingencia',
    'faturamento.nota',
    'faturamento.serie_numeracao',
    'faturamento.pedido_a_faturar',
    'pedido.pedido_faturamento_nota',
    'pedido.pedido_evento',
    'pedido.aprovacao',
    'pedido.pedido_item',
    'pedido.pedido',
    'pedido.numeracao',
    'cadastros.estoque_movimento',
    'cadastros.estoque_saldo',
    'cadastros.tabela_preco_item',
    'cadastros.tabela_preco',
    'cadastros.cliente_categoria_liberada',
    'cadastros.cliente_contato',
    'cadastros.cliente_endereco',
    'cadastros.cliente',
    'cadastros.bairro',
    'cadastros.produto_similar',
    'cadastros.produto_foto',
    'cadastros.produto_oferece_junto',
    'cadastros.produto_referencia',
    'cadastros.produto_unidade',
    'cadastros.produto',
    'cadastros.catalogo_no',
    'cadastros.condicao_pagamento',
    'cadastros.carteira_movimento',
    'cadastros.vendedor',
    'cadastros.filial',
    'cadastros.carga_portal',
    'cadastros.entrada_lote',
    'cadastros.entrada_cursor',
    'cadastros.entrada_forma',
    'integracao_fdv.pedido_recebido',
    'integracao_fdv.cliente_retorno',
    'integracao_fdv.cliente_recebido',
    'integracao_fdv.retorno_enviado',
    'integracao_fdv.reconciliacao',
    'integracao_fdv.conflito_chave',
    'integracao_fdv.lote_erro',
    'integracao_fdv.lote_envio',
    'integracao_fdv.registro_publicado',
    'integracao_fdv.referencia',
    'integracao_fdv.cursor_entidade',
  ];

  for (const tbl of ordemDelete) {
    const existe = await client.query(`SELECT to_regclass($1) AS r`, [tbl]);
    if (!existe.rows[0]?.r) continue;
    const del = await client.query(`DELETE FROM ${tbl} WHERE tenant_id = $1`, [tenantId]);
    if (del.rowCount > 0) resumo[tbl] = del.rowCount;
  }

  // Remove somente usuários sem acesso de hierarquia comercial antigos (preserva administradores e usuários com login!)
  const delUsr = await client.query(
    `DELETE FROM plataforma.usuario
      WHERE tenant_id = $1
        AND acessa_sistema = false
        AND perfil IN ('vendedor', 'supervisor', 'gerente')`,
    [tenantId],
  );
  if (delUsr.rowCount > 0) resumo['plataforma.usuario(sem_acesso)'] = delUsr.rowCount;

  await client.query(`SET LOCAL session_replication_role = 'origin'`);
  return resumo;
}

async function aplicarHierarquia(client, tenantId, pessoas) {
  const stats = { gerentes: 0, supervisores: 0, vendedores_vinculados: 0 };
  if (!Array.isArray(pessoas) || pessoas.length === 0) return stats;

  const filiais = await client.query(
    `SELECT id, external_id FROM cadastros.filial WHERE tenant_id = $1 AND deleted_at IS NULL`,
    [tenantId],
  );
  const filialPorExt = new Map(filiais.rows.map((f) => [f.external_id, f.id]));

  const usuariosPorNome = new Map();
  const usuariosPorExt = new Map();

  // Ordena: gerente primeiro, depois supervisor, depois vendedor (pai antes do filho)
  const pesoPerfil = { gerente: 1, supervisor: 2, vendedor: 3 };
  const ordenadas = [...pessoas].sort(
    (a, b) => (pesoPerfil[a.perfil_erp] || 9) - (pesoPerfil[b.perfil_erp] || 9),
  );

  for (const p of ordenadas) {
    const perfil = ['gerente', 'supervisor', 'vendedor'].includes(p.perfil_erp) ? p.perfil_erp : 'vendedor';
    const ext = String(p.external_id || '').slice(0, 200);
    const nome = String(p.nome || '').trim().slice(0, 80);
    if (!ext || nome.length < 2) continue;

    const filialId = filialPorExt.get(p.filial_external_id);
    const filialIds = filialId ? [filialId] : [];
    const superiorId = p.responde_a ? (usuariosPorNome.get(p.responde_a.toUpperCase()) || null) : null;

    // 1. Se for vendedor já criado pela API REST (/v1/vendedores), atualiza o usuário projetado existente!
    let usuarioId = null;
    if (perfil === 'vendedor' && p.vendedor_external_id) {
      const vq = await client.query(
        `SELECT id, usuario_id FROM cadastros.vendedor WHERE tenant_id = $1 AND external_id = $2 LIMIT 1`,
        [tenantId, p.vendedor_external_id],
      );
      if (vq.rows[0]?.usuario_id) {
        usuarioId = vq.rows[0].usuario_id;
        await client.query(
          `UPDATE plataforma.usuario
              SET nome = $3,
                  superior_id = $4,
                  ativo = $5,
                  filial_ids = CASE WHEN array_length($6::uuid[], 1) > 0 THEN $6::uuid[] ELSE filial_ids END,
                  updated_at = now()
            WHERE tenant_id = $1 AND id = $2`,
          [tenantId, usuarioId, nome, superiorId, Boolean(p.ativo), filialIds],
        );
        stats.vendedores_vinculados += 1;
      }
    }

    // 2. Caso contrário (gerente, supervisor ou vendedor ainda sem projeção), faz upsert em plataforma.usuario sem acesso
    if (!usuarioId) {
      const ex = await client.query(
        `SELECT id FROM plataforma.usuario WHERE tenant_id = $1 AND external_id = $2 LIMIT 1`,
        [tenantId, ext],
      );
      if (ex.rows[0]) {
        usuarioId = ex.rows[0].id;
        await client.query(
          `UPDATE plataforma.usuario
              SET nome = $3, perfil = $4, superior_id = $5, ativo = $6,
                  filial_ids = CASE WHEN array_length($7::uuid[], 1) > 0 THEN $7::uuid[] ELSE filial_ids END,
                  deleted_at = NULL, updated_at = now()
            WHERE tenant_id = $1 AND id = $2`,
          [tenantId, usuarioId, nome, perfil, superiorId, Boolean(p.ativo), filialIds],
        );
      } else {
        const ins = await client.query(
          `INSERT INTO plataforma.usuario
             (tenant_id, nome, perfil, acessa_sistema, email, senha_hash, filial_ids, superior_id, ativo, external_id)
           VALUES ($1, $2, $3, false, NULL, NULL, $4::uuid[], $5, $6, $7)
           RETURNING id`,
          [tenantId, nome, perfil, filialIds, superiorId, Boolean(p.ativo), ext],
        );
        usuarioId = ins.rows[0].id;
      }
      if (perfil === 'gerente') stats.gerentes += 1;
      else if (perfil === 'supervisor') stats.supervisores += 1;
      else stats.vendedores_vinculados += 1;
    }

    usuariosPorNome.set(nome.toUpperCase(), usuarioId);
    usuariosPorExt.set(ext, usuarioId);
  }
  return stats;
}

async function aplicarPedidosHistoricos(client, tenantId, pedidos) {
  const stats = { criados: 0, existentes: 0, ignorados: 0, itens: 0 };
  if (!Array.isArray(pedidos) || pedidos.length === 0) return stats;

  const [fils, clis, vends, conds, prods] = await Promise.all([
    client.query(`SELECT id, external_id FROM cadastros.filial WHERE tenant_id = $1`, [tenantId]),
    client.query(`SELECT id, external_id, razao_social, documento, tabela_preco_id FROM cadastros.cliente WHERE tenant_id = $1`, [tenantId]),
    client.query(`SELECT v.id, v.external_id, v.usuario_id, u.superior_id FROM cadastros.vendedor v LEFT JOIN plataforma.usuario u ON u.id = v.usuario_id WHERE v.tenant_id = $1`, [tenantId]),
    client.query(`SELECT id, external_id FROM cadastros.condicao_pagamento WHERE tenant_id = $1`, [tenantId]),
    client.query(`SELECT id, external_id, codigo, descricao, unidade FROM cadastros.produto WHERE tenant_id = $1`, [tenantId]),
  ]);

  const filialMap = new Map(fils.rows.map((r) => [r.external_id, r.id]));
  const cliMap = new Map(clis.rows.map((r) => [r.external_id, r]));
  const vendMap = new Map(vends.rows.map((r) => [r.external_id, r]));
  const condMap = new Map(conds.rows.map((r) => [r.external_id, r.id]));
  const prodMap = new Map(prods.rows.map((r) => [r.external_id, r]));

  // Descobre próximo número de pedido
  const maxNumQ = await client.query(`SELECT coalesce(max(numero), 0)::bigint AS m FROM pedido.pedido WHERE tenant_id = $1`, [tenantId]);
  let proxNum = Number(maxNumQ.rows[0]?.m ?? 0) + 1;

  for (const p of pedidos) {
    const ext = String(p.external_id || '').slice(0, 200);
    if (!ext) continue;
    const ja = await client.query(`SELECT id FROM pedido.pedido WHERE tenant_id = $1 AND external_id = $2 LIMIT 1`, [tenantId, ext]);
    if (ja.rows[0]) {
      stats.existentes += 1;
      continue;
    }
    const filialId = filialMap.get(p.filial_external_id);
    const cli = cliMap.get(p.cliente_external_id);
    if (!filialId || !cli || !Array.isArray(p.itens) || p.itens.length === 0) {
      stats.ignorados += 1;
      continue;
    }
    const vend = vendMap.get(p.vendedor_external_id) || null;
    const condId = condMap.get(p.condicao_external_id) || null;
    const status = ['aprovado', 'faturado', 'cancelado'].includes(p.status) ? p.status : 'faturado';
    const totalCents = Math.max(0, Math.round(Number(p.total_cents || 0)));
    const faturadoCents = status === 'faturado' ? totalCents : 0;
    const emitidoEm = p.emitido_em || new Date().toISOString();

    const pedIns = await client.query(
      `INSERT INTO pedido.pedido
         (tenant_id, numero, origem, status, status_alterado_em, filial_id, cliente_id, vendedor_id,
          supervisor_id, condicao_pagamento_id, tabela_preco_id, cliente_retrato,
          emitido_em, total_centavos, valor_faturado_centavos, observacao, external_id)
       VALUES ($1, $2, 'bko', $3::pedido.status, $4::timestamptz, $5, $6, $7, $8, $9, $10, $11::jsonb, $4::timestamptz, $12, $13, $14, $15)
       RETURNING id`,
      [
        tenantId, proxNum++, status, emitidoEm, filialId, cli.id, vend?.id || null,
        vend?.superior_id || null, condId, cli.tabela_preco_id || null,
        JSON.stringify({ razao_social: cli.razao_social, documento: cli.documento || null }),
        totalCents, faturadoCents, 'Importado da BAP Central (histórico)', ext,
      ],
    );
    const pedidoId = pedIns.rows[0].id;
    let seq = 1;
    for (const it of p.itens) {
      const prod = prodMap.get(it.produto_external_id);
      if (!prod) continue;
      const qtd4 = Math.max(1, Math.round(Number(it.quantidade_escala4 || 10000)));
      const pu = Math.max(0, Math.round(Number(it.preco_unitario_cents || 0)));
      const pt = Math.max(0, Math.round(Number(it.preco_tabela_cents || pu)));
      const tot = Math.max(0, Math.round(Number(it.total_cents || 0)));
      const qtdFat = status === 'faturado' ? qtd4 : 0;
      await client.query(
        `INSERT INTO pedido.pedido_item
           (tenant_id, pedido_id, sequencia, produto_id, produto_retrato, quantidade,
            unidade_venda, fator_venda, quantidade_venda, preco_unitario_centavos,
            preco_tabela_centavos, desconto_centavos, total_centavos, quantidade_faturada)
         VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, 10000, $6, $8, $9, 0, $10, $11)`,
        [
          tenantId, pedidoId, seq++, prod.id,
          JSON.stringify({ codigo: prod.codigo, descricao: prod.descricao, unidade: prod.unidade || 'UN' }),
          qtd4, (prod.unidade || 'UN').slice(0, 6), pu, pt, tot, qtdFat,
        ],
      );
      stats.itens += 1;
    }
    stats.criados += 1;
  }

  // Atualiza numerador oficial de pedidos do tenant
  await client.query(
    `INSERT INTO pedido.numeracao (tenant_id, proximo) VALUES ($1, $2)
     ON CONFLICT (tenant_id) DO UPDATE SET proximo = GREATEST(pedido.numeracao.proximo, EXCLUDED.proximo)`,
    [tenantId, proxNum],
  );
  return stats;
}

async function aplicarNotasETitulos(client, tenantId, notas, titulos) {
  const stats = { notas_criadas: 0, notas_existentes: 0, titulos_criados: 0, titulos_existentes: 0, ignorados: 0 };

  const [fils, clis, vends, peds] = await Promise.all([
    client.query(`SELECT id, external_id, cnpj, razao_social, uf FROM cadastros.filial WHERE tenant_id = $1`, [tenantId]),
    client.query(`SELECT id, external_id, razao_social, documento FROM cadastros.cliente WHERE tenant_id = $1`, [tenantId]),
    client.query(`SELECT id, external_id FROM cadastros.vendedor WHERE tenant_id = $1`, [tenantId]),
    client.query(`SELECT id, external_id FROM pedido.pedido WHERE tenant_id = $1 AND external_id IS NOT NULL`, [tenantId]),
  ]);

  const filialMap = new Map(fils.rows.map((r) => [r.external_id, r]));
  const cliMap = new Map(clis.rows.map((r) => [r.external_id, r]));
  const vendMap = new Map(vends.rows.map((r) => [r.external_id, r.id]));
  const pedMap = new Map(peds.rows.map((r) => [r.external_id, r.id]));
  const notaIdPorExt = new Map();

  const notasExist = await client.query(`SELECT id, external_id FROM faturamento.nota WHERE tenant_id = $1 AND external_id IS NOT NULL`, [tenantId]);
  for (const r of notasExist.rows) notaIdPorExt.set(r.external_id, r.id);

  // Notas históricas entram em ambiente='homologacao' respeitando a máquina de estados e constraints fiscais
  await client.query(`SET LOCAL session_replication_role = 'replica'`);
  try {
    for (const nf of notas || []) {
      const ext = String(nf.external_id || '').slice(0, 200);
      if (!ext) continue;
      if (notaIdPorExt.has(ext)) {
        stats.notas_existentes += 1;
        continue;
      }
      const fil = filialMap.get(nf.filial_external_id);
      const cli = cliMap.get(nf.cliente_external_id);
      if (!fil || !cli) {
        stats.ignorados += 1;
        continue;
      }
      const serie = Math.max(0, Math.min(999, Number(nf.serie || 1)));
      const numero = Math.max(1, Math.min(999_999_999, Number(nf.numero || 1)));
      const ufCod = UF_IBGE[(fil.uf || 'AM').toUpperCase()] || '13';
      const cnpj14 = String(fil.cnpj || '11222333000181').replace(/\D/g, '').padStart(14, '0').slice(0, 14);
      const emitidaEm = nf.emitida_em || new Date().toISOString();
      const { chave, cNf } = montarChaveNfeHomologacao({ ufCod, emitidaEm, cnpj14, serie, numero, externalId: ext });
      const protocolo = String(parseInt(createHash('sha256').update(`prot:${ext}`).digest('hex').slice(0, 12), 16) % 900_000_000_000_000 + 100_000_000_000_000).slice(0, 15);
      const statusNf = nf.status === 'cancelada' ? 'cancelada' : 'autorizada';
      const totalCents = Math.max(0, Math.round(Number(nf.total_cents || 0)));

      const insNf = await client.query(
        `INSERT INTO faturamento.nota
           (tenant_id, filial_id, pedido_id, cliente_id, vendedor_id, ambiente, modelo, serie, numero,
            chave_acesso, c_nf, tipo_emissao, status, emitida_em, natureza_operacao, finalidade,
            emitente_retrato, destinatario_retrato, produtos_centavos, total_nota_centavos,
            protocolo, autorizada_em, c_stat, x_motivo, cancelada_em, idempotencia_chave, external_id)
         VALUES ($1, $2, $3, $4, $5, 'homologacao', 55, $6, $7,
                 $8, $9, 1, $10, $11::timestamptz, 'VENDA DE MERCADORIA (HISTÓRICO)', 1,
                 $12::jsonb, $13::jsonb, $14, $14,
                 $15, $11::timestamptz, 100, 'Autorizado uso da NF-e (histórico)', $16, $17, $18)
         RETURNING id`,
        [
          tenantId, fil.id, pedMap.get(nf.pedido_external_id) || null, cli.id,
          vendMap.get(nf.vendedor_external_id) || null, serie, numero, chave, cNf, statusNf, emitidaEm,
          JSON.stringify({ razao_social: fil.razao_social, cnpj: cnpj14, uf: fil.uf || 'AM' }),
          JSON.stringify({ razao_social: cli.razao_social, documento: cli.documento || null }),
          totalCents, protocolo, statusNf === 'cancelada' ? emitidaEm : null, `hist:${ext}`, ext,
        ],
      );
      notaIdPorExt.set(ext, insNf.rows[0].id);
      stats.notas_criadas += 1;
    }

    for (const tit of titulos || []) {
      const ext = String(tit.external_id || '').slice(0, 200);
      if (!ext) continue;
      const jaT = await client.query(`SELECT id FROM faturamento.titulo WHERE tenant_id = $1 AND external_id = $2 LIMIT 1`, [tenantId, ext]);
      if (jaT.rows[0]) {
        stats.titulos_existentes += 1;
        continue;
      }
      const notaId = notaIdPorExt.get(tit.nota_external_id);
      const fil = filialMap.get(tit.filial_external_id);
      const cli = cliMap.get(tit.cliente_external_id);
      if (!notaId || !fil || !cli) {
        stats.ignorados += 1;
        continue;
      }
      const valor = Math.max(1, Math.round(Number(tit.valor_cents || 0)));
      const saldo = Math.max(0, Math.min(valor, Math.round(Number(tit.saldo_cents ?? valor))));
      const status = saldo > 0 ? 'aberto' : 'baixado';
      const parcela = Math.max(1, Math.min(999, Number(tit.parcela || 1)));
      const totalParc = Math.max(parcela, Math.min(999, Number(tit.total_parcelas || parcela)));
      await client.query(
        `INSERT INTO faturamento.titulo
           (tenant_id, nota_id, filial_id, cliente_id, ambiente, conta_como_real, parcela, total_parcelas,
            vencimento, valor_centavos, saldo_centavos, status, external_id)
         VALUES ($1, $2, $3, $4, 'homologacao', false, $5, $6, $7::date, $8, $9, $10, $11)
         ON CONFLICT (nota_id, parcela) DO NOTHING`,
        [tenantId, notaId, fil.id, cli.id, parcela, totalParc, tit.vencimento, valor, saldo, status, ext],
      );
      stats.titulos_criados += 1;
    }
  } finally {
    await client.query(`SET LOCAL session_replication_role = 'origin'`);
  }
  return stats;
}

async function main() {
  const args = parseArgs(process.argv);
  if (!args.empresa) {
    throw new Error('Informe --empresa <subdominio|slug|uuid> (ex.: --empresa thathyany).');
  }
  if (!args.somenteZerar && !args.pacote) {
    throw new Error('Informe --pacote <arquivo.json> ou use --somente-zerar.');
  }
  if (args.executar && args.confirmarEmpresa.toLowerCase() !== args.empresa.toLowerCase()) {
    throw new Error(`Para executar, confirme explicitamente: --confirmar-empresa ${args.empresa}`);
  }
  const dbUrl = process.env.DATABASE_URL;
  if (!dbUrl) {
    throw new Error('Defina a variável de ambiente DATABASE_URL apontando para o PostgreSQL do Macuxi ERP.');
  }

  let pacote = null;
  if (args.pacote) {
    if (!existsSync(args.pacote)) throw new Error(`Pacote não encontrado: ${args.pacote}`);
    pacote = JSON.parse(readFileSync(args.pacote, 'utf8'));
  }

  const { Client } = carregarPg();
  const client = new Client({ connectionString: dbUrl });
  await client.connect();

  try {
    await client.query('BEGIN');
    const tenant = await localizarTenant(client, args.empresa);
    const antes = await contarEstadoAtual(client, tenant.id);

    console.log(JSON.stringify({
      modo: args.executar ? 'EXECUTAR' : 'SECO',
      tenant: { id: tenant.id, slug: tenant.slug, nome: tenant.nome },
      estado_atual: antes,
      acao_zerar: args.zerar,
      pacote_resumo: pacote?.resumo || null,
    }, null, 2));

    if (!args.executar) {
      await client.query('ROLLBACK');
      console.log('\n[SECO] Nenhuma alteração gravada. Para aplicar, rode com --executar --confirmar-empresa ' + args.empresa);
      return;
    }

    const relatorio = { zeragem: null, hierarquia: null, pedidos: null, notas_titulos: null };
    if (args.zerar) {
      relatorio.zeragem = await executarZeragemCompleta(client, tenant.id);
    }
    if (pacote && !args.somenteZerar) {
      relatorio.hierarquia = await aplicarHierarquia(client, tenant.id, pacote.hierarquia);
      relatorio.pedidos = await aplicarPedidosHistoricos(client, tenant.id, pacote.pedidos_historicos);
      relatorio.notas_titulos = await aplicarNotasETitulos(
        client,
        tenant.id,
        pacote.notas_historicas,
        pacote.titulos_historicos,
      );
    }

    const depois = await contarEstadoAtual(client, tenant.id);
    await client.query('COMMIT');
    console.log('\n[OK] Implantação concluída com sucesso:');
    console.log(JSON.stringify({ relatorio, estado_final: depois }, null, 2));
  } catch (err) {
    await client.query('ROLLBACK').catch(() => {});
    throw err;
  } finally {
    await client.end();
  }
}

main().catch((err) => {
  console.error('[ERRO]', err?.message || err);
  process.exit(1);
});
