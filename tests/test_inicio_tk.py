"""Protege os limites de repetição da leitura inicial, sem abrir janelas."""
import pytest

from inicio_tk import criador_windows

tk = pytest.importorskip("tkinter")


def _erro(arquivo, motivo="No error", inicio="init"):
    return tk.TclError(f"Can't find a usable {inicio}.tcl in the following directories:\n"
                       f'couldn\'t read file "{arquivo.as_posix()}": {motivo}\n    while executing')


@pytest.mark.parametrize(("nome", "motivo"), [("init", "No error"), ("tk", "no such file or directory")])
def test_leitura_intermitente_de_script_existente(tmp_path, monkeypatch, nome, motivo):
    esperas = []
    monkeypatch.setattr("inicio_tk.time.sleep", esperas.append)
    arquivo = tmp_path / nome / ("init.tcl" if nome == "init" else "combobox.tcl")
    arquivo.parent.mkdir()
    arquivo.write_text("set teste 1")
    chamadas = []

    def criar(arg, *, teste):
        chamadas.append((arg, teste))
        if len(chamadas) == 1:
            raise _erro(arquivo, motivo, nome)
        return "aberto"

    abrir = criador_windows(criar, tmp_path / "init", tmp_path / "tk")
    with pytest.warns(RuntimeWarning, match="Nova tentativa 1 de 2"):
        assert abrir("app", teste=True) == "aberto"
    assert chamadas == [("app", True)] * 2
    assert esperas == [0.05]


def test_falha_persistente_interrompe_a_prova(tmp_path, monkeypatch):
    arquivo = tmp_path / "init.tcl"
    arquivo.write_text("set teste 1")
    chamadas = []
    esperas = []
    monkeypatch.setattr("inicio_tk.time.sleep", esperas.append)

    def criar():
        chamadas.append(1)
        raise _erro(arquivo)

    with pytest.warns(RuntimeWarning) as avisos, pytest.raises(tk.TclError):
        criador_windows(criar, tmp_path, tmp_path)()
    assert len(avisos) == 2 and len(chamadas) == 3
    assert esperas == [0.05, 0.2]


def test_arquivo_ausente_externo_ou_erro_real_nao_se_repete(tmp_path):
    local = tmp_path / "copia"
    local.mkdir()
    arq = local / "init.tcl"
    arq.write_text("set teste 1")
    fora = tmp_path / "externo.tcl"
    fora.write_text("set teste 1")
    for falha in (_erro(local / "ausente.tcl"), _erro(fora), _erro(arq, "permission denied"),
                  tk.TclError("invalid command name"), ValueError("erro do programa")):
        chamadas = []

        def criar():
            chamadas.append(1)
            raise falha

        with pytest.raises(type(falha)) as capturada:
            criador_windows(criar, local, local)()
        assert capturada.value is falha
        assert len(chamadas) == 1
