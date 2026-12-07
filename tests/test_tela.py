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
        campo_tela = corpo.grid_slaves(row=rotulo.grid_info()["row"], column=int(rotulo.grid_info()["column"]) + 1)[0]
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


def test_aba_empresa_alterna_modo_api_e_exibe_so_8_caracteres_da_chave(app, monkeypatch):
    from tkinter import messagebox
    from simulador import config

    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: None)
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **kw: None)
    monkeypatch.setattr(config, "keyring", None)

    chave_secreta = "mk_live_SEGREDO_TELA_NAO_EXIBIR_INTEIRO_999"
    app.var_modo_api.set(config.MODO_ENTRADA_LEGADO)
    app.var_chave.set(chave_secreta)
    app._salvar_empresa()
    app.update_idletasks()

    assert app.empresa.modo_api == config.MODO_ENTRADA_LEGADO
    assert config.carregar().modo_api == config.MODO_ENTRADA_LEGADO
    conteudo_json = (config.pasta_dados() / "empresa.json").read_text(encoding="utf-8")
    assert "mk_live_" not in conteudo_json and "SEGREDO_TELA" not in conteudo_json
    texto_chave = str(app.lbl_chave.cget("text"))
    assert "mk_live_••••••••" in texto_chave
    assert chave_secreta not in texto_chave

    # Volta para o padrão REST v1 e limpa a chave de teste
    app.var_modo_api.set(config.MODO_REST_V1)
    app._salvar_empresa()
    config.remover_chave(app.empresa.conector_id)
    assert app.empresa.modo_api == config.MODO_REST_V1


def test_aba_dados_troca_grupo_recebidos_e_bloqueia_escrita_em_notas_fiscais(app):
    app.banco.gravar_recebidos("pedidos_erp", [
        {"id": "ped-ui-1", "external_id": "EXT-P1", "numero_erp": "PED-101", "status": "aprovado", "total_cents": 12500, "updated_at": "2026-12-04T10:00:00.000Z"},
    ])
    app.banco.gravar_recebidos("pre_cadastros_erp", [
        {"id": "pre-ui-1", "external_id": "EXT-PRE-1", "razao_social": "Oficina UI", "documento": "52998224725", "status": "pendente", "updated_at": "2026-12-04T10:00:00.000Z"},
    ])
    app.banco.gravar_recebidos("notas_fiscais_erp", [
        {"id": "nf-ui-1", "pedido_id": "ped-ui-1", "numero": "412", "serie": "1", "chave": "13261211222333000181550010000004121000000412",
         "status": "autorizada", "ambiente": "homologacao", "conta_como_real": 0, "valor_total_cents": 12500, "emitida_em": "2026-12-04T10:02:00.000Z"},
    ])

    app._selecionar_grupo("pedidos_erp")
    assert len(app.grade.get_children()) >= 1
    assert app.bt_novo.instate(("disabled",))

    app._selecionar_grupo("pre_cadastros_erp")
    assert len(app.grade.get_children()) >= 1

    # Notas fiscais: todas as ações de escrita rigorosamente desabilitadas (RN-INF-19)
    app._selecionar_grupo("notas_fiscais_erp")
    assert len(app.grade.get_children()) >= 1
    for bt in (app.bt_novo, app.bt_editar, app.bt_enviar_unitario, app.bt_inativar, app.bt_excluir):
        assert bt.instate(("disabled",))

    # Volta aos cadastros locais e reabilita escrita
    app._selecionar_grupo("locais")
    for bt in (app.bt_novo, app.bt_editar, app.bt_enviar_unitario, app.bt_inativar, app.bt_excluir):
        assert not bt.instate(("disabled",))


