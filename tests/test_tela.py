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
