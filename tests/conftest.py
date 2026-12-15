"""Ambiente dos testes de interface do simulador."""
import os
import shutil
import sys
from pathlib import Path

import pytest

from inicio_tk import criador_windows


@pytest.fixture(scope="session")
def biblioteca_tk(tmp_path_factory):
    """O empacotamento e as janelas de teste usam cópias separadas de Tcl e Tk."""
    if os.name != "nt":
        yield None
        return
    import tkinter as tk
    import _tkinter

    # No CPython para Windows, até tk.Tcl() já abriria o init.tcl da instalação.
    base = Path(sys.base_prefix) / "tcl"
    origem_tcl = Path(os.environ.get("TCL_LIBRARY") or base / f"tcl{tk.TclVersion}")
    origem_tk = Path(os.environ.get("TK_LIBRARY") or base / f"tk{tk.TkVersion}")
    pasta = tmp_path_factory.mktemp("bibliotecas")
    copia_tcl = shutil.copytree(origem_tcl, pasta / f"tcl{tk.TclVersion}")
    copia_tk = shutil.copytree(origem_tk, pasta / f"tk{tk.TkVersion}")
    with pytest.MonkeyPatch.context() as ambiente:
        ambiente.setenv("TCL_LIBRARY", copia_tcl.as_posix())
        ambiente.setenv("TK_LIBRARY", copia_tk.as_posix())
        # Fica abaixo do construtor de App. Nenhuma operação do simulador é repetida.
        ambiente.setattr(_tkinter, "create", criador_windows(_tkinter.create, copia_tcl, copia_tk))
        yield copia_tcl, copia_tk


@pytest.fixture
def app(tmp_path, monkeypatch, biblioteca_tk):
    """Cada caso recebe sua janela real, banco, perfil e fila de eventos."""
    from simulador import config
    from simulador.app import App

    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(config, "keyring", None)
    monkeypatch.setattr(config, "_chave_memoria", {})
    config.salvar(config.Empresa(pasta_mockup=str(tmp_path / "sem-carga")))
    janela = App()
    falhas = []
    try:
        if biblioteca_tk:
            tcl, tk = biblioteca_tk
            assert tcl.samefile(str(janela.tk.call("info", "library")))
            assert tk.samefile(str(janela.tk.getvar("tk_library")))
        janela.report_callback_exception = lambda tipo, erro, tb: falhas.append(erro)
        janela.update()
        yield janela
    finally:
        for tarefa in janela.tk.call("after", "info"):
            janela.after_cancel(tarefa)
        janela.destroy()
        janela.banco.close()
        assert not falhas, "O Tkinter interceptou uma exceção durante o teste"