def test_aba_integracao_exibe_quadro_permissoes_e_erro_403_amigavel(app):
    from simulador.api import Resposta, explicar_resposta

    erro_403 = explicar_resposta(
        Resposta(403, {"codigo": "ESCOPO_INSUFICIENTE", "detalhes": {"escopo_requerido": "notas-fiscais:ler"}, "request_id": "req_ui_403"}),
        recurso="notas-fiscais", acao="ler", endpoint="GET /v1/notas-fiscais", conector_id="bancocliente", chave_prefixo="mk_live_••••••••",
    )
    app._atualizar_quadro_permissoes({
        "permissoes": [
            {"endpoint": "/v1/produtos", "tipo": "Cadastro", "liberado": True, "situacao": "200 OK · Liberado"},
            {"endpoint": "/v1/notas-fiscais", "tipo": "Retorno ERP", "liberado": False, "situacao": "403 · Falta notas-fiscais:ler"},
        ],
        "erros_403": [erro_403],
    })
    assert len(app.grade_perm.get_children()) == 2
    assert "ESCOPO_INSUFICIENTE" in str(app.lbl_403_titulo.cget("text"))
    assert "notas-fiscais:ler" in str(app.lbl_403_escopo.cget("text"))
    assert "req_ui_403" in str(app.lbl_403_reqid.cget("text"))


def test_aba_historico_filtra_operacoes_e_habilita_trava_30(app):
    app.banco.registrar_operacao_rest("produto", "lote", "POST /v1/produtos/lotes", "concluido", 200, "lote-ui-1", recebidas=10, novas=10)
    app.banco.registrar_operacao_rest("produto", "unitario_patch", "PATCH /v1/produtos/ext:P1", "atualizado", 200, "id-ui-1", recebidas=1, atualizadas=1)
    app.banco.registrar_operacao_rest("pedidos", "recebimento_get", "GET /v1/pedidos", "recebido", 200, "delta-ui-1", recebidas=3, novas=3)
    app.banco.registrar_operacao_rest("estoque", "lote_completo", "POST /v1/estoque/lotes", "aguardando_confirmacao", 200, "lote-trava-ui", recebidas=50)

    app.var_filtro_op.set("Unitário")
    app._listar_hist()
    assert all("Unitário" in app.hist.item(i, "values")[1] for i in app.hist.get_children())
    assert len(app.hist.get_children()) >= 1

    app.var_filtro_op.set("Recebimento")
    app._listar_hist()
    assert all("Recebimento" in app.hist.item(i, "values")[1] for i in app.hist.get_children())
    assert len(app.hist.get_children()) >= 1

    app._limpar_filtros_hist()
    item_trava = next(i for i in app.hist.get_children() if app.hist.item(i, "values")[6] == "aguardando_confirmacao")
    app.hist.selection_set(item_trava)
    app._atualizar_detalhe_hist()
    assert not app.bt_confirmar_inativacao.instate(("disabled",))


def test_polimento_r2_url_contextual_cliente_3_enderecos_e_textos_enxutos(app):
    from simulador import contrato as k

    # Faixa contextual de produto inclui /v1/produtos/{k.url_external_id(ext)} com Caixa Master
    app._selecionar_grupo("locais")
    app.banco.gravar("produto", {
        "external_id": "PRO/01",
        "ativo": "1",
        "sku": "PRO/01",
        "nome": "Filtro Caixa Master",
        "unidade": "UN",
        "caixa_master_unidade": "CX",
        "caixa_master_quantidade": "12",
        "caixa_master_ean": "7891234567895",
    })
    app.var_cad.set(k.ROTULOS["produto"])
    app._listar()
    app.grade.selection_set("PRO/01")
    app._atualizar_contexto_dados()
    ctx_txt = str(app.lbl_contexto.cget("text"))
    assert "/v1/produtos/ext:PRO%2F01" in ctx_txt

    # Formulário de cliente (com 3 endereços IBGE) abre em 2 colunas e cabe na altura da tela
    app.var_cad.set(k.ROTULOS["cliente"])
    app._formulario({
        "external_id": "CLI-3END-UI",
        "razao_social": "Auto Peças 3 Endereços",
        "documento": "11222333000181",
        "endereco_principal_codigo_uf": "13",
        "endereco_principal_uf": "AM",
        "endereco_principal_codigo_municipio": "1302603",
        "endereco_principal_municipio": "Manaus",
    }, novo=True)
    janela = _janela_do_formulario(app)
    try:
        app.update_idletasks()
        assert janela.winfo_reqheight() <= janela.winfo_screenheight()
    finally:
        if janela.winfo_exists():
            janela.destroy()

    # Textos enxutos sem duplicação
    assert "keyring" not in app._texto_chave_guardada().lower()
    assert "8 primeiros" not in app._texto_chave_guardada().lower()
    assert "somente leitura" not in str(app.rb_notas.cget("text")).lower()
    assert "API REST" not in str(app.lbl_titulo_integ.cget("text"))
    assert "Modo:" in str(app.lbl_modo_badge.cget("text"))
    # RN-INF-19 aparece no contexto apenas quando Notas fiscais está selecionado
    assert "RN-INF-19" not in str(app.lbl_contexto.cget("text"))
    app._selecionar_grupo("notas_fiscais_erp")
    assert "RN-INF-19" in str(app.lbl_contexto.cget("text"))
    app._selecionar_grupo("locais")


