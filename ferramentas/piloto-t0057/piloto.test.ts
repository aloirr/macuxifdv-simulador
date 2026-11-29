import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout as esperar } from 'node:timers/promises';
import { it, expect } from 'vitest';
import { montarEntradaV1 } from './apoio/entrada-v1';
import { RelogioDeTeste } from './apoio/relogio';

it('recebe pelo executável fiscal do Simulador e confere as linhas no PostgreSQL isolado', async () => {
  const pasta = process.env.PILOTO_DIR!;
  const referencia = JSON.parse(readFileSync(join(pasta,'amostra','resultado-por-linha.json'),'utf8'));
  const hora = 3600000;
  const m = await montarEntradaV1(new RelogioDeTeste(new Date(Math.ceil(Date.now()/hora)*hora + hora)));
  let aplicativo;
  try {
    const url = await m.app.listen({host:'127.0.0.1',port:0});
    aplicativo = spawn('python',[join(pasta,'operar-interface.py')],{stdio:['pipe','inherit','inherit']});
    const fim = once(aplicativo,'exit');
    aplicativo.stdin.end(JSON.stringify({url,conector:m.credenciais.A.conectorId,chave:m.credenciais.A.chave}));
    const limite = Date.now()+150000;
    while(aplicativo.exitCode===null && Date.now()<limite) {
      await m.processarFila();
      await esperar(600);
    }
    if(aplicativo.exitCode===null) throw Error('Interface ultrapassou o prazo do piloto.');
    expect((await fim)[0]).toBe(0);
    for(const entidade of ['filial','produto']) {
      const casos = referencia.filter((r:{entidade:string})=>r.entidade===entidade);
      const ids = casos.map((r:{id:string})=>r.id);
      const tabela = entidade==='filial'?'cadastros.filial':'cadastros.produto';
      const gravados=await m.api.b.admin.query('SELECT external_id FROM '+tabela+' WHERE tenant_id=$1 AND external_id=ANY($2::text[])',[m.api.t.A,ids]);
      expect(gravados.rows.map(r=>r.external_id).sort()).toEqual(casos.filter((r:{erp:string})=>r.erp==='grava').map((r:{id:string})=>r.id).sort());
      console.log(entidade, casos.length,'linhas na amostra,',gravados.rowCount,'gravadas pelo envio do executável');
    }
  } finally {
    if(aplicativo?.exitCode===null) aplicativo.kill();
    await m.fechar();
  }
},240000);
