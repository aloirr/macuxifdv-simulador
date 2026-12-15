"""Ambiente dos testes de interface do simulador."""
import os
import shutil
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def biblioteca_tk(tmp_path_factory):
    """No Windows o PyInstaller empacota os mesmos scripts do Tk em paralelo."""
    if os.name != "nt":
        yield None
        return
    import tkinter as tk

    tcl = Path(str(tk.Tcl().call("info", "library")))
    origem = Path(os.environ.get("TK_LIBRARY") or tcl.with_name(f"tk{tk.TkVersion}"))
    copia = shutil.copytree(origem, tmp_path_factory.mktemp("biblioteca") / origem.name)
    with pytest.MonkeyPatch.context() as ambiente:
        ambiente.setenv("TK_LIBRARY", copia.as_posix())
        yield copia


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
            assert biblioteca_tk.samefile(str(janela.tk.getvar("tk_library")))
        janela.report_callback_exception = lambda tipo, erro, tb: falhas.append(erro)
        janela.update()
        yield janela
    finally:
        for tarefa in janela.tk.call("after", "info"):
            janela.after_cancel(tarefa)
        janela.destroy()
        janela.banco.close()
        assert not falhas, "O Tkinter interceptou uma exceção durante o teste"