def test_aba_endpoints_86_e_titulos_na_aba_dados(app):
    from simulador import endpoints as ep
    from simulador.api import Resposta, ResultadoSimulacaoEndpoint

    total_eps = len(ep.CATALOGO_ENDPOINTS_REST)
    total_caminhos = len({e.caminho_completo for e in ep.CATALOGO_ENDPOINTS_REST})
    total_gets = sum(1 for e in ep.CATALOGO_ENDPOINTS_REST if e.metodo == "GET")
    assert total_eps == 86
    assert total_caminhos == 44
    assert total_gets == 31

    # 86 endpoints carregados na aba Endpoints (sem enderecos, sem produtos/{id}/unidades e sem catalogo)
    ids_ep = list(app.grade_ep.get_children())
    assert len(ids_ep) == total_eps
    assert str(total_eps) in str(app.lbl_ep_cont.cget("text"))
    assert all("/v1/enderecos" not in i and "/unidades" not in i and "/v1/catalogo" not in i for i in ids_ep)

    # Filtro por recurso: pedidos = 9, titulos = 6, notas-fiscais = 5
    app.var_ep_recurso.set(app._rotulo_combo_ep_recurso("pedidos"))
    app._listar_endpoints()
    assert len(app.grade_ep.get_children()) == 9

    app.var_ep_recurso.set(app._rotulo_combo_ep_recurso("titulos"))
    app._listar_endpoints()
    assert len(app.grade_ep.get_children()) == 6

    app.var_ep_recurso.set(app._rotulo_combo_ep_recurso("notas-fiscais"))
    app._listar_endpoints()
    assert len(app.grade_ep.get_children()) == 5

    # Filtro por método GET em todos os recursos = 31
    app.var_ep_recurso.set(app._rotulo_combo_ep_recurso("todos"))
    app.var_ep_metodo.set("GET")
    app._listar_endpoints()
    assert len(app.grade_ep.get_children()) == total_gets

    # Busca livre por simular-impostos e retorno operacional (v1.0.13)
    app.var_ep_metodo.set("Todos")
    app.var_ep_busca.set("simular-impostos")
    app._listar_endpoints()
    assert list(app.grade_ep.get_children()) == ["POST /v1/pedidos/simular-impostos"]
    assert "suframa_ativo" in app.txt_ep_corpo.get("1.0", "end")

    app.var_ep_busca.set("/retorno")
    app._listar_endpoints()
    assert set(app.grade_ep.get_children()) == {"GET /v1/pedidos/{id}/retorno", "POST /v1/pedidos/{id}/retorno"}

    # Busca livre por baixas
    app.var_ep_busca.set("baixas")
    app._listar_endpoints()
    assert list(app.grade_ep.get_children()) == ["POST /v1/titulos/{id}/baixas"]
    assert "valor_cents" in app.txt_ep_corpo.get("1.0", "end")

    # Simula chegada de resposta XML NF-e habilitando botão Salvar XML / DANFE
    app.var_ep_busca.set("")
    app._listar_endpoints()
    spec_xml = ep.buscar_endpoint("GET", "/v1/notas-fiscais/{id}/xml")
    app.grade_ep.selection_set(spec_xml.id)
    app._ao_selecionar_endpoint()
    res_xml = ResultadoSimulacaoEndpoint(
        spec=spec_xml,
        caminho_resolvido="/v1/notas-fiscais/nf-ui-1/xml",
        url_final="https://erp.macuxifdv.com.br/v1/notas-fiscais/nf-ui-1/xml",
        resposta=Resposta(200, None, {"Content-Type": "application/xml"}, texto="<nfeProc/>", conteudo_bytes=b"<nfeProc/>", content_type="application/xml", latencia_ms=33),
        ok=True,
        latencia_ms=33,
        request_id="req_xml_ui",
    )
    app._registrar_resultado_ep_ui(res_xml)
    assert "<nfeProc/>" in app.txt_ep_resp.get("1.0", "end")
    assert not app.bt_ep_salvar_arq.instate(("disabled",))
    app._limpar_resultados_endpoints()
    assert app.bt_ep_salvar_arq.instate(("disabled",))

    # Grupo Títulos na aba Dados + atalho para Endpoints
    app.banco.gravar_recebidos("titulos_erp", [
        {
            "id": "tit-ui-1", "external_id": "TIT-UI-1", "nota_id": "nf-ui-1",
            "parcela": 1, "total_parcelas": 1, "vencimento": "2026-12-30",
            "valor_cents": 12500, "saldo_cents": 12500, "status": "aberto",
            "ambiente": "homologacao", "conta_como_real": 0, "updated_at": "2026-12-04T10:00:00.000Z",
        }
    ])
    app._selecionar_grupo("titulos_erp")
    assert len(app.grade.get_children()) >= 1
    assert "Títulos (1)" in str(app.rb_titulos.cget("text"))
    assert not app.bt_inativar.instate(("disabled",))
    app.grade.selection_set("tit-ui-1")
    app._abrir_na_aba_endpoints()
    assert app._endpoint_atual is not None and app._endpoint_atual.id == "POST /v1/titulos/{id}/baixas"
    assert app.var_ep_param1.get() == "tit-ui-1"
    app._selecionar_grupo("locais")


