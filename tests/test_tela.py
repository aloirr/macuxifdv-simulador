"""Testes da tela enxuta de 3 abas (Empresa, Endpoints, Log) do Macuxi ERP · Simulador."""
import os

import pytest

tk = pytest.importorskip("tkinter")


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    if os.name != "nt" and not os.environ.get("DISPLAY"):
        pytest.skip("sem tela")
    from simulador.app import App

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


def _selecionar_endpoint_por_recurso(app, recurso: str):
    app.var_ep_recurso.set(app._rotulo_combo_ep_recurso(recurso))
    app.var_ep_metodo.set("Todos")
    app.var_ep_busca.set("")
    app._listar_endpoints()


def test_tela_monta_com_3_abas_e_percorre_cadastros(app, monkeypatch):
    from tkinter import messagebox
    from simulador import contrato as k

    assert [app.abas.tab(t, "text") for t in app.abas.tabs()] == ["Empresa", "Endpoints", "Log"]

    for nome in ("showinfo", "showwarning", "askyesno"):
        monkeypatch.setattr(messagebox, nome, lambda *a, **kw: True)
    app._importar_pasta()
    for cad in k.ORDEM:
        _selecionar_endpoint_por_recurso(app, k.RECURSO_REST[cad])
        assert app.banco.contar(cad) > 0
        assert len(app.grade_dados.get_children()) > 0
        app._conferir_dados()

    _selecionar_endpoint_por_recurso(app, "filiais")
    app._novo_dado()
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

    def sem_confirmacao(*_args, **_kwargs):
        raise AssertionError("Aviso inesperado ao gravar campo fiscal válido")

    monkeypatch.setattr(messagebox, "askyesno", sem_confirmacao)
    app._formulario(cadastro, linha, novo=True)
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


def test_aba_empresa_salva_modo_auto_e_exibe_so_8_caracteres_da_chave(app, monkeypatch):
    from tkinter import messagebox
    from simulador import config

    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: None)
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **kw: None)
    monkeypatch.setattr(config, "keyring", None)

    chave_secreta = "mk_live_SEGREDO_TELA_NAO_EXIBIR_INTEIRO_999"
    app.var_modo_api.set(config.MODO_ENTRADA_LEGADO)
    app.var_envio_auto.set(True)
    app.vars["intervalo_min"].set("20")
    app.var_chave.set(chave_secreta)
    app._salvar_empresa()
    app.update_idletasks()

    assert app.empresa.modo_api == config.MODO_ENTRADA_LEGADO
    assert app.empresa.envio_automatico is True
    assert app.empresa.intervalo_min == 20
    recarregada = config.carregar()
    assert recarregada.modo_api == config.MODO_ENTRADA_LEGADO
    assert recarregada.envio_automatico is True
    assert recarregada.intervalo_min == 20
    assert "Auto ativo (20m)" in str(app.lbl_estado.cget("text"))

    conteudo_json = (config.pasta_dados() / "empresa.json").read_text(encoding="utf-8")
    assert "mk_live_" not in conteudo_json and "SEGREDO_TELA" not in conteudo_json
    texto_chave = str(app.lbl_chave.cget("text"))
    assert "mk_live_••••••••" in texto_chave
    assert chave_secreta not in texto_chave
    assert "keyring" not in texto_chave.lower()

    # Restaura padrão
    app.var_modo_api.set(config.MODO_REST_V1)
    app.var_envio_auto.set(False)
    app.vars["intervalo_min"].set("15")
    app._salvar_empresa()
    config.remover_chave(app.empresa.conector_id)
    assert app.empresa.modo_api == config.MODO_REST_V1
    assert app.empresa.envio_automatico is False


