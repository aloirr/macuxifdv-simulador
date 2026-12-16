"""Fluxo de edição manual e retorno à lista com base e credenciais isoladas."""
import csv
import json
import os
from pathlib import Path

import pytest

from simulador import config, contrato as k
from simulador.banco import Banco

tk = pytest.importorskip("tkinter")
pytestmark = pytest.mark.skipif(os.name != "nt" and not os.environ.get("DISPLAY"), reason="sem tela")


@pytest.fixture(autouse=True)
def janela_minima(app):
    """Estes cenários verificam as fichas no menor tamanho da janela principal."""
    app.geometry("1020x620+0+0")
    app.update()


def _janela(app):
    app.update()
    [janela] = [w for w in app.winfo_children() if isinstance(w, tk.Toplevel)]
    assert app.grab_current() is janela
    assert janela.winfo_rootx() + janela.winfo_width() <= app.winfo_screenwidth()
    assert janela.bt_gravar.winfo_rooty() + janela.bt_gravar.winfo_height() <= app.winfo_screenheight()
    for botao in (janela.bt_gravar, janela.bt_cancelar):
        assert botao.winfo_width() >= botao.winfo_reqwidth()
    return janela


def _amostra(cad):
    with (Path(__file__).resolve().parents[1] / "mockup-data" / f"{cad}.csv").open(encoding="utf-8-sig") as arq:
        return next(csv.DictReader(arq, delimiter=";"))


def _lista(app, cad):
    app.abas.select(app.aba_endpoints)
    linha = _amostra(cad)
    for i in range(65):
        app.banco.gravar(cad, dict(linha, external_id=f"TESTE-{i:03}"))
    app.var_ep_recurso.set(app._rotulo_combo_ep_recurso(k.RECURSO_REST[cad]))
    app._aplicar_filtros_endpoints()
    app.var_busca_dados.set("TESTE")
    app._listar_dados()
    app.update()
    grade = app.grade_dados
    grade.selection_set("TESTE-039")
    grade.focus("TESTE-039")
    grade.see("TESTE-039")
    grade.xview_moveto(.1)
    grade.focus_force()
    app.update()
    return grade


@pytest.mark.parametrize("cad", k.ORDEM)
def test_novo_pelo_menu_no_json_grava_antes_de_enviar_uma_vez(app, cad, monkeypatch):
    from simulador.api import Resposta

    app.abas.select(app.aba_endpoints)
    app.var_ep_recurso.set(app._rotulo_combo_ep_recurso(k.RECURSO_REST[cad]))
    app._aplicar_filtros_endpoints()
    app._alternar_painel_dir("json")
    app.update()
    titulo = app.painel_dir.cget("text")
    [novo] = [cmd for nome, cmd, habilitado, _ in app._itens_menu_acoes() if nome == "Novo registro" and habilitado]
    novo()
    ficha = _janela(app)
    assert app.focus_get() is ficha.entradas["external_id"]
    assert ficha.entradas["ativo"].get() == "1"
    assert not ficha.variaveis["enviar"].get()
    linha = dict(_amostra(cad), external_id="NOVO-001", ativo="1")
    for nome in ficha.entradas:
        ficha.variaveis[nome].set(linha[nome])
    ficha.variaveis["enviar"].set(True)
    envios = []

    class ErpFicticio:
        destino = "laboratorio"

        def obter_unitario(self, recurso, identificador):
            ids = {"filial": "1", "produto": "2"}
            return Resposta(200, {"id": ids[recurso] * 32})

        def consultar_saldo(self, **ids):
            return Resposta(200, {"itens": []})

        def criar_unitario(self, recurso, dados):
            with Banco(app.banco.caminho, inicializar=False) as outro:
                gravado = outro.obter(cad, "NOVO-001")
            envios.append((recurso, dados, gravado))
            return Resposta(201, {"external_id": "NOVO-001"})

    monkeypatch.setattr(app, "_cliente", lambda **kw: ErpFicticio())
    monkeypatch.setattr(app, "_em_fundo", lambda alvo: alvo())
    ficha.bt_gravar.invoke()
    app.update()
    assert not ficha.winfo_exists()
    [(recurso, dados, gravado)] = envios
    assert recurso == cad
    assert gravado["external_id"] == dados["external_id"] == "NOVO-001"
    assert gravado == app.banco.obter(cad, "NOVO-001")
    assert app.banco.contar(cad) == 1
    assert app._modo_painel_dir == "json"
    assert app.painel_dir.cget("text") == titulo
    assert app.focus_get() is app.grade_ep


@pytest.mark.parametrize("cad", k.ORDEM)
def test_cadastro_modal_unico_restaura_contexto_e_recusa_id_repetido(app, cad, monkeypatch):
    from tkinter import messagebox
    grade = _lista(app, cad)
    antes = grade.selection(), grade.focus(), grade.yview(), grade.xview()
    app._editar_dado()
    editar = _janela(app)
    app._editar_dado()
    assert _janela(app) is editar
    assert app.focus_get() in editar.entradas.values()
    assert editar.entradas["external_id"].instate(["disabled"])
    assert all("_" not in grade.heading(c)["text"] for c in k.colunas(cad))
    editar.variaveis["ativo"].set("0")
    editar.bt_gravar.invoke()
    app.update()
    assert not editar.winfo_exists()
    assert app.var_busca_dados.get() == "TESTE"
    assert antes == (grade.selection(), grade.focus(), grade.yview(), grade.xview())
    assert app.focus_get() is grade
    registro = app.banco.obter(cad, "TESTE-039")
    assert registro["ativo"] == "0"
    app._novo_dado()
    novo = _janela(app)
    for nome in novo.entradas:
        novo.variaveis[nome].set(registro[nome] or "")
    novo.variaveis["ativo"].set("1")
    novo.variaveis["enviar"].set(True)
    monkeypatch.setattr(app, "_executar_unitario_post", lambda *_: pytest.fail("envio em conflito"))
    alertas = []
    monkeypatch.setattr(messagebox, "showwarning", lambda titulo, *a, **kw: alertas.append(titulo))
    novo.bt_gravar.invoke()
    assert alertas == ["Código externo em uso"]
    assert novo.winfo_exists()
    assert app.banco.obter(cad, "TESTE-039") == registro
    novo.variaveis["enviar"].set(False)
    novo.variaveis["external_id"].set("TESTE-099")
    novo.bt_gravar.invoke()
    assert app.banco.obter(cad, "TESTE-099")["ativo"] == "1"
    assert app.banco.contar(cad) == 66


def test_novo_sem_codigo_ou_com_falha_sqlite_mantem_ficha_e_nao_envia(app, monkeypatch):
    import sqlite3
    from tkinter import messagebox

    avisos = []
    envios = []

    def avisar(titulo, texto, **kw):
        avisos.append((titulo, kw["parent"]))

    def falha(*args, **kw):
        raise sqlite3.OperationalError("escrita indisponível")

    monkeypatch.setattr(messagebox, "showwarning", avisar)
    monkeypatch.setattr(messagebox, "showerror", avisar)
    monkeypatch.setattr(app, "_executar_unitario_post", lambda *args: envios.append(args))
    app._formulario("vendedor", {"nome": "Rascunho"}, novo=True)
    ficha = _janela(app)
    ficha.variaveis["external_id"].set("  ")
    ficha.variaveis["enviar"].set(True)
    ficha.bt_gravar.invoke()
    assert avisos == [("Novo registro", ficha)]
    assert app.focus_get() is ficha.entradas["external_id"]
    ficha.variaveis["external_id"].set("V-01")
    with monkeypatch.context() as m:
        m.setattr(app.banco, "gravar_manual", falha)
        ficha.bt_gravar.invoke()
    assert avisos[-1] == ("Não foi possível gravar", ficha)
    assert _janela(app).entradas["nome"].get() == "Rascunho"
    assert app.banco.contar("vendedor") == 0 and not envios
    ficha.bt_gravar.invoke()
    assert app.banco.obter("vendedor", "V-01")["nome"] == "Rascunho"
    assert len(envios) == 1


