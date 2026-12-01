"""Fumaça da tela: monta o App, importa a pasta, percorre os cadastros e abre o formulário (pula sem tkinter ou sem tela)."""
import os

import pytest

tk = pytest.importorskip("tkinter")


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    if os.name != "nt" and not os.environ.get("DISPLAY"):
        pytest.skip("sem tela")
    from simulador.app import App

    # Um único interpretador Tcl para a suíte, inclusive no runner Windows.
    with pytest.MonkeyPatch.context() as ambiente:
        ambiente.setenv("APPDATA", str(tmp_path_factory.mktemp("simulador-tela")))
        janela_principal = App()
        try:
            yield janela_principal
        finally:
            janela_principal.destroy()
            janela_principal.banco.con.close()


def _janela_do_formulario(app):
    [janela] = [w for w in app.winfo_children() if isinstance(w, tk.Toplevel)]
    return janela


def test_tela_monta(app, monkeypatch):
    from tkinter import messagebox
    from simulador import contrato as k

    for nome in ("showinfo", "showwarning", "askyesno"):
        monkeypatch.setattr(messagebox, nome, lambda *a, **k: True)
    app._importar_pasta()
    for cad in k.ORDEM:
        app.var_cad.set(k.ROTULOS[cad])
        app._listar()
        assert app.banco.contar(cad) > 0
        app._conferir()
    app._novo()
    janela = _janela_do_formulario(app)
    try:
        app.update()
        app._listar_hist()
    finally:
        janela.destroy()


@pytest.mark.parametrize(("cadastro", "rotulos", "campo", "valor", "linha"), [
    ("filial", {"regime_pis_cofins", "Regime PIS/COFINS"}, "regime_pis_cofins", "cumulativo",
     {"external_id": "F-TELA", "codigo": "9101", "nome": "Filial fictícia", "crt": "3"}),
    ("produto", {"cest", "CEST"}, "cest", "0600700",
     {"external_id": "P-TELA", "sku": "P-TELA", "nome": "Produto fictício", "unidade": "UN", "ncm": "40169300"}),
])
def test_formulario_fiscal_mostra_e_grava_texto(app, monkeypatch, cadastro, rotulos, campo, valor, linha):
    from tkinter import messagebox, ttk
    from simulador import contrato as k

    # Um valor válido não deve abrir uma confirmação de gravação de campo inválido.
    def sem_confirmacao(*_args, **_kwargs):
        raise AssertionError("Aviso inesperado ao gravar campo fiscal válido")

    monkeypatch.setattr(messagebox, "askyesno", sem_confirmacao)
    app.var_cad.set(k.ROTULOS[cadastro])
    app._formulario(linha, novo=True)
    janela = _janela_do_formulario(app)
    try:
        app.update_idletasks()
        corpo = janela.winfo_children()[0]
        rotulo = next(w for w in corpo.winfo_children()
                      if isinstance(w, ttk.Label) and str(w.cget("text")) in rotulos)
        campo_tela = corpo.grid_slaves(row=rotulo.grid_info()["row"], column=1)[0]
        app.setvar(campo_tela.cget("textvariable"), valor)
        gravar = next(w for w in corpo.winfo_children()
                      if isinstance(w, ttk.Button) and str(w.cget("text")) == "Gravar")
        # O gerenciador nativo pode demorar a mapear uma janela em CI.
        # Confirme que o botão ocupa o formulário, está ativo e grava via Tk.
        assert gravar.winfo_manager() == "grid"
        assert int(gravar.grid_info()["row"]) > int(campo_tela.grid_info()["row"])
        assert not gravar.instate(("disabled",))
        assert janela.winfo_reqheight() <= janela.winfo_screenheight()
        gravar.invoke()
        assert not janela.winfo_exists()
        [gravada] = [r for r in app.banco.linhas(cadastro) if r["external_id"] == linha["external_id"]]
        assert gravada[campo] == valor
    finally:
        if janela.winfo_exists():
            janela.destroy()


def _esperar(app, condicao, segundos=10):
    import time
    fim = time.time() + segundos
    while not condicao() and time.time() < fim:
        app.update()
        time.sleep(0.02)
    assert condicao()


@pytest.mark.parametrize("confirma", [True, False])
def test_botao_atualizar_banco_mostra_resumo_e_so_grava_com_ok(app, monkeypatch, confirma):
    from tkinter import messagebox, ttk
    from simulador import atualizar

    perguntas = []

    def responder():
        jan = app._janela_resumo
        textos = [str(w.cget("text")) for w in jan.winfo_children()[0].winfo_children() if isinstance(w, ttk.Label)]
        perguntas.append("\n".join(textos))
        botao = next(w for w in jan.winfo_children()[0].winfo_children()[-1].winfo_children() if str(w.cget("text")) == ("Gravar" if confirma else "Cancelar"))
        botao.invoke()
    perguntas_grade = []
    original = app._perguntar_atualizacao

    def perguntar(planos, avisos):
        perguntas_grade.append({c: (len(p.novos), len(p.inativar)) for c, p in planos.items()})
        app.after(200, responder)
        return original(planos, avisos)
    monkeypatch.setattr(app, "_perguntar_atualizacao", perguntar)
    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **k: None)
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **k: None)
    ext = f"THA-VEN-TELA-{int(confirma)}"
    conv = atualizar.Convertido(linhas={"vendedor": [{"external_id": ext, "ativo": "1", "nome": "Vendedor 999999"}]})
    monkeypatch.setattr(atualizar, "preparar", lambda banco, aviso=None, **_k: ({"vendedor": atualizar.planejar(banco, conv)["vendedor"]}, conv))
    assert str(app.bt_atualizar.cget("text")) == "Atualizar banco de dados"
    app._atualizar_banco()
    _esperar(app, lambda: not app.atualizando)
    [grade] = perguntas_grade
    assert list(grade) == ["vendedor"] and grade["vendedor"][0] == 1
    assert "A gravar: " in perguntas[0] and "Nada foi gravado ainda" in perguntas[0]
    assert any(r["external_id"] == ext for r in app.banco.linhas("vendedor")) is confirma
    assert not app.bt_atualizar.instate(("disabled",))


def test_botao_atualizar_banco_sem_internet_avisa_e_nao_quebra(app, monkeypatch):
    from tkinter import messagebox
    from simulador import atualizar

    avisos = []
    monkeypatch.setattr(messagebox, "showwarning", lambda _t, texto, **_k: avisos.append(texto))

    def sem_rede(banco, aviso=None, **_k):
        raise atualizar.FonteIndisponivel("Não deu para baixar: ftPedidos.csv.gz (sem conexão: URLError). O banco ficou como estava.")
    monkeypatch.setattr(atualizar, "preparar", sem_rede)
    antes = app.banco.contar("cliente")
    app._atualizar_banco()
    _esperar(app, lambda: not app.atualizando)
    assert avisos and "ftPedidos.csv.gz" in avisos[0]
    assert app.banco.contar("cliente") == antes