def test_aba_endpoints_mostra_recebidos_e_bloqueia_escrita_em_notas_fiscais(app):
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
    app.banco.gravar_recebidos("titulos_erp", [
        {"id": "tit-ui-1", "external_id": "TIT-UI-1", "nota_id": "nf-ui-1", "parcela": 1, "total_parcelas": 1,
         "vencimento": "2026-12-30", "valor_cents": 12500, "saldo_cents": 12500, "status": "aberto",
         "ambiente": "homologacao", "conta_como_real": 0, "updated_at": "2026-12-04T10:00:00.000Z"},
    ])

    app._alternar_painel_dir("dados")
    for rec in ("pedidos", "pre-cadastros", "titulos"):
        _selecionar_endpoint_por_recurso(app, rec)
        assert len(app.grade_dados.get_children()) >= 1
        assert "Recebidos do ERP" in str(app.painel_dir.cget("text"))

    # Notas fiscais: somente leitura (sem escrita, mas permite Ver detalhe)
    _selecionar_endpoint_por_recurso(app, "notas-fiscais")
    assert len(app.grade_dados.get_children()) >= 1
    assert "Somente leitura" in str(app.painel_dir.cget("text"))
    assert "RN-INF-19" not in str(app.painel_dir.cget("text"))
    itens_nf = {rot: (hab, perigo) for rot, _cmd, hab, perigo in app._itens_menu_acoes()}
    assert "Novo registro" not in itens_nf
    assert "Inativar no ERP" not in itens_nf
    assert itens_nf.get("Ver detalhe") == (True, False)

    # Clicar em endpoint sem tabela (/v1/sinal) cai para JSON e volta a Dados ao selecionar Filiais
    _selecionar_endpoint_por_recurso(app, "plataforma")
    assert app._modo_painel_dir == "json"
    _selecionar_endpoint_por_recurso(app, "filiais")
    assert app._modo_painel_dir == "dados"

    # Menu Ações não contém "Enviar só este item" e destaca ações destrutivas em vermelho
    itens_fil = {rot: (hab, perigo) for rot, _cmd, hab, perigo in app._itens_menu_acoes()}
    assert all("enviar só este" not in r.lower() for r in itens_fil)
    assert "Executar endpoint" in itens_fil
    assert itens_fil.get("Inativar no ERP") == (True, True)
    assert itens_fil.get("Excluir só local") == (True, True)


def test_aba_endpoints_86_coluna_status_e_erro_403(app):
    from simulador import endpoints as ep
    from simulador.api import Resposta, ResultadoSimulacaoEndpoint, explicar_resposta

    app.var_ep_recurso.set(app._rotulo_combo_ep_recurso("todos"))
    app.var_ep_metodo.set("Todos")
    app.var_ep_busca.set("")
    app._listar_endpoints()

    total_eps = len(ep.CATALOGO_ENDPOINTS_REST)
    assert total_eps == 86
    assert len(app.grade_ep.get_children()) == total_eps
    assert str(total_eps) in str(app.lbl_ep_cont.cget("text"))

    # Atualiza status de integração direto na coluna Status da lista de endpoints
    erro_403 = explicar_resposta(
        Resposta(403, {"codigo": "ESCOPO_INSUFICIENTE", "detalhes": {"escopo_requerido": "notas-fiscais:ler"}, "request_id": "req_ui_403"}),
        recurso="notas-fiscais", acao="ler", endpoint="GET /v1/notas-fiscais", conector_id="bancocliente", chave_prefixo="mk_live_••••••••",
    )
    app._atualizar_status_permissoes({
        "permissoes": [
            {"endpoint": "/v1/produtos", "tipo": "Cadastro", "liberado": True, "situacao": "200 OK · Liberado"},
            {"endpoint": "/v1/notas-fiscais", "tipo": "Retorno ERP", "liberado": False, "situacao": "403 · Falta notas-fiscais:ler"},
        ],
        "erros_403": [erro_403],
    })
    assert "Liberado" in app.grade_ep.item("GET /v1/produtos", "values")[3]
    assert "403" in app.grade_ep.item("GET /v1/notas-fiscais", "values")[2]
    assert "notas-fiscais:ler" in str(app.lbl_403_resumo.cget("text"))
    assert app.faixa_403.winfo_manager() == "pack"

    # Busca por simular-impostos e resposta XML habilitando Salvar XML / DANFE no menu Ações
    app.var_ep_busca.set("simular-impostos")
    app._listar_endpoints()
    assert list(app.grade_ep.get_children()) == ["POST /v1/pedidos/simular-impostos"]
    assert "suframa_ativo" in app.txt_ep_corpo.get("1.0", "end")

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
    assert any("Salvar XML" in rot for rot, _c, _h, _p in app._itens_menu_acoes())

    app._limpar_resultados_endpoints()
    assert app.faixa_403.winfo_manager() == ""