@pytest.mark.parametrize("campo", ["filial_external_id", "produto_external_id", "external_id"])
def test_conflito_de_estoque_mantem_rascunho_e_nao_envia(app, monkeypatch, campo):
    from tkinter import messagebox

    avisos = []
    monkeypatch.setattr(messagebox, "showwarning", lambda titulo, texto, **kw: avisos.append((texto, kw["parent"])))
    monkeypatch.setattr(app, "_cliente", lambda **kw: pytest.fail("envio de estoque rejeitado"))
    novo = campo == "external_id"
    deposito = dict(_amostra("estoque"), external_id="DEPOSITO-1", filial_external_id="F1", produto_external_id="P1")
    if novo:
        with app.banco.con:
            app.banco.con.execute("INSERT INTO saldo_vinculo VALUES ('destino', 'F2', 'P2', 'OCUPADO')")
    else:
        app.banco.gravar("estoque", deposito)
        deposito = app.banco.obter("estoque", "DEPOSITO-1")
    app._formulario("estoque", deposito, novo=novo)
    ficha = _janela(app)
    ficha.variaveis[campo].set("OCUPADO")
    ficha.variaveis["saldo"].set("37")
    ficha.variaveis["enviar"].set(True)
    ficha.bt_gravar.invoke()
    assert _janela(app) is ficha and app.focus_get() is ficha.entradas[campo]
    [(texto, parent)] = avisos
    assert parent is ficha and texto and "OCUPADO" not in texto
    assert ficha.entradas["saldo"].get() == "37" and ficha.variaveis["enviar"].get()
    assert not app.banco.obter("estoque", "OCUPADO")
    if not novo:
        assert app.banco.obter("estoque", "DEPOSITO-1") == deposito
    ficha.variaveis["enviar"].set(False)
    ficha.variaveis[campo].set(deposito[campo])
    ficha.bt_gravar.invoke()
    assert not ficha.winfo_exists() and app.banco.obter("estoque", "DEPOSITO-1")["saldo"] == "37"


def test_conferencia_usa_rotulos_da_ficha_e_nao_envia_se_recusada(app, monkeypatch):
    from tkinter import messagebox

    avisos = []
    monkeypatch.setattr(messagebox, "askyesno", lambda t, msg, **kw: avisos.append((msg, kw)) or False)
    app._formulario("cliente", {"external_id": "CLI-1"}, novo=True)
    ficha = _janela(app)
    ficha.bt_gravar.invoke()
    [(mensagem, opcoes)] = avisos
    assert opcoes["parent"] is ficha and opcoes["default"] == "no"
    assert "Razão social" in mensagem and "Limite de crédito" in mensagem and "_" not in mensagem
    assert _janela(app) is ficha and app.banco.contar("cliente") == 0


@pytest.mark.parametrize("sair", ["esc", "cancelar", "fechar"])
def test_saida_confirma_apenas_ficha_alterada(app, monkeypatch, sair):
    from tkinter import messagebox
    grade = _lista(app, "forma_pagamento")
    respostas = []
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: respostas.append(kw["default"]) or len(respostas) == 2)

    def fechar(janela):
        if sair == "esc":
            janela.event_generate("<Escape>")
        elif sair == "cancelar":
            janela.bt_cancelar.invoke()
        else:
            janela.tk.call(janela.protocol("WM_DELETE_WINDOW"))
        app.update()

    app._editar_dado()
    janela = _janela(app)
    fechar(janela)
    assert not respostas and not janela.winfo_exists()
    app._editar_dado()
    janela = _janela(app)
    janela.variaveis["nome"].set("Rascunho")
    fechar(janela)
    assert _janela(app) is janela
    assert janela.entradas["nome"].get() == "Rascunho"
    fechar(janela)
    assert not janela.winfo_exists() and respostas == ["no", "no"]
    assert grade.selection() == ("TESTE-039",)
    assert app.banco.obter("forma_pagamento", "TESTE-039")["nome"] != "Rascunho"


@pytest.mark.parametrize("excluir", [False, True])
def test_conflito_externo_preserva_rascunho_e_permite_recarregar(app, monkeypatch, excluir):
    from tkinter import messagebox
    cad = "forma_pagamento"
    _lista(app, cad)
    app._editar_dado()
    ficha = _janela(app)
    ficha.variaveis["nome"].set("Rascunho")
    ficha.variaveis["enviar"].set(True)
    monkeypatch.setattr(app, "_executar_unitario_patch", lambda *_: pytest.fail("envio em conflito"))
    with Banco(app.banco.caminho) as outra:
        if excluir:
            outra.excluir(cad, "TESTE-039")
        else:
            outra.gravar(cad, dict(outra.obter(cad, "TESTE-039"), nome="Outro nome"))
        esperado = outra.obter(cad, "TESTE-039")
    respostas = iter([False, True])
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: next(respostas))
    ficha.bt_gravar.invoke()
    assert _janela(app) is ficha
    assert ficha.entradas["nome"].get() == "Rascunho"
    assert app.banco.obter(cad, "TESTE-039") == esperado
    ficha.bt_gravar.invoke()
    assert not ficha.winfo_exists()
    if excluir:
        assert not app.grade_dados.exists("TESTE-039")
        assert app.banco.obter(cad, "TESTE-039") is None
    else:
        assert _janela(app).entradas["nome"].get() == "Outro nome"


def test_empresa_apenas_em_janela_com_cancelamento_e_persistencia(app, monkeypatch):
    from tkinter import messagebox, ttk
    assert app.grade_empresas.winfo_viewable()

    def descendentes(w):
        for filho in w.winfo_children():
            yield filho
            yield from descendentes(filho)

    assert not any(isinstance(w, ttk.Entry) for w in descendentes(app.aba_empresa))
    app._formulario_empresa(nova=False)
    ficha = _janela(app)
    ficha.variaveis["intervalo_min"].set("21")
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    ficha.bt_cancelar.invoke()
    assert config.carregar().intervalo_min == 15
    app._formulario_empresa(nova=False)
    ficha = _janela(app)
    ficha.variaveis["intervalo_min"].set("21")
    ficha.bt_gravar.invoke()
    app.update()
    assert config.carregar().intervalo_min == 21
    assert app.focus_get() is app.grade_empresas
    assert app.grade_empresas.selection() == (config.chave_banco_perfil(app.empresa),)


@pytest.mark.parametrize("nova", [True, False])
def test_empresa_intervalo_invalido_preserva_a_ficha_e_o_perfil(app, nova, monkeypatch):
    from tkinter import messagebox

    avisos = []
    monkeypatch.setattr(messagebox, "showwarning", lambda titulo, texto, **kw: avisos.append((titulo, kw["parent"])))
    app._formulario_empresa(nova=nova)
    ficha = _janela(app)
    ficha.variaveis["conector_id"].set("teste")
    ficha.variaveis["auto"].set(True)
    for invalido in ("", "0", "-3", "texto", "1,5", "1_0", "9" * 22):
        ficha.variaveis["intervalo_min"].set(invalido)
        ficha.bt_gravar.invoke()
        assert _janela(app) is ficha
        assert avisos.pop() == ("Intervalo inválido", ficha)
        assert app.focus_get() is ficha.entradas["intervalo_min"]
        assert ficha.entradas["intervalo_min"].get() == invalido
        assert ficha.entradas["conector_id"].get() == "teste"
        assert config.carregar().intervalo_min == 15 and not app.automatico
    ficha.variaveis["intervalo_min"].set("20")
    ficha.bt_gravar.invoke()
    assert _janela(app) is ficha
    assert avisos.pop() == ("Conexão", ficha)
    assert app.focus_get() is ficha.entradas["chave"]
    ficha.variaveis["auto"].set(False)
    ficha.bt_gravar.invoke()
    assert not ficha.winfo_exists() and config.carregar().intervalo_min == 20