def test_aba_historico_filtro_por_data_zero_presets_e_exportar_txt(app, tmp_path, monkeypatch):
    from tkinter import filedialog, messagebox, ttk
    from simulador import contrato as k
    from simulador.api import VERSAO_SIMULADOR

    # Regra permanente Zero Presets: nenhum botão de atalho de período na aba Histórico
    def _coletar_textos_botoes(widget):
        textos = []
        for filho in widget.winfo_children():
            if isinstance(filho, (ttk.Button, tk.Button)):
                textos.append(str(filho.cget("text")).lower())
            textos.extend(_coletar_textos_botoes(filho))
        return textos

    botoes_hist = _coletar_textos_botoes(app.aba_hist)
    assert "exportar txt" in botoes_hist
    for proibido in ("hoje", "ontem", "7 dias", "30 dias", "este mês", "últimos"):
        assert all(proibido not in b for b in botoes_hist), f"Preset proibido encontrado: {proibido}"

    # Insere dois registros em datas distintas (2025-01-10 e 2025-01-15 ao meio-dia UTC, seguro em qualquer fuso)
    with app.banco.con:
        app.banco.con.execute(
            """INSERT INTO historico
               (em, cadastro, lote_id, status, recebidas, novas, atualizadas, inalteradas, obsoletas, com_erro, detalhe, operacao, recurso_rest, http_status)
               VALUES (?, 'prazos-pagamento', 'lote-exp-10', 'rn-cad-15', 1, 0, 0, 0, 0, 1, 'Detalhe erro dia 10', 'simulacao_post', 'POST /v1/prazos-pagamento', 422)""",
            ("2025-01-10T15:00:00.000Z",),
        )
        app.banco.con.execute(
            """INSERT INTO historico
               (em, cadastro, lote_id, status, recebidas, novas, atualizadas, inalteradas, obsoletas, com_erro, detalhe, operacao, recurso_rest, http_status)
               VALUES (?, 'pedidos', 'lote-exp-15', 'ok', 1, 1, 0, 0, 0, 0, 'Detalhe ok dia 15', 'simulacao_post', 'POST /v1/pedidos', 201)""",
            ("2025-01-15T15:00:00.000Z",),
        )

    data_10 = k.data_hora_local("2025-01-10T15:00:00.000Z").split(" ")[0]
    app._limpar_filtros_hist()
    app.var_data_de.set(data_10)
    app.var_data_ate.set(data_10)
    assert app._listar_hist(mostrar_aviso_data=True) is True
    assert len(app._historico_atual) == 1
    assert app._historico_atual[0]["lote_id"] == "lote-exp-10"

    destino_txt = tmp_path / "historico-teste.txt"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **_kw: str(destino_txt))
    monkeypatch.setattr(messagebox, "showinfo", lambda *_a, **_kw: None)
    app.var_chave.set("mk_live_CHAVE_TELA_NUNCA_EXPORTAR_123")
    app._exportar_historico_txt()

    assert destino_txt.exists()
    conteudo = destino_txt.read_text(encoding="utf-8")
    assert f"Versão do simulador : {VERSAO_SIMULADOR}" in conteudo
    assert f"De {data_10} até {data_10}" in conteudo
    assert "Detalhe erro dia 10" in conteudo
    assert "Detalhe ok dia 15" not in conteudo
    assert "CHAVE_TELA_NUNCA_EXPORTAR_123" not in conteudo

    app.var_chave.set("")
    app._limpar_filtros_hist()
    assert app.var_data_de.get() == "" and app.var_data_ate.get() == ""