def test_aba_endpoints_carga_completa_aviso_trava_e_rodape_enxuto(app, monkeypatch):
    from tkinter import messagebox, ttk

    def _textos_botoes(widget):
        res = []
        for filho in widget.winfo_children():
            if isinstance(filho, (ttk.Button, tk.Button)):
                res.append(str(filho.cget("text")).lower())
            res.extend(_textos_botoes(filho))
        return res

    botoes_ep = _textos_botoes(app.aba_endpoints)
    assert "enviar" in botoes_ep
    assert "receber" in botoes_ep
    assert "testar tudo" in botoes_ep
    assert "ações ▾" in botoes_ep
    assert "parar" in botoes_ep
    for removido in ("bap central", "pacote vm", "simular leitura", "simular todos", "pendências"):
        assert all(removido not in b for b in botoes_ep), f"Botão redundante ainda presente: {removido}"

    app.abas.select(app.aba_endpoints)
    app.var_carga_completa_bap.set(False)
    app.var_zerar_bap.set(False)
    app._ao_alternar_carga_completa()
    app.update_idletasks()
    assert app.faixa_aviso_completa.winfo_manager() == ""
    assert not app.chk_zerar_bap.instate(("disabled",))

    app.var_carga_completa_bap.set(True)
    app._ao_alternar_carga_completa()
    app.update_idletasks()
    assert app.var_zerar_bap.get() is True
    assert app.chk_zerar_bap.instate(("disabled",))
    assert app.faixa_aviso_completa.winfo_manager() == "pack"

    confirmacoes = []
    monkeypatch.setattr(app, "_pasta_bap_central_configurada", lambda: "/tmp/fake-bap")
    monkeypatch.setattr(app, "_cliente", lambda **_kw: object())
    monkeypatch.setattr(messagebox, "askyesno", lambda titulo, msg: confirmacoes.append((titulo, msg)) or False)
    app._enviar()
    assert len(confirmacoes) == 1
    assert "carga completa" in confirmacoes[0][0].lower()
    assert app.rodando is False

    app.var_carga_completa_bap.set(False)
    app._ao_alternar_carga_completa()
    app.update_idletasks()
    assert not app.chk_zerar_bap.instate(("disabled",))
    assert app.faixa_aviso_completa.winfo_manager() == ""


def test_aba_log_filtra_por_dia_zero_presets_trava_30_e_exportar_txt(app, tmp_path, monkeypatch):
    from tkinter import filedialog, messagebox, ttk
    from simulador import contrato as k
    from simulador.api import VERSAO_SIMULADOR

    def _coletar_textos_botoes(widget):
        textos = []
        for filho in widget.winfo_children():
            if isinstance(filho, (ttk.Button, tk.Button)):
                textos.append(str(filho.cget("text")).lower())
            textos.extend(_coletar_textos_botoes(filho))
        return textos

    botoes_log = _coletar_textos_botoes(app.aba_log)
    assert "exportar txt" in botoes_log
    for proibido in ("hoje", "ontem", "7 dias", "30 dias", "este mês", "últimos"):
        assert all(proibido not in b for b in botoes_log), f"Preset proibido encontrado: {proibido}"

    app.banco.registrar_operacao_rest("produto", "unitario_patch", "PATCH /v1/produtos/ext:P1", "atualizado", 200, "id-ui-1", recebidas=1, atualizadas=1)
    app.banco.registrar_operacao_rest("pedidos", "recebimento_get", "GET /v1/pedidos", "recebido", 200, "delta-ui-1", recebidas=3, novas=3)
    app.banco.registrar_operacao_rest("estoque", "lote_completo", "POST /v1/estoque/lotes", "aguardando_confirmacao", 200, "lote-trava-ui", recebidas=50)

    app.var_filtro_op.set("Unitário")
    app._listar_hist()
    assert all("Unitário" in app.hist.item(i, "values")[1] for i in app.hist.get_children())

    app.var_filtro_op.set("Recebimento")
    app._listar_hist()
    assert all("Recebimento" in app.hist.item(i, "values")[1] for i in app.hist.get_children())

    app._limpar_filtros_hist()
    item_trava = next(i for i in app.hist.get_children() if app.hist.item(i, "values")[6] == "aguardando_confirmacao")
    app.hist.selection_set(item_trava)
    app._atualizar_detalhe_hist()
    assert not app.bt_confirmar_inativacao.instate(("disabled",))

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

    destino_txt = tmp_path / "log-teste.txt"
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