def test_empresas_homonimas_distinguem_destinos_sem_herdar_envio_automatico(app, monkeypatch):
    app._aplicar_empresa_erp({"empresa": {"cnpj": "11222333000181", "nome_fantasia": "Empresa Fictícia"}})
    ativo = config.chave_banco_perfil(app.empresa)
    outros = [
        dict(app.empresa.empresas_salvas[0], erp_url=url)
        for url in ("https://usuario:exemplo@erp.example.test:8443/teste?sigilo=1",
                    "https://erp.example.test:9443/ambiente-a", "https://erp.example.test:9443/ambiente-b")
    ]
    app.empresa.empresas_salvas.extend(outros)
    app._listar_empresas()
    nomes = [app.grade_empresas.set(p, "nome") for p in app.grade_empresas.get_children()]
    assert len(set(nomes)) == 4
    assert "erp.example.test:8443 · Empresa Fictícia" in nomes
    assert all("sigilo" not in nome and "usuario" not in nome and "ambiente-" not in nome for nome in nomes)
    app.var_envio_auto.set(True)
    app.empresa.envio_automatico = True
    app._aplicar_config_auto()
    app._agendar_proximo_envio_auto()
    tarefa = app._after_auto_id
    assert tarefa in app.tk.call("after", "info")
    monkeypatch.setattr(app, "_enviar", lambda **_: pytest.fail("envio no destino incorreto"))
    for perfil in (config.chave_perfil_salvo(outros[0]), ativo):
        app.grade_empresas.selection_set(perfil)
        app.update()
        assert config.chave_banco_perfil(app.empresa) == perfil
        assert not app.automatico and not app.var_envio_auto.get() and not config.carregar().envio_automatico
        assert app._after_auto_id is None and tarefa not in app.tk.call("after", "info")
        app._tique()


@pytest.mark.parametrize("sem_resultados", [True, False])
def test_troca_descarta_json_e_lote_mesmo_com_filtro_incompleto(app, monkeypatch, sem_resultados):
    app._aplicar_empresa_erp({"empresa": {"cnpj": "11222333000181", "nome_fantasia": "Empresa A"}})
    outra = dict(app.empresa.empresas_salvas[0], nome_fantasia="Empresa B", erp_url="https://b.example.test")
    destino = config.chave_perfil_salvo(outra)
    app.empresa.empresas_salvas.append(outra)
    app._listar_empresas()
    app.abas.select(app.aba_endpoints)
    app.grade_ep.selection_set("POST /v1/vendedores")
    app.update()
    app._alternar_painel_dir("json")
    app.var_ep_query.set("origem=A")
    app.txt_ep_corpo.delete("1.0", "end")
    corpo = '{"external_id":"VENDEDOR-DA-EMPRESA-A"}'
    app.txt_ep_corpo.insert("1.0", corpo)
    app.banco.registrar_operacao_rest("vendedor", "lote", "POST /v1/vendedores/lotes",
                                      "aguardando_confirmacao", 200, "lote-A")
    app._listar_hist()
    app.hist.selection_set("0")
    app._listar_endpoints()
    app.update()
    assert app.txt_ep_corpo.get("1.0", "end-1c") == corpo
    assert app.bt_confirmar_inativacao.winfo_manager() == "pack"
    app.var_data_de.set("31/12/")
    if sem_resultados:
        app.var_ep_busca.set("busca-sem-rota-correspondente")
    app.grade_empresas.selection_set(destino)
    app.update()
    assert config.chave_banco_perfil(app.empresa) == destino
    assert not app._historico_atual and not app.hist.get_children()
    assert not app.bt_confirmar_inativacao.winfo_manager() and not app._item_hist_selecionado()
    assert not app.var_ep_query.get() and "EMPRESA-A" not in app.txt_ep_corpo.get("1.0", "end")
    if sem_resultados:
        assert not app.grade_ep.selection() and app._endpoint_atual is None
        assert not app.lbl_ep_url.cget("text") and not app.txt_ep_corpo.get("1.0", "end-1c")
        assert app.bt_exec_ep.instate(["disabled"])
    else:
        assert app._endpoint_atual.id == "POST /v1/vendedores"
        assert json.loads(app.txt_ep_corpo.get("1.0", "end"))["external_id"].startswith("TST-")
        assert app.bt_exec_ep.instate(["!disabled"])
        app._geracao_endpoint -= 1  # callback de um perfil que já saiu
    monkeypatch.setattr(app, "_cliente", lambda **kw: pytest.fail("envio com seleção obsoleta"))
    app._executar_endpoint_selecionado()


def test_pendencia_em_delta_nao_indica_trava_e_conflito_de_saldo_termina_consulta(app, monkeypatch):
    from simulador.api import ClienteApi, Resposta
    from simulador.app import VERMELHO

    rota = "POST /v1/estoque/lotes"
    aviso = {"endpoint": rota, "status": "aviso", "http_status": 200}
    app._aplicar_progresso_live(aviso)
    assert "Pendências" in app.grade_ep.item(rota, "values")[3]
    app._aplicar_progresso_live(dict(aviso, estado_lote="aguardando_confirmacao"))
    assert "Trava 30%" in app.grade_ep.item(rota, "values")[3]

    def pendentes(banco, cad, *args, **kwargs):
        if cad == "estoque":
            raise ValueError("O código de um saldo já identifica outra filial ou outro produto.")
        return 0

    monkeypatch.setattr(app, "_ler_chave_ativa", lambda: "ficticia")
    monkeypatch.setattr(app, "_em_fundo", lambda alvo: alvo())
    monkeypatch.setattr(ClienteApi, "cursor", lambda *args: Resposta(200, {}))
    monkeypatch.setattr(Banco, "pendentes", pendentes)
    app._atualizar_log_e_pendencias()
    app._ler_fila()
    assert "conflito de saldo" in app.lbl_pendencias.cget("text")
    assert app.lbl_pendencias.cget("fg") == VERMELHO


def _selecionar_json(app, rota):
    app.grade_ep.selection_set(rota)
    app.update()
    app._alternar_painel_dir("json")


@pytest.fixture
def pagamentos(app, monkeypatch):
    from simulador.api import ClienteApi, Resposta

    cliente = ClienteApi("https://erp.example.invalid", "teste", "")
    codigos = {"PIX": "17", "DINHEIRO": "01", "BOLETO": "15", "CARTAO_DEBITO": "04", "CARTAO_CREDITO": "03"}
    formas = [{"codigo": c, "external_id": f"ERP-{c}", "tpag": t, "ativo": True} for c, t in codigos.items()]
    listas = {"/formas-pagamento": {"itens": formas, "tem_mais": False},
              "/prazos-pagamento": {"itens": [], "tem_mais": False}}
    chamadas = []

    def chamar(metodo, caminho, corpo=None, **kwargs):
        chamadas.append((metodo, caminho, corpo))
        if metodo == "GET":
            return Resposta(200, listas[caminho.split("?")[0]])
        return Resposta(201, corpo)

    monkeypatch.setattr(cliente, "_chamar", chamar)
    monkeypatch.setattr(app, "_cliente", lambda **kw: cliente)
    monkeypatch.setattr(app, "_em_fundo", lambda alvo: alvo())
    app.abas.select(app.aba_endpoints)
    return listas, chamadas


def _consultar_pagamentos(app):
    for recurso in ("formas-pagamento", "prazos-pagamento"):
        _selecionar_json(app, f"GET /v1/{recurso}")
        app.bt_exec_ep.invoke()
        app._ler_fila()


@pytest.mark.parametrize("rota", [
    "POST /v1/formas-pagamento", "POST /v1/formas-pagamento/lotes", "PUT /v1/formas-pagamento/{id}",
])
def test_exemplo_avulso_ocupado_nao_envia_e_preserva_edicao_manual(app, pagamentos, rota):
    _, chamadas = pagamentos
    _consultar_pagamentos(app)
    assert len(chamadas) == 2
    _selecionar_json(app, rota)
    assert "Todos os códigos" in app.txt_ep_resp.get("1.0", "end")
    assert json.loads(app.txt_ep_corpo.get("1.0", "end")) == {}
    app.bt_exec_ep.invoke()
    assert len(chamadas) == 2
    assert app._historico_atual[0]["status"] == "nao_aplicavel"
    assert app._historico_atual[0]["http_status"] is None
    corpo = {"external_id": "MANUAL", "codigo": "PIX", "nome": "Exemplo preenchido pelo operador"}
    if rota.endswith("/lotes"):
        corpo = {"registros": [corpo], "modo": "delta"}
    app.txt_ep_corpo.delete("1.0", "end")
    app.txt_ep_corpo.insert("1.0", json.dumps(corpo))
    if "{id}" in rota:
        app.var_ep_param1.set("ext:MANUAL")
    app.var_ep_query.set("teste=1")
    app._publicar_evento(("sinal", (True, "Conectado")))
    app._ler_fila()
    app.update()
    app.bt_exec_ep.invoke()
    caminho = rota.split("/v1")[1].replace("{id}", "ext:MANUAL")
    assert len(chamadas) == 3
    assert chamadas[-1] == (rota.split()[0], caminho + "?teste=1", corpo)


