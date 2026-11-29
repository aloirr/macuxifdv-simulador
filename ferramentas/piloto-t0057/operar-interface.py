"""Prepara perfil sintético local, opera a janela do EXE e confere o histórico."""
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
    cfg = {'erp_url':sessao['url'],'conector_id':sessao['conector'],'pasta_mockup':str(pasta/'amostra')}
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
                with sqlite3.connect(db) as conn:
                    try:
                        if conn.execute('select count(*) from filial').fetchone()[0] == 8 and conn.execute('select count(*) from produto').fetchone()[0] == 4: break
                    except sqlite3.OperationalError: pass
            time.sleep(.3)
        else: raise RuntimeError('O executável não importou os dois CSVs sintéticos.')
        print('Executável importou 8 filiais e 4 produtos sintéticos.',flush=True)
        win.click_input(coords=(166,20))
        win.click_input(coords=(295,90))
        for _ in range(120):
            with sqlite3.connect(db) as conn:
                cadastros={r[0] for r in conn.execute('select cadastro from historico where lote_id is not null and lote_id != ?',('',))}
                if {'filial','produto'} <= cadastros:
                    print('O SQLite do executável registrou os lotes de filial e produto.',flush=True)
                    break
            time.sleep(.7)
        else: raise RuntimeError('O histórico do executável não confirmou os dois lotes.')
    finally:
        subprocess.run(['taskkill','/T','/F','/PID',str(proc.pid)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        keyring.delete_password('MacuxiFDV-Simulador',sessao['conector'])