def test_formulario_cliente_v1_0_13_campos_aditivos_e_limite_160(app, monkeypatch):
    from tkinter import messagebox, ttk
    from simulador import contrato as k

    def sem_confirmacao(*_args, **_kwargs):
        raise AssertionError("Aviso inesperado ao gravar cliente v1.0.13 válido")

    monkeypatch.setattr(messagebox, "askyesno", sem_confirmacao)
    app._selecionar_grupo("locais")
    app.var_cad.set(k.ROTULOS["cliente"])
    app._formulario({
        "external_id": "CLI-V1013-UI",
        "razao_social": "Auto Peças " + "A" * 100,
        "filial_external_id": "F1",
        "limite_credito_cents": "100000",
        "credito_disponivel_cents": "75000",
        "credito_devolucao_cents": "5000",
        "inscricao_suframa": "200123456",
        "restringir_categorias": "1",
        "categorias_liberadas": "CAT-1|CAT-2",
    }, novo=True)
    janela = _janela_do_formulario(app)
    try:
        app.update_idletasks()
        assert janela.winfo_reqheight() <= janela.winfo_screenheight()
        corpo = janela.winfo_children()[0]
        gravar = next(w for w in corpo.winfo_children()
                      if isinstance(w, ttk.Button) and str(w.cget("text")) == "Gravar")
        gravar.invoke()
        assert not janela.winfo_exists()
        [gravada] = [r for r in app.banco.linhas("cliente") if r["external_id"] == "CLI-V1013-UI"]
        assert gravada["inscricao_suframa"] == "200123456"
        assert gravada["credito_disponivel_cents"] == "75000"
        assert gravada["restringir_categorias"] == "1"
    finally:
        if janela.winfo_exists():
            janela.destroy()


def test_aba_integracao_carga_completa_aviso_e_trava_zerar(app, monkeypatch):
    from tkinter import messagebox

    app.abas.select(app.aba_integ)
    app.var_carga_completa_bap.set(False)
    app.var_zerar_bap.set(False)
    app._ao_alternar_carga_completa()
    app.update_idletasks()
    assert app.faixa_aviso_completa.winfo_manager() == ""
    assert not app.chk_zerar_bap.instate(("disabled",))

    # Marcar Carga completa marca e trava Zerar banco local e mostra aviso âmbar
    app.var_carga_completa_bap.set(True)
    app._ao_alternar_carga_completa()
    app.update_idletasks()
    assert app.var_zerar_bap.get() is True
    assert app.chk_zerar_bap.instate(("disabled",))
    assert app.faixa_aviso_completa.winfo_manager() == "pack"

    # Cancelar na confirmação impede o disparo da carga completa pelo botão Enviar
    assert not hasattr(app, "bt_bap_central")
    confirmacoes = []
    monkeypatch.setattr(app, "_pasta_bap_central_configurada", lambda: "/tmp/fake-bap")
    monkeypatch.setattr(app, "_cliente", lambda **_kw: object())
    monkeypatch.setattr(messagebox, "askyesno", lambda titulo, msg: confirmacoes.append((titulo, msg)) or False)
    app._enviar()
    assert len(confirmacoes) == 1
    assert "carga completa" in confirmacoes[0][0].lower()
    assert app.rodando is False

    # Desmarcar restaura estado padrão
    app.var_carga_completa_bap.set(False)
    app._ao_alternar_carga_completa()
    app.update_idletasks()
    assert not app.chk_zerar_bap.instate(("disabled",))
    assert app.faixa_aviso_completa.winfo_manager() == ""