@pytest.mark.parametrize("tipo", ["pix_livre", "boleto_livre", "prazo"])
def test_exemplo_avulso_disponivel_dispara_so_a_rota_escolhida_uma_vez(app, pagamentos, tipo):
    listas, chamadas = pagamentos
    if tipo != "prazo":
        codigo = tipo.split("_")[0].upper()
        formas = listas["/formas-pagamento"]["itens"]
        formas[:] = [f for f in formas if f["codigo"] != codigo]
    _consultar_pagamentos(app)
    caminho = "/prazos-pagamento" if tipo == "prazo" else "/formas-pagamento"
    _selecionar_json(app, f"POST /v1{caminho}")
    corpo = json.loads(app.txt_ep_corpo.get("1.0", "end"))
    assert corpo["external_id"].startswith("TST-")
    if tipo == "prazo":
        assert corpo["forma_external_id"] == "ERP-PIX"
    else:
        assert corpo["codigo"] == codigo
    app.bt_exec_ep.invoke()
    app._ler_fila()
    app.bt_exec_ep.invoke()
    assert chamadas[2:] == [("POST", caminho, corpo)]


@pytest.mark.parametrize("situacao", ["ausente", "paginada", "filtrada", "outro_perfil"])
def test_exemplo_avulso_sem_consultas_completas_do_perfil_nao_envia(app, pagamentos, situacao):
    listas, chamadas = pagamentos
    listas["/formas-pagamento"]["itens"].clear()
    if situacao == "paginada":
        listas["/prazos-pagamento"]["tem_mais"] = True
    if situacao != "ausente":
        _consultar_pagamentos(app)
    if situacao == "filtrada":
        _selecionar_json(app, "GET /v1/formas-pagamento")
        app.var_ep_query.set("incluir_inativos=true&cursor=SEGUNDA")
        app.bt_exec_ep.invoke()
        app._ler_fila()
    if situacao == "outro_perfil":
        app.empresa.conector_id = "outro"
        app._trocar_banco_perfil()
    _selecionar_json(app, "POST /v1/formas-pagamento")
    app.bt_exec_ep.invoke()
    assert "GET /v1/prazos-pagamento" in app.txt_ep_resp.get("1.0", "end")
    assert all(metodo == "GET" for metodo, _, _ in chamadas)


def test_resposta_antiga_nao_substitui_consulta_recente_nem_edicao_em_outra_rota(app, pagamentos, monkeypatch):
    listas, chamadas = pagamentos
    _selecionar_json(app, "GET /v1/prazos-pagamento")
    app.bt_exec_ep.invoke()
    app._ler_fila()
    _selecionar_json(app, "GET /v1/formas-pagamento")
    fila = []
    monkeypatch.setattr(app, "_em_fundo", fila.append)
    app.bt_exec_ep.invoke()
    app.bt_exec_ep.invoke()
    _selecionar_json(app, "POST /v1/vendedores")
    app.txt_ep_corpo.delete("1.0", "end")
    app.txt_ep_corpo.insert("1.0", '{"nome":"Em edição"}')
    fila.pop()()  # A resposta mais nova chega primeiro, com os cinco códigos ocupados.
    app._ler_fila()
    listas["/formas-pagamento"] = {"itens": [], "tem_mais": False}
    fila.pop()()
    app._ler_fila()
    app.update()
    assert app.txt_ep_corpo.get("1.0", "end-1c") == '{"nome":"Em edição"}'
    _selecionar_json(app, "POST /v1/formas-pagamento")
    app.bt_exec_ep.invoke()
    assert not fila and all(metodo == "GET" for metodo, _, _ in chamadas)
    assert "Todos os códigos" in app.txt_ep_resp.get("1.0", "end")


def test_troca_limpa_carga_completa_e_automatico_envia_apenas_delta(app, monkeypatch):
    from tkinter import messagebox
    from simulador.api import Sincronizador

    app._aplicar_empresa_erp({"empresa": {"cnpj": "11222333000181", "nome_fantasia": "Empresa A"}})
    outra = dict(app.empresa.empresas_salvas[0], nome_fantasia="Empresa B", erp_url="https://b.example.test")
    destino = config.chave_perfil_salvo(outra)
    config.gravar_chave(destino, "ficticia")
    app.empresa.empresas_salvas.append(outra)
    app._listar_empresas()
    app.chk_carga_completa_bap.invoke()
    assert app.var_carga_completa_bap.get() and app.faixa_aviso_completa.winfo_manager() == "pack"
    app.grade_empresas.selection_set(destino)
    app.update()
    assert config.chave_banco_perfil(app.empresa) == destino
    assert not app.var_carga_completa_bap.get() and not app.faixa_aviso_completa.winfo_manager()
    app.bt_editar_conexao.invoke()
    ficha = _janela(app)
    ficha.variaveis["auto"].set(True)
    ficha.bt_gravar.invoke()
    app.update()
    assert app.automatico

    envios = []
    def rodada(sinc, modo):
        envios.append((sinc.banco.caminho, modo))
        return {"parados": []}

    monkeypatch.setattr(Sincronizador, "rodada", rodada)
    monkeypatch.setattr(app, "_em_fundo", lambda alvo: alvo())
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: pytest.fail("confirmação no temporizador"))
    # Mesmo se a opção voltar a ser marcada em B, ela vale só para um envio manual.
    app.chk_carga_completa_bap.invoke()
    app._tique()
    assert envios == [(app.banco.caminho, "delta")]
    monkeypatch.setattr(messagebox, "askyesno", lambda titulo, *_: titulo == "Confirmar carga completa")
    app._enviar()
    assert envios == [(app.banco.caminho, "delta"), (app.banco.caminho, "completo")]


def test_editar_perfil_sem_chave_mantem_a_base_e_o_rascunho_nao_conecta(app, monkeypatch):
    from tkinter import messagebox

    app._aplicar_empresa_erp({"empresa": {"cnpj": "11222333000181", "nome_fantasia": "Empresa Fictícia"}})
    banco = app.banco.caminho
    config.gravar_chave(config.chave_banco_perfil(app.empresa), "ficticia")
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    app.bt_editar_conexao.invoke()
    ficha = _janela(app)
    [ajuda] = ficha.corpo.grid_slaves(row=11)
    assert "manter a chave salva" in ajuda.cget("text")
    ficha.variaveis["erp_url"].set("https://outro.example.test")
    assert "chave salva" not in ajuda.cget("text")
    ficha.bt_cancelar.invoke()
    app._limpar_chave()
    app._formulario_empresa(nova=False)
    ficha = _janela(app)
    assert ficha.bt_gravar.cget("text") == "Salvar configurações"
    ficha.variaveis["intervalo_min"].set("17")
    ficha.bt_gravar.invoke()
    assert app.banco.caminho == banco and app.empresa.empresa_conectada
    assert config.carregar().intervalo_min == 17

    destino = config.Empresa(erp_url="https://teste.exemplo.invalid")
    config.gravar_chave(config.chave_banco_perfil(destino), "ficticia")
    app._formulario_empresa(nova=False)
    ficha = _janela(app)
    ficha.variaveis["erp_url"].set(destino.erp_url)
    assert ficha.bt_gravar.cget("text") == "Abrir rascunho"
    monkeypatch.setattr(app, "_conectar_empresa_erp", lambda *_: pytest.fail("conexão indevida"))
    with monkeypatch.context() as m:
        m.delenv("PYTEST_CURRENT_TEST", raising=False)
        ficha.bt_gravar.invoke()
    assert not ficha.winfo_exists()
    assert app.banco.caminho != banco and not app.empresa.empresa_conectada
    assert "Rascunho local aberto" in app.lbl_empresa_status.cget("text")


