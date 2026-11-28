"""Fumaça da tela: monta o App, importa a pasta, percorre os cadastros e abre o formulário (pula sem tkinter ou sem tela)."""
import os

import pytest

tk = pytest.importorskip("tkinter")


def test_tela_monta(tmp_path, monkeypatch):
    if os.name != "nt" and not os.environ.get("DISPLAY"):
        pytest.skip("sem tela")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from tkinter import messagebox

    for nome in ("showinfo", "showwarning", "askyesno"):
        monkeypatch.setattr(messagebox, nome, lambda *a, **k: True)
    from simulador import contrato as k
    from simulador.app import App

    app = App()
    app._importar_pasta()
    for cad in k.ORDEM:
        app.var_cad.set(k.ROTULOS[cad])
        app._listar()
        assert app.banco.contar(cad) > 0
        app._conferir()
    app._novo()
    app.update()
    app._listar_hist()
    app.destroy()


@pytest.mark.parametrize(("cadastro", "rotulos", "campo", "valor", "linha"), [
    ("filial", {"regime_pis_cofins", "Regime PIS/COFINS"}, "regime_pis_cofins", "cumulativo",
     {"external_id": "F-TELA", "codigo": "9101", "nome": "Filial fictícia", "crt": "3"}),
    ("produto", {"cest", "CEST"}, "cest", "0600700",
     {"external_id": "P-TELA", "sku": "P-TELA", "nome": "Produto fictício", "unidade": "UN", "ncm": "40169300"}),
])
def test_formulario_fiscal_mostra_e_grava_texto(tmp_path, monkeypatch, cadastro, rotulos, campo, valor, linha):
    if os.name != "nt" and not os.environ.get("DISPLAY"):
        pytest.skip("sem tela")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from tkinter import messagebox, ttk
    from simulador import contrato as k
    from simulador.app import App

    # Um valor válido não deve abrir uma confirmação de gravação de campo inválido.
    def sem_confirmacao(*_args, **_kwargs):
        raise AssertionError("Aviso inesperado ao gravar campo fiscal válido")

    monkeypatch.setattr(messagebox, "askyesno", sem_confirmacao)
    app = App()
    try:
        app.var_cad.set(k.ROTULOS[cadastro])
        app._formulario(linha, novo=True)
        app.update_idletasks()
        janela = next(w for w in app.winfo_children() if isinstance(w, tk.Toplevel))
        corpo = janela.winfo_children()[0]
        rotulo = next(w for w in corpo.winfo_children()
                      if isinstance(w, ttk.Label) and str(w.cget("text")) in rotulos)
        campo_tela = corpo.grid_slaves(row=rotulo.grid_info()["row"], column=1)[0]
        app.setvar(campo_tela.cget("textvariable"), valor)
        gravar = next(w for w in corpo.winfo_children()
                      if isinstance(w, ttk.Button) and str(w.cget("text")) == "Gravar")
        assert gravar.winfo_ismapped()
        assert janela.winfo_reqheight() <= janela.winfo_screenheight()
        gravar.invoke()
        [gravada] = [r for r in app.banco.linhas(cadastro) if r["external_id"] == linha["external_id"]]
        assert gravada[campo] == valor
    finally:
        app.banco.con.close()
        app.destroy()