def test_formulario_cliente_campos_aditivos_e_altura_tela(app, monkeypatch):
    from tkinter import messagebox, ttk

    def sem_confirmacao(*_args, **_kwargs):
        raise AssertionError("Aviso inesperado ao gravar cliente válido")

    monkeypatch.setattr(messagebox, "askyesno", sem_confirmacao)
    app._formulario("cliente", {
        "external_id": "CLI-V1017-UI",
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
        [gravada] = [r for r in app.banco.linhas("cliente") if r["external_id"] == "CLI-V1017-UI"]
        assert gravada["inscricao_suframa"] == "200123456"
        assert gravada["credito_disponivel_cents"] == "75000"
        assert gravada["restringir_categorias"] == "1"
    finally:
        if janela.winfo_exists():
            janela.destroy()


def test_v1_0_18_empresa_subdominio_links_saude_e_reiniciar(app, monkeypatch):
    from tkinter import messagebox
    from simulador.api import Resposta, resumir_saude

    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: None)
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **kw: None)
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)

    # Aba Empresa: Subdomínio sem Código ERP, Domínio @slug e 4 links oficiais clicáveis sem duplicar https://
    assert "subdominio_empresa" in app.vars
    assert "codigo_empresa_erp" not in app.vars
    app.vars["subdominio_empresa"].set("Thathyany Auto Peças!")
    app.vars["erp_url"].set("https://erp.macuxifdv.com.br")
    app._salvar_empresa()
    app.update_idletasks()

    assert app.empresa.subdominio_empresa == "thathyany-auto-pecas"
    assert str(app.lbl_dominio_emp.cget("text")) == "@thathyany-auto-pecas.macuxifdv.com.br"
    assert app._urls_links_ambiente == {
        "erp": "https://erp.macuxifdv.com.br",
        "fdv": "https://fdv.macuxifdv.com.br",
        "biblioteca": "https://biblioteca.macuxifdv.com.br",
        "mail": "https://mail.macuxifdv.com.br",
    }
    assert str(app.lbl_links_ambiente["erp"].cget("text")) == "Macuxi ERP ↗"
    assert "erp.macuxifdv.com.br" in str(app.lbl_modo_badge.cget("text"))
    assert app.faixa_empresa_status.winfo_manager() == "pack"

    app.vars["subdominio_empresa"].set("thathyany")
    app._salvar_empresa()

    # Troca de conector com estado anterior dispara pergunta de reinício (UX-6)
    perguntas = []
    monkeypatch.setattr(messagebox, "askyesno", lambda tit, msg: perguntas.append((tit, msg)) or False)
    app.banco.salvar_cursor_recebimento("dest-ui", "pedidos", "2026-12-09T10:00:00.000Z", None, 1)
    app.vars["conector_id"].set("outroconector")
    app._salvar_empresa()
    assert len(perguntas) == 1 and "Reiniciar sincronização" in perguntas[0][0]
    app.vars["conector_id"].set("bancocliente")
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    app._salvar_empresa()

    # Aba Endpoints: faixa condicional de saúde enxuta (oculta por padrão, exibe ok/erro e some ao limpar)
    app._mostrar_saude_servidor(None)
    assert app.faixa_saude.winfo_manager() == ""
    app._mostrar_saude_servidor(
        resumir_saude(
            Resposta(200, {"versao": "v0.3.80", "modo": "operacao", "banco": "ok", "smtp": "ativo"}, latencia_ms=35),
        )
    )
    assert app.faixa_saude.winfo_manager() == "pack"
    assert "Servidor online · v0.3.80" in str(app.lbl_saude_resumo.cget("text"))

    app._mostrar_saude_servidor(resumir_saude(Resposta(530, None)))
    assert "530" in str(app.lbl_saude_resumo.cget("text"))

    # Reiniciar sincronização limpa cursores/retornos e preserva os 8 cadastros locais
    app.banco.salvar_cursor_recebimento("dest-ui", "pedidos", "2026-12-09T10:00:00.000Z", None, 1)
    assert app.banco.tem_estado_sincronizacao() is True
    qtd_produtos_antes = app.banco.contar("produto")
    app._reiniciar_sincronizacao()
    assert app.banco.tem_estado_sincronizacao() is False
    assert app.banco.contar("produto") == qtd_produtos_antes
    assert app.faixa_saude.winfo_manager() == ""