def test_fechar_ficha_libera_observadores_e_apaga_chave_digitada(app, monkeypatch):
    from tkinter import messagebox

    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    app.bt_nova_empresa.invoke()
    ficha = _janela(app)
    ficha.variaveis["chave"].set("exemplo")
    ficha.bt_cancelar.invoke()
    assert not ficha.variaveis["chave"].get()
    assert not any(ficha.variaveis[n].trace_info() for n in ("chave", "erp_url", "conector_id"))


def test_chave_legada_nao_atravessa_portas_do_mesmo_host(app, monkeypatch):
    from tkinter import messagebox

    app._aplicar_empresa_erp({"empresa": {"cnpj": "11222333000181", "nome_fantasia": "Empresa Fictícia"}})
    legado = app._perfil_ativo_id()
    config.gravar_chave(legado, "do-legado")
    assert app._ler_chave_ativa() == "do-legado"
    outra = dict(app.empresa.empresas_salvas[0], erp_url=app.empresa.erp_url + ":8443")
    app.empresa.empresas_salvas.append(outra)
    app._listar_empresas()
    assert not app._ler_chave_ativa()
    app.grade_empresas.selection_set(config.chave_perfil_salvo(outra))
    app.update()
    assert not app._ler_chave_ativa()
    config.gravar_chave(config.chave_banco_perfil(app.empresa), "do-destino")
    assert app._ler_chave_ativa() == "do-destino"
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    app._limpar_chave()
    assert not app._ler_chave_ativa() and config.ler_chave(legado) == "do-legado"


def test_intervalo_legado_invalido_nao_ativa_temporizador_de_um_minuto(app):
    app.empresa.intervalo_min = 0
    app.empresa.envio_automatico = True
    app.var_envio_auto.set(True)
    app._aplicar_config_auto()
    app._agendar_proximo_envio_auto()
    assert not app.automatico and not app.var_envio_auto.get()
    assert app._after_auto_id is None and "Corrija o intervalo" in app.lbl_empresa_status.cget("text")


def test_cliente_ultimo_campo_visivel_e_fechamento_da_principal_bloqueado(app):
    _lista(app, "cliente")
    app._editar_dado()
    ficha = _janela(app)
    ficha.variaveis["razao_social"].set("Cliente em edição")
    app.tk.call(app.protocol("WM_DELETE_WINDOW"))
    assert _janela(app) is ficha
    for campo in (list(ficha.entradas.values())[-1], ficha.entradas["ativo"]):
        campo.focus_force()
        app.update()
        assert campo.winfo_rooty() >= ficha.tela.winfo_rooty()
        assert campo.winfo_rooty() + campo.winfo_height() <= ficha.rodape.winfo_rooty()
        assert ficha.bt_gravar.winfo_viewable() and ficha.bt_cancelar.winfo_viewable()


def test_produto_referencias_opcionais_editar_remover_e_enviar_patch(app, monkeypatch):
    from tkinter import messagebox

    grade = _lista(app, "produto")
    produto = {
        "external_id": "TESTE-039", "sku": "SKU-TESTE", "nome": "Produto fictício", "unidade": "UN",
        "referencia_1": "A", "marca_referencia_1": "Uma",
        "referencia_2": "B", "marca_referencia_2": "Duas",
        "referencia_3": "C", "marca_referencia_3": "Três",
    }
    app.banco.gravar("produto", produto)
    app._editar_dado()
    ficha = _janela(app)
    refs = ficha.referencias
    assert not refs.linhas
    for campo in ("aplicacao", "similares"):
        assert ficha.entradas[campo].winfo_width() > 2 * ficha.entradas["sku"].winfo_width()
    assert "referencia_4" not in ficha.entradas and "referencias_adicionais" not in ficha.entradas
    assert "referencias_adicionais" in grade["columns"]
    refs.bt_adicionar.invoke()
    app.update()
    numero, codigo, marca, remover = refs.linhas[0]
    assert str(numero.cget("text")) == "4"
    assert app.focus_get() is codigo
    assert remover.cget("text") == "Excluir"
    assert codigo.tk_focusNext() is marca and marca.tk_focusNext() is remover
    assert remover.tk_focusNext() is refs.bt_adicionar
    assert ficha.tela.winfo_rooty() <= codigo.winfo_rooty() < ficha.rodape.winfo_rooty()
    codigo.insert(0, "D-004")
    marca.insert(0, 'Marca "Á"')
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: False)
    ficha.bt_cancelar.invoke()
    assert _janela(app) is ficha
    ficha.bt_gravar.invoke()
    assert not ficha.winfo_exists()
    registro = app.banco.obter("produto", "TESTE-039")
    adicionais = [{"codigo": "D-004", "marca_nome": 'Marca "Á"'}]
    assert json.loads(registro["referencias_adicionais"]) == adicionais
    assert "marca_nome" not in grade.set("TESTE-039", "referencias_adicionais")
    assert "D-004" in grade.set("TESTE-039", "referencias_adicionais")
    app._editar_dado()
    ficha = _janela(app)
    _, codigo, marca, remover = ficha.referencias.linhas[0]
    assert (codigo.get(), marca.get()) == ("D-004", 'Marca "Á"')
    remover.invoke()
    app.update()
    assert app.focus_get() is ficha.referencias.bt_adicionar
    assert not ficha.referencias.linhas and not ficha.referencias.bt_adicionar.instate(("disabled",))
    envios = []
    monkeypatch.setattr(app, "_executar_unitario_patch", lambda *args: envios.append(args))
    ficha.variaveis["enviar"].set(True)
    ficha.bt_gravar.invoke()
    [(cad, chave, dados, campos)] = envios
    assert (cad, chave, campos) == ("produto", "TESTE-039", {"referencias_adicionais"})
    payload, erros = k.para_payload_unitario(cad, dados, campos_alterados=campos)
    assert not erros
    assert payload["referencias"] == [
        {"codigo": produto[f"referencia_{n}"], "marca_nome": produto[f"marca_referencia_{n}"]}
        for n in range(1, 4)
    ]
    assert not app.banco.obter("produto", chave)["referencias_adicionais"]


def test_referencia_invalida_bloqueia_gravacao_pelo_numero_visual_e_mantem_foco(app, monkeypatch):
    from tkinter import messagebox

    _lista(app, "produto")
    original = dict(app.banco.obter("produto", "TESTE-039"), referencias_adicionais="")
    app.banco.gravar("produto", original)
    app._editar_dado()
    ficha = _janela(app)
    refs = ficha.referencias
    avisos = []
    monkeypatch.setattr(messagebox, "showwarning", lambda titulo, texto, **kw: avisos.append((texto, kw["parent"])))
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: pytest.fail("confirmação genérica indevida"))
    refs.bt_adicionar.invoke()
    refs.bt_adicionar.invoke()
    app.update()
    numero, codigo, marca, _ = refs.linhas[1]
    assert app.focus_get() is codigo and str(numero.cget("text")) == "5"
    assert refs.linhas[0][-1].tk_focusNext() is codigo
    for cod, nome, campo in (("", "Marca", codigo), ("---", "", codigo), ("A" * 31, "", codigo),
                             ("REF", "M" * 121, marca), ("REF", "M\x00", marca)):
        codigo.delete(0, "end")
        marca.delete(0, "end")
        codigo.insert(0, cod)
        marca.insert(0, nome)
        ficha.tela.yview_moveto(0)
        app.update()
        ficha.bt_gravar.invoke()
        assert _janela(app) is ficha
        aviso, janela = avisos.pop()
        assert "Referência 5" in aviso and janela is ficha and app.focus_get() is campo
        assert ficha.tela.winfo_rooty() <= campo.winfo_rooty()
        assert campo.winfo_rooty() + campo.winfo_height() <= ficha.rodape.winfo_rooty()
        assert app.banco.obter("produto", "TESTE-039")["referencias_adicionais"] == ""
    refs.linhas[0][-1].invoke()
    app.update()
    assert app.focus_get() is codigo and str(numero.cget("text")) == "4"
    marca.delete(0, "end")
    marca.insert(0, "Marca")
    ficha.bt_gravar.invoke()
    assert not ficha.winfo_exists()
    assert json.loads(app.banco.obter("produto", "TESTE-039")["referencias_adicionais"]) == [
        {"codigo": "REF", "marca_nome": "Marca"},
    ]


