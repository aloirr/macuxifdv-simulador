"""Prepara perfil sintético local, opera a janela do EXE e confere o histórico."""
from contextlib import closing
import csv
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse
import keyring
from pywinauto import Desktop
import win32gui

pasta = Path(__file__).resolve().parent
sessao = json.load(sys.stdin)
assert urlparse(sessao['url']).hostname == '127.0.0.1'
arq = Path(os.environ['PILOTO_ZIP']).read_bytes()
assert hashlib.sha256(arq).hexdigest() == '89bd254a17d620db8773da7011c38f2332641ab15908c32d5e21d0814834e6c5'
with zipfile.ZipFile(io.BytesIO(arq)) as outer, zipfile.ZipFile(io.BytesIO(outer.read('MacuxiSimulador-windows.zip'))) as inner:
    exe = inner.read('MacuxiSimulador.exe')
assert hashlib.sha256(exe).hexdigest() == '425ee05a434e8cc2ca8958543aaaaf528d8b87ede7e98a633501492fac03f8be'
with tempfile.TemporaryDirectory() as td:
    raiz = Path(td)
    app = raiz/'MacuxiSimulador.exe'
    app.write_bytes(exe)
    perfil = raiz/'perfil'/'MacuxiFDV-Simulador'
    perfil.mkdir(parents=True)
    # A linha sintaticamente inválida impediria o envio de todo o cadastro.
    # Preserve a amostra original e aplique a classificação previamente conferida.
    transmitidos = raiz/'enviar'
    transmitidos.mkdir()
    manifesto = json.loads((pasta/'amostra'/'resultado-por-linha.json').read_text(encoding='utf8'))
    permitidos = {r['id'] for r in manifesto if r['contrato']=='aceita'}
    assert len(permitidos)==11
    for entidade in ['filial','produto']:
        with (pasta/'amostra'/(entidade+'.csv')).open(encoding='utf-8-sig',newline='') as entrada:
            rows=csv.DictReader(entrada,delimiter=';')
            with (transmitidos/(entidade+'.csv')).open('w',encoding='utf-8-sig',newline='') as saida:
                writer=csv.DictWriter(saida,delimiter=';',fieldnames=rows.fieldnames)
                writer.writeheader()
                writer.writerows(r for r in rows if r['external_id'] in permitidos)
    cfg = {'erp_url':sessao['url'],'conector_id':sessao['conector'],'pasta_mockup':str(transmitidos)}
    (perfil/'empresa.json').write_text(json.dumps(cfg),encoding='utf8')
    keyring.set_password('MacuxiFDV-Simulador',sessao['conector'],sessao['chave'])
    proc = subprocess.Popen([str(app)],cwd=raiz,env={**os.environ,'APPDATA':str(perfil.parent)})
    try:
        win = Desktop(backend='win32').window(title_re=r'Macuxi FDV.*Simulador do banco do cliente.*')
        win.wait('visible',timeout=45)
        win.set_focus()
        db = perfil/'banco_cliente.sqlite3'
        for _ in range(70):
            if db.is_file():
                with closing(sqlite3.connect(db)) as conn:
                    try:
                        if conn.execute('select count(*) from filial').fetchone()[0] == 7 and conn.execute('select count(*) from produto').fetchone()[0] == 4: break
                    except sqlite3.OperationalError: pass
            time.sleep(.3)
        else: raise RuntimeError('O executável não importou os dois CSVs sintéticos.')
        print('Executável importou 7 filiais e 4 produtos sintéticos.',flush=True)
        # As coordenadas são medidas a partir dos mesmos widgets e tema do build.
        # A janela de medida usa outro perfil e nunca recebe as credenciais do piloto.
        sys.path.insert(0,str(pasta.parents[1]))
        from simulador.app import App
        from tkinter import ttk
        root_anterior=os.environ.get('APPDATA')
        os.environ['APPDATA']=str(raiz/'medicao')
        perfil_ref=Path(os.environ['APPDATA'])/'MacuxiFDV-Simulador'
        perfil_ref.mkdir(parents=True)
        (perfil_ref/'empresa.json').write_text(json.dumps({'pasta_mockup':str(raiz/'inexistente'),'erp_url':'http://127.0.0.1:1','conector_id':'medicao'}),encoding='utf8')
        ref=App()
        try:
            ref.update()
            abas=next(w for w in ref.winfo_children() if isinstance(w,ttk.Notebook))
            abas.select(ref.aba_integ)
            ref.update()
            assert abas.winfo_ismapped() and ref.bt_enviar.winfo_ismapped()
            tab=None
            for y in range(2,45,3):
                xs=[x for x in range(1,480,2) if str(ref.tk.call(abas,'identify','tab',x,y))=='2']
                if len(xs)>5:
                    tab=(abas.winfo_rootx()-ref.winfo_rootx()+(xs[0]+xs[-1])//2,abas.winfo_rooty()-ref.winfo_rooty()+y)
                    break
            if tab is None:
                # O estilo nativo pode deixar identify/tab sem retorno. O centro
                # do cabeçalho é estimado com as larguras dos rótulos renderizados.
                from tkinter.font import nametofont
                fonte=nametofont('TkDefaultFont')
                labels=[abas.tab(i,'text') for i in range(3)]
                tab=(abas.winfo_x()+sum(fonte.measure(t)+16 for t in labels[:2])+(fonte.measure(labels[2])+16)//2, abas.winfo_y()+12)
            botao=(ref.bt_enviar.winfo_rootx()-ref.winfo_rootx()+ref.bt_enviar.winfo_width()//2,ref.bt_enviar.winfo_rooty()-ref.winfo_rooty()+ref.bt_enviar.winfo_height()//2)
        finally:
            ref.banco.con.close()
            ref.destroy()
            if root_anterior is None: os.environ.pop('APPDATA',None)
            else: os.environ['APPDATA']=root_anterior
        print('Posição relativa dos controles no runner:',tab,botao,flush=True)
        win.set_focus()
        win.click_input(coords=win32gui.ClientToScreen(win.handle,tab),absolute=True)
        time.sleep(.4)
        win.click_input(coords=win32gui.ClientToScreen(win.handle,botao),absolute=True)
        for _ in range(120):
            with closing(sqlite3.connect(db)) as conn:
                cadastros={r[0] for r in conn.execute('select cadastro from historico where lote_id is not null and lote_id != ?',('',))}
                if {'filial','produto'} <= cadastros:
                    previstos={(r['id'],r['campo'],r['codigo']) for r in manifesto if r['contrato']=='aceita' and r['erp']=='recusa'}
                    observados=set(conn.execute('select external_id,campo,codigo from erros_linha'))
                    assert observados==previstos, f'Erros fiscais esperados {len(previstos)}, observados {len(observados)}'
                    print(f'Os dois lotes e {len(observados)} recusas fiscais coincidem por ID, campo e código.',flush=True)
                    break
            time.sleep(.7)
        else:
            with closing(sqlite3.connect(db)) as conn:
                resumo=conn.execute('select cadastro,status,recebidas,novas from historico').fetchall()
                print('Histórico do perfil fictício:',resumo,flush=True)
            raise RuntimeError('O histórico do executável não confirmou os dois lotes.')
    finally:
        try:
            if proc.poll() is None:
                for janela in Desktop(backend='win32').windows(title_re=r'Macuxi FDV.*Simulador do banco do cliente.*'):
                    janela.close()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    subprocess.run(['taskkill','/T','/F','/PID',str(proc.pid)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    proc.wait(timeout=8)
            for tentativa in range(30):
                try:
                    app.unlink(missing_ok=True)
                    break
                except PermissionError:
                    if tentativa==29: raise
                    time.sleep(.35)
        finally:
            keyring.delete_password('MacuxiFDV-Simulador',sessao['conector'])