def test_repara_somente_o_par_legado_invalido_sem_substituir_a_lista(app, monkeypatch):
    from tkinter import messagebox

    _lista(app, "produto")
    pares = [{"codigo": c, "marca_nome": m} for c, m in (("A", "Uma"), ("", "Duas"), ("C", "Três"))]
    original = json.dumps(pares, indent=2)
    app.banco.gravar("produto", dict(app.banco.obter("produto", "TESTE-039"), referencias_adicionais=original))
    app._editar_dado()
    ficha = _janela(app)
    refs = ficha.referencias
    assert refs.get() == original and len(refs.linhas) == 3
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: pytest.fail("substituição indevida"))
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **kw: None)
    ficha.bt_gravar.invoke()
    assert _janela(app) is ficha and app.focus_get() is refs.linhas[1][1]
    assert app.banco.obter("produto", "TESTE-039")["referencias_adicionais"] == original
    refs.linhas[1][1].insert(0, "B")
    ficha.bt_gravar.invoke()
    assert not ficha.winfo_exists()
    pares[1]["codigo"] = "B"
    assert json.loads(app.banco.obter("produto", "TESTE-039")["referencias_adicionais"]) == pares


def test_produto_abre_trinta_e_duas_referencias_sem_alterar_json_ao_gravar_outro_campo(app):
    _lista(app, "produto")
    adicionais = [{"marca_nome": f"Marca {i}", "codigo": f"COD-{i}"} for i in range(4, 33)]
    original = json.dumps(adicionais, indent=2)
    dados = {
        "external_id": "TESTE-039", "sku": "SKU-TESTE", "nome": "Produto fictício", "unidade": "UN",
        "referencias_adicionais": original,
    }
    for i in range(1, 4):
        dados[f"referencia_{i}"] = f"COD-{i}"
        dados[f"marca_referencia_{i}"] = f"Marca {i}"
    app.banco.gravar("produto", dados)
    app._editar_dado()
    ficha = _janela(app)
    refs = ficha.referencias
    assert len(refs.linhas) == 29 and refs.bt_adicionar.instate(("disabled",))
    ultimo_numero, ultimo_codigo, _, _ = refs.linhas[-1]
    assert str(ultimo_numero.cget("text")) == "32" and ultimo_codigo.get() == "COD-32"
    ultimo_codigo.focus_force()
    app.update()
    assert ficha.tela.winfo_rooty() <= ultimo_codigo.winfo_rooty()
    assert ultimo_codigo.winfo_rooty() + ultimo_codigo.winfo_height() <= ficha.rodape.winfo_rooty()
    ficha.variaveis["nome"].set("Produto corrigido")
    ficha.bt_gravar.invoke()
    assert not ficha.winfo_exists()
    assert app.banco.obter("produto", "TESTE-039")["referencias_adicionais"] == original


def test_lista_invalida_so_e_substituida_apos_confirmar_e_gravar(app, monkeypatch):
    from tkinter import messagebox

    _lista(app, "produto")
    original = dict(app.banco.obter("produto", "TESTE-039"), referencias_adicionais="[{")
    app.banco.gravar("produto", original)
    app._editar_dado()
    ficha = _janela(app)
    refs = ficha.referencias
    respostas = iter([False, True])
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: next(respostas))
    refs.bt_adicionar.invoke()
    assert refs.get() == "[{" and not refs.linhas
    refs.bt_adicionar.invoke()
    refs.linhas[0][1].insert(0, "CORRIGIDA")
    assert app.banco.obter("produto", "TESTE-039")["referencias_adicionais"] == "[{"
    ficha.bt_gravar.invoke()
    assert not ficha.winfo_exists()
    atual = app.banco.obter("produto", "TESTE-039")
    assert k.ler_referencias_adicionais(atual["referencias_adicionais"])[0]["codigo"] == "CORRIGIDA"


def _pasta_csv_teste(pasta, *, legado=False):
    pasta.mkdir()
    for cad in k.ORDEM:
        linha = _amostra(cad)
        if legado and cad == "produto":
            linha.pop("referencias_adicionais", None)
        with (pasta / f"{cad}.csv").open("w", encoding="utf-8", newline="") as arq:
            escrita = csv.DictWriter(arq, fieldnames=list(linha), delimiter=";")
            escrita.writeheader()
            escrita.writerow(linha)
    return pasta


@pytest.mark.parametrize("manual", [True, False])
@pytest.mark.parametrize("falha", ["estoque", "ignoradas"])
def test_pasta_interrompida_mostra_motivo_e_preserva_dados_e_destino(app, monkeypatch, tmp_path, manual, falha):
    from tkinter import messagebox

    pasta = _pasta_csv_teste(tmp_path / "entrada", legado=not manual)
    anterior = config.carregar().pasta_mockup
    avisos = []
    monkeypatch.setattr(messagebox, "showwarning", lambda titulo, texto, **kw: avisos.append((texto, kw["parent"])))
    monkeypatch.setattr(app, "_cliente", lambda **kw: pytest.fail("envio de carga parcial"))
    if falha == "estoque":
        app.banco.gravar("estoque", dict(_amostra("estoque"), produto_external_id="OUTRO"))
    else:
        # Linhas vazias passam pela conferência, mas o importador contabiliza as ignoradas.
        with (pasta / "vendedor.csv").open("a", encoding="utf-8") as arq:
            arq.write(";;;\n;;;\n")
    if manual:
        jan = app._carregar_pasta_csv(pasta)
        assert jan._relatorio_csv["ok"]
        jan._bt_confirmar.invoke()
        assert jan.winfo_exists() and app.grab_current() is jan
        assert app.abas.select() == str(app.aba_empresa)
        assert app.empresa.pasta_mockup == app.vars["pasta_mockup"].get() == anterior
    else:
        app.empresa.pasta_mockup = str(pasta)
        app._importar_pasta()
    [(texto, parent)] = avisos
    assert parent is (jan if manual else app)
    assert texto in app.lbl_empresa_status.cget("text") and texto in app._eventos_sessao[-1]
    assert config.carregar().pasta_mockup == anterior
    assert not app.banco.contar("filial") and not app.banco.contar("cliente")
    if falha == "ignoradas":
        assert "2 linhas ignoradas" in texto and "vendedor.csv" in texto
    else:
        assert "OUTRO" not in texto
        assert app.banco.linhas("estoque")[0]["produto_external_id"] == "OUTRO"


def test_arquivo_removido_apos_conferencia_exige_nova_verificacao(app, tmp_path, monkeypatch):
    from tkinter import messagebox

    pasta = _pasta_csv_teste(tmp_path / "entrada")
    app.empresa.pasta_mockup = str(_pasta_csv_teste(tmp_path / "outra"))
    jan = app._carregar_pasta_csv(pasta)
    assert jan._relatorio_csv["ok"]
    app._importar_inicial(app._geracao_perfil)
    assert not any(app.banco.contar(cad) for cad in k.ORDEM)
    avisos = []
    monkeypatch.setattr(messagebox, "showwarning", lambda _, texto, **kw: avisos.append(texto))
    estoque = pasta / "estoque.csv"
    original = estoque.read_bytes()
    estoque.unlink()
    jan._bt_confirmar.invoke()
    assert jan.winfo_exists() and "mudaram" in avisos[0]
    assert not any(app.banco.contar(cad) for cad in k.ORDEM)
    estoque.write_bytes(original)
    jan._bt_confirmar.invoke()
    assert not jan.winfo_exists() and app.abas.select() == str(app.aba_endpoints)
    assert all(app.banco.contar(cad) == 1 for cad in k.ORDEM)
    assert config.carregar().pasta_csv == pasta


def test_carga_inicial_incompleta_informa_arquivo_ausente_e_nao_grava(app, monkeypatch, tmp_path):
    from tkinter import messagebox

    pasta = _pasta_csv_teste(tmp_path / "legado", legado=True)
    (pasta / "cliente.csv").unlink()
    app.empresa.pasta_mockup = str(pasta)
    avisos = []
    monkeypatch.setattr(messagebox, "showwarning", lambda _, texto, **kw: avisos.append(texto))
    app._importar_inicial(app._geracao_perfil)
    assert "cliente.csv" in avisos[0]
    assert not any(app.banco.contar(cad) for cad in k.ORDEM)


def test_carga_inicial_pendente_nao_importa_apos_inclusao_ou_troca_de_perfil(app, monkeypatch, tmp_path):
    importacoes = []
    monkeypatch.setattr(app, "_importar_pasta", lambda: importacoes.append(app.banco.caminho))
    app.empresa.pasta_mockup = str(tmp_path)
    geracao = app._geracao_perfil
    app._importar_inicial(geracao)
    assert importacoes == [app.banco.caminho]
    app.banco.gravar_manual("vendedor", {"external_id": "PRIMEIRO"}, None)
    app._importar_inicial(geracao)
    app.empresa.conector_id = "outro"
    app._trocar_banco_perfil()
    app._importar_inicial(geracao)
    assert len(importacoes) == 1


@pytest.mark.parametrize("conflito", [False, True])
def test_mudanca_de_perfil_durante_confirmacao_nao_grava_em_outra_base(app, monkeypatch, conflito):
    from tkinter import messagebox
    _lista(app, "forma_pagamento")
    app._editar_dado()
    ficha = _janela(app)
    if conflito:
        app.banco.inativar("forma_pagamento", "TESTE-039")
        ficha.variaveis["nome"].set("Rascunho")
    else:
        ficha.variaveis["nome"].set("")
    caminho = app.banco.caminho
    antes = app.banco.obter("forma_pagamento", "TESTE-039")

    def trocar(*a, **kw):
        app.empresa.conector_id = "outro"
        app._trocar_banco_perfil()
        return True

    avisos = []
    monkeypatch.setattr(messagebox, "askyesno", trocar)
    monkeypatch.setattr(messagebox, "showwarning", lambda titulo, *a, **kw: avisos.append(titulo))
    ficha.bt_gravar.invoke()
    assert avisos == ["Empresa alterada"]
    assert ficha.winfo_exists()
    assert app.banco.contar("forma_pagamento") == 0
    with Banco(caminho) as original:
        assert original.obter("forma_pagamento", "TESTE-039") == antes


@pytest.mark.parametrize("acao", [
    "_excluir_dado", "_inativar_dado", "_reiniciar_sincronizacao", "_limpar_chave",
    "_carregar_pasta_csv", "_exportar_csv", "_exportar_historico_txt", "_confirmar_inativacao",
])
def test_confirmacao_ou_seletor_de_arquivo_nao_muda_o_perfil_de_destino(app, monkeypatch, tmp_path, acao):
    from tkinter import filedialog, messagebox, simpledialog

    cad = "vendedor"
    _lista(app, cad)
    origem = app.banco.caminho
    app.banco.registrar_operacao_rest(cad, "lote", "POST /v1/vendedores/lotes", "aguardando_confirmacao", 200, "lote-perfil")
    app._listar_hist()
    app.hist.selection_set("0")
    pasta = tmp_path / "exportacao"
    pasta.mkdir()
    avisos = []

    def trocar(retorno):
        def confirmar(*args, **kwargs):
            app.empresa.conector_id = "outro"
            app._trocar_banco_perfil()
            app.banco.gravar(cad, {"external_id": "TESTE-039", "nome": "Outro perfil"})
            app.banco.salvar_cursor_recebimento("outro", "pedidos", "2026-12-10T12:00:00Z", None, 1)
            return retorno
        return confirmar

    monkeypatch.setattr(messagebox, "showwarning", lambda titulo, *a, **kw: avisos.append(titulo))
    monkeypatch.setattr(messagebox, "askyesno", trocar(True))
    monkeypatch.setattr(filedialog, "askdirectory", trocar(str(pasta)))
    monkeypatch.setattr(filedialog, "asksaveasfilename", trocar(str(pasta / "log.txt")))
    monkeypatch.setattr(simpledialog, "askstring", trocar("teste"))
    monkeypatch.setattr(config, "remover_chave", lambda *a, **kw: pytest.fail("chave de outro perfil"))
    monkeypatch.setattr(app, "_cliente", lambda *a, **kw: pytest.fail("envio em outro perfil"))
    getattr(app, acao)()
    assert avisos == ["Empresa alterada"]
    assert app.banco.caminho != origem
    assert app.banco.obter(cad, "TESTE-039")["ativo"] == "1"
    assert app.banco.tem_estado_sincronizacao()
    assert not list(pasta.iterdir())


def test_nova_empresa_sem_chave_recupera_rascunho_da_origem_sem_conectar(app, monkeypatch):
    app.banco.gravar("filial", {"external_id": "RASCUNHO"})
    caminho = app.banco.caminho
    app._aplicar_empresa_erp({"empresa": {"cnpj": "11222333000181", "nome_fantasia": "Empresa Fictícia"}})
    ativo = config.chave_banco_perfil(app.empresa)
    app.banco.gravar("filial", {"external_id": "SOMENTE-EMPRESA"})
    monkeypatch.setattr(app, "_conectar_empresa_erp", lambda *_: pytest.fail("conexão indevida"))
    app._formulario_empresa(nova=True)
    ficha = _janela(app)
    [ajuda] = ficha.corpo.grid_slaves(row=11)
    assert "mockup-data" in ajuda.cget("text") and "chave" not in ajuda.cget("text").lower()
    ficha.bt_gravar.invoke()
    app.update()
    assert not app.empresa.empresa_conectada and not app.automatico
    assert app.banco.caminho == caminho
    assert app.banco.obter("filial", "RASCUNHO")
    assert not app.banco.obter("filial", "SOMENTE-EMPRESA")
    app.grade_empresas.selection_set(ativo)
    app.update()
    assert app.banco.obter("filial", "SOMENTE-EMPRESA")


def test_log_separa_nao_aplicavel_e_exibe_motivo_sem_http(app, monkeypatch, tmp_path):
    from tkinter import filedialog, messagebox
    from simulador import endpoints as ep
    from simulador.app import AZUL_NOITE, VERMELHO

    app.abas.select(app.aba_endpoints)
    registrar = app.banco.registrar_operacao_rest
    codigos = ("PIX", "BOLETO", "DINHEIRO", "CARTAO_DEBITO", "CARTAO_CREDITO")
    formas = {"itens": [{"codigo": codigo} for codigo in codigos]}
    motivo = ep.planejar_pagamento(formas, {"itens": []}, "TESTE").impedimento_forma
    assert motivo == "Todos os códigos de forma de pagamento estão em uso."
    registrar("formas-pagamento", "simulacao_get", "GET /v1/formas-pagamento", "ok", 200)
    registrar("formas-pagamento", "simulacao_post", "POST /v1/formas-pagamento", "nao_aplicavel", detalhe=motivo)
    registrar("prazos-pagamento", "simulacao_get", "GET /v1/prazos-pagamento", "falhou", 500, detalhe="Falha")
    app._limpar_filtros_endpoints()
    app.update()
    resumo = app.lbl_live_status.cget("text")
    for esperado in ("1 OK", "0 alerta", "1 erro", "1 não aplicável"):
        assert esperado in resumo
    por_status = {app.hist.item(i, "values")[4]: i for i in app.hist.get_children()}
    item = por_status["Não aplicável"]
    assert app.hist.item(item, "values")[3] == ""
    app.hist.selection_set(item)
    app.update()
    assert app.lbl_erro_log.cget("text") == motivo
    assert str(app.lbl_erro_log.cget("fg")) == AZUL_NOITE
    detalhes = []
    monkeypatch.setattr(messagebox, "showinfo", lambda titulo, texto: detalhes.append((titulo, texto)))
    app._ver_erros(None)
    assert detalhes == [("Detalhes · Não aplicável", motivo)]
    app.hist.selection_set(por_status["Falhou"])
    app.update()
    assert str(app.lbl_erro_log.cget("fg")) == VERMELHO
    assert "Falha" in app.lbl_erro_log.cget("text")
    destino = tmp_path / "historico.txt"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: str(destino))
    app._exportar_historico_txt()
    exportado = destino.read_text(encoding="utf-8")
    assert "Não aplicáveis      : 1" in exportado
    assert "Total com erro      : 1" in exportado
    assert "- | Não aplicável" in exportado and motivo in exportado


def test_nova_simulacao_separa_base_sem_vinculo_ou_envio(app, tmp_path, monkeypatch):
    pasta = _pasta_csv_teste(tmp_path / "atual")
    anterior = Path(app.banco.caminho)
    produto = _amostra("produto")
    antigo = "THA-PRO-" + produto["sku"]
    app.banco.gravar("produto", dict(produto, external_id=antigo))
    app.banco.registrar_operacao_rest("produto", "lote_completo", "/v1/produtos/lotes", "concluido", 200)
    app.empresa.envio_automatico = True
    app.var_envio_auto.set(True)
    app._aplicar_config_auto()
    app._atualizar_resumo_base_local()
    assert "Formato anterior" in app.lbl_resumo_sinc.cget("text")
    monkeypatch.setattr(app, "_cliente", lambda **kw: pytest.fail("a importação não deve usar a rede"))
    jan = app._carregar_pasta_csv(pasta)
    assert jan._bt_confirmar.cget("text") == "Iniciar nova simulação"
    jan.destroy()
    assert Path(app.banco.caminho) == anterior and app.banco.simulacao_anterior()
    jan = app._carregar_pasta_csv(pasta)
    jan._bt_confirmar.invoke()
    assert not jan.winfo_exists() and app.abas.select() == str(app.aba_endpoints)
    assert not app.automatico and not config.carregar().envio_automatico
    assert not app.var_carga_completa_bap.get() and not app.banco.historico()
    assert app.banco.obter("produto", produto["sku"]) and not app.banco.obter("produto", antigo)
    assert all(app.banco.contar(cad) == 1 for cad in k.ORDEM)
    with Banco(anterior) as original, app._abrir_banco_perfil() as reaberto:
        assert original.obter("produto", antigo) and len(original.historico()) == 1
        assert reaberto.caminho == app.banco.caminho != str(anterior)
        assert reaberto.obter("produto", produto["sku"]) and not reaberto.simulacao_anterior()
        assert all(r["iguais"] == 1 for r in reaberto.importar_pasta(pasta).values())


def test_nova_simulacao_nao_abandona_lote_pendente(app, tmp_path, monkeypatch):
    from tkinter import messagebox
    from simulador.banco import EnvioLote

    pasta = _pasta_csv_teste(tmp_path / "atual")
    app.banco.gravar("filial", dict(_amostra("filial"), external_id="BAP-FIL-" + _amostra("filial")["codigo"]))
    assert app.banco.preparar_envio("destino", "filial", EnvioLote("teste", "abc", {"registros": []}), None)
    avisos = []
    monkeypatch.setattr(messagebox, "showwarning", lambda titulo, texto, **kw: avisos.append(texto))
    janela = app._carregar_pasta_csv(pasta)
    janela._bt_confirmar.invoke()
    assert janela.winfo_exists() and "envio pendente" in avisos[0]
    assert app.banco.ler_envio("destino", "filial").chave == "teste"
    assert app.banco.simulacao_anterior()
    assert not Path(app.banco.caminho).with_name("simulacao.sqlite3").exists()
    janela.destroy()


def test_importar_pasta_antiga_desfaz_todos_os_cadastros(app, tmp_path):
    pasta = _pasta_csv_teste(tmp_path / "antiga")
    arquivo = pasta / "produto.csv"
    sku = _amostra("produto")["sku"]
    arquivo.write_text(arquivo.read_text(encoding="utf-8").replace(
        "\n" + sku + ";", "\nTHA-PRO-" + sku + ";"), encoding="utf-8")
    with pytest.raises(ValueError, match="pacote atual"):
        app.banco.importar_pasta(pasta)
    assert all(app.banco.contar(cad) == 0 for cad in k.ORDEM)



def test_bloqueio_antes_do_envio_permanece_visivel_apos_processar_fila(app, monkeypatch):
    from tkinter import messagebox
    from simulador.api import ClienteApi, Resposta

    app.abas.select(app.aba_endpoints)
    app.banco.gravar("filial", _amostra("filial"))
    cli = ClienteApi("https://erp.invalid", "sim", "exemplo")
    def consultar(metodo, caminho, *args, **kw):
        assert metodo == "GET" and caminho.startswith("/filiais?")
        return Resposta(200, {"itens": [{"cnpj": _amostra("filial")["cnpj"], "external_id": "outro"}],
                              "tem_mais": False})
    monkeypatch.setattr(cli, "_chamar", consultar)
    monkeypatch.setattr(app, "_cliente", lambda: cli)
    monkeypatch.setattr(app, "_em_fundo", lambda alvo: alvo())
    monkeypatch.setattr(messagebox, "askyesno", lambda *args: True)
    app.var_carga_completa_bap.set(True)
    app._enviar()
    app._ler_fila()
    app.update_idletasks()
    assert "empresa de simulação vazia" in app.lbl_live_status.cget("text")
    assert float(app.pb_live["value"]) == 0 and not app.hist.get_children()
    assert not app.bt_confirmar_inativacao.winfo_manager()


def test_resumo_da_carga_mostra_operacoes_e_legendas_sem_mudar_dados(app):
    app.abas.select(app.aba_endpoints)
    for n in (1, 2):
        app.banco.registrar_operacao_rest("produto", "lote_completo", "POST /v1/produtos/lotes",
                                          "concluido", 200, f"produto-{n}", recebidas=4695)
        app._listar_hist()
        assert app.lbl_live_status.cget("text") == ("1 operação concluída" if n == 1 else "2 operações concluídas")
        valores = app.hist.item("0", "values")
        assert valores[1] == "Lote completo" and valores[4] == "Concluído" and valores[5] == "4695"
        assert app.banco.historico()[0]["status"] == "concluido"
    assert app.grade_ep.cget("xscrollcommand")
    app.banco.registrar_operacao_rest("produto", "lote_completo", "POST /v1/produtos/lotes",
                                      "concluido", 200, "produto-3", recebidas=1, com_erro=1)
    app._listar_hist()
    assert app.hist.item("0", "values")[4] == "Com recusas"
    assert "1 erro" in app.lbl_live_status.cget("text")


def test_bloqueio_ajusta_a_largura_sem_cortar_pendencias(app):
    app.geometry("1020x620")
    app.abas.select(app.aba_endpoints)
    app.lbl_live_status.config(text="Carga não enviada. Formas de pagamento com códigos diferentes no ERP. "
                                    "Use uma empresa de simulação vazia.")
    for aviso in ("Pendências: —", "Pendências: consultando…", "Pendências: sem chave"):
        app.lbl_pendencias.config(text=aviso)
        app.update()
        assert app.lbl_pendencias.winfo_width() >= app.lbl_pendencias.winfo_reqwidth()
        assert int(app.lbl_live_status.cget("wraplength")) < app.lbl_live_status.winfo_width()
        assert app.lbl_live_status.winfo_height() >= app.lbl_live_status.winfo_reqheight()


@pytest.mark.parametrize("status,rotulo", [("falhou", "Falhou"), ("concluido_com_erros", "Com erros")])
def test_log_e_txt_informam_falha_sem_inventar_recusas(app, status, rotulo):
    from simulador.banco import formatar_historico_txt

    app.abas.select(app.aba_endpoints)
    app.banco.registrar_operacao_rest("lotes", "simulacao_get", "GET /v1/lotes/exemplo", status, 200, "exemplo",
                                      detalhe="Falha no lote", com_erro=0)
    app._listar_hist()
    assert app.hist.item("0", "values")[4] == rotulo and app.hist.item("0", "values")[6] == "0"
    assert "1 erro" in app.lbl_live_status.cget("text")
    app.hist.selection_set("0")
    app.update()
    assert "Falha no lote" in app.lbl_erro_log.cget("text")
    txt = formatar_historico_txt(app.banco.historico(), versao_simulador="exemplo")
    assert "Total com erro      : 1" in txt
