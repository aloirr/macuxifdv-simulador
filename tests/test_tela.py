"""Testes da tela enxuta de 2 abas (Empresa, Endpoints com Log e Tempo real) do Macuxi ERP · Simulador."""
import os
from time import monotonic

import pytest

tk = pytest.importorskip("tkinter")
pytestmark = pytest.mark.skipif(os.name != "nt" and not os.environ.get("DISPLAY"), reason="sem tela")


def _janela_do_formulario(app):
    [janela] = [w for w in app.winfo_children() if isinstance(w, tk.Toplevel)]
    return janela


def _selecionar_endpoint_por_recurso(app, recurso: str):
    app.var_ep_recurso.set(app._rotulo_combo_ep_recurso(recurso))
    app.var_ep_metodo.set("Todos")
    app.var_ep_busca.set("")
    app._aplicar_filtros_endpoints()


def _textos_botoes(widget):
    from tkinter import ttk

    res = []
    for filho in widget.winfo_children():
        if isinstance(filho, (ttk.Button, tk.Button)):
            res.append(str(filho.cget("text")).lower())
        res.extend(_textos_botoes(filho))
    return res


def test_tela_monta_com_2_abas_e_percorre_cadastros(app, monkeypatch):
    from tkinter import messagebox
    from simulador import contrato as k

    assert [app.abas.tab(t, "text") for t in app.abas.tabs()] == ["Empresa", "Endpoints"]
    assert not hasattr(app, "aba_log")

    for nome in ("showinfo", "showwarning", "askyesno"):
        monkeypatch.setattr(messagebox, nome, lambda *a, **kw: True)
    app.empresa.pasta_mockup = ""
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
        # O Windows entrega o mapeamento da janela fora das tarefas ociosas.
        gravar = janela.bt_gravar
        corpo = janela.corpo
        limite = monotonic() + 2
        app.update()
        while not (gravar.winfo_viewable() and corpo.winfo_viewable()) and monotonic() < limite:
            app.after(10)
            app.update()
        assert gravar.winfo_viewable() and corpo.winfo_viewable()
        rotulo = next(w for w in corpo.winfo_children()
                      if isinstance(w, ttk.Label) and str(w.cget("text")) in rotulos)
        campo_tela = janela.entradas[campo]
        assert int(rotulo.grid_info()["row"]) + 1 == int(campo_tela.grid_info()["row"])
        assert rotulo.grid_info()["column"] == campo_tela.grid_info()["column"]
        app.setvar(campo_tela.cget("textvariable"), valor)
        assert gravar.winfo_manager() == "pack"
        assert gravar.winfo_rooty() > corpo.winfo_rooty()
        assert janela.tela.winfo_rooty() + janela.tela.winfo_height() <= gravar.winfo_rooty()
        assert gravar.winfo_rooty() + gravar.winfo_height() <= janela.winfo_rooty() + janela.winfo_height()
        assert not gravar.instate(("disabled",))
        assert janela.winfo_reqheight() <= janela.winfo_screenheight()
        gravar.invoke()
        assert not janela.winfo_exists()
        [gravada] = [r for r in app.banco.linhas(cadastro, linha["external_id"]) if r["external_id"] == linha["external_id"]]
        assert gravada[campo] == valor
    finally:
        if janela.winfo_exists():
            janela.destroy()


def test_aba_empresa_opcao_b_empresas_salvas_sem_legado_e_chave_8_chars(app, monkeypatch):
    from tkinter import messagebox
    from simulador import config

    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: None)
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **kw: None)
    monkeypatch.setattr(config, "keyring", None)

    # Sem modo legado, sem carga externa e sem campos manuais de empresa
    assert not hasattr(app, "var_modo_api")
    assert "pasta_bap_central" not in app.vars
    assert "repo_bap_central" not in app.vars
    assert "razao_social" not in app.vars
    assert "subdominio_empresa" not in app.vars

    botoes_emp = _textos_botoes(app.aba_empresa)
    assert "nova empresa" in botoes_emp
    assert "editar conexão" in botoes_emp
    assert "carregar pasta csv…" in botoes_emp
    assert "reiniciar sincronização" in botoes_emp
    assert "limpar chave" in botoes_emp
    assert all("carga" not in b for b in botoes_emp)

    chave_secreta = "mk_live_SEGREDO_TELA_NAO_EXIBIR_INTEIRO_999"
    app.var_envio_auto.set(True)
    app.vars["intervalo_min"].set("20")
    app.var_chave.set(chave_secreta)
    app._salvar_empresa(conectar=False)
    app.update_idletasks()

    assert app.empresa.modo_api == config.MODO_REST_V1
    assert app.empresa.envio_automatico is True
    assert app.empresa.intervalo_min == 20
    assert "Auto ativo (20m)" in str(app.lbl_estado.cget("text"))

    # Um cadastro importado na preparação aparece no primeiro perfil após a confirmação.
    app.banco.gravar("filial", {"external_id": "filial-do-rascunho"})
    # Aplica resposta puxada do ERP e confirma preenchimento somente leitura + lista de empresas
    app._aplicar_empresa_erp({
        "ok": True,
        "filiais_erp": 2,
        "empresa": {
            "razao_social": "Thathyany Autopeças Ltda",
            "nome_fantasia": "Thathyany Autopeças",
            "cnpj": "11222333000181",
            "cidade": "Manaus",
            "uf": "AM",
            "subdominio_empresa": "thathyany",
            "filiais_erp": 2,
        },
    })
    app.update_idletasks()
    assert app.banco.linhas("filial", "filial-do-rascunho")
    assert str(app.lbl_emp_razao.cget("text")) == "Thathyany Autopeças Ltda"
    assert str(app.lbl_emp_cnpj.cget("text")) == "11.222.333/0001-81"
    assert str(app.lbl_emp_uf.cget("text")) == "AM"
    assert str(app.lbl_emp_filiais.cget("text")) == "2"
    assert str(app.lbl_dominio_emp.cget("text")) == "@thathyany.macuxifdv.com.br"
    assert len(app.empresa.empresas_salvas) >= 1
    assert app.grade_empresas.selection() == (config.chave_banco_perfil(app.empresa),)

    # Nenhum segredo no empresa.json e só 8 chars na tela
    conteudo_json = (config.pasta_dados() / "empresa.json").read_text(encoding="utf-8")
    assert "mk_live_" not in conteudo_json and "SEGREDO_TELA" not in conteudo_json
    texto_chave = str(app.lbl_chave.cget("text"))
    assert "mk_live_••••••••" in texto_chave
    assert chave_secreta not in texto_chave

    # Nova empresa não troca de perfil nem perde a chave ou o banco antes de confirmar.
    perfil = config.chave_banco_perfil(app.empresa)
    app._formulario_empresa(nova=True)
    ficha = _janela_do_formulario(app)
    assert ficha.entradas["chave"].get() == ""
    assert ficha.entradas["chave"].cget("show")
    assert ficha.bt_gravar.cget("text") == "Abrir rascunho"
    ficha.variaveis["chave"].set("fictícia")
    assert ficha.bt_gravar.cget("text") == "Salvar e conectar"
    ficha.variaveis["chave"].set("")
    assert ficha.bt_gravar.cget("text") == "Abrir rascunho"
    assert app.grab_current() is ficha
    ficha.bt_cancelar.invoke()
    assert config.chave_banco_perfil(app.empresa) == perfil
    assert app.grade_empresas.selection() == (perfil,)
    assert app.banco.obter("filial", "filial-do-rascunho")
    # Restaura estado
    app.var_envio_auto.set(False)
    app.vars["intervalo_min"].set("15")
    app._salvar_empresa(conectar=False)
    config.remover_chave(app.empresa.conector_id, perfil_id=app._perfil_ativo_id())


def test_popup_check_csv_ok_e_bloqueio_com_erro(app, tmp_path):
    from pathlib import Path

    pasta_oficial = Path(__file__).resolve().parent.parent / "mockup-data"
    pasta_amostra_ok = tmp_path / "pasta-ok"
    pasta_amostra_ok.mkdir()
    pasta_err = tmp_path / "pasta-incompleta"
    pasta_err.mkdir()
    for arq in pasta_oficial.glob("*.csv"):
        trecho = "\n".join(arq.read_text(encoding="utf-8-sig").splitlines()[:15]) + "\n"
        (pasta_amostra_ok / arq.name).write_text(trecho, encoding="utf-8")
        if arq.name != "cliente.csv":
            (pasta_err / arq.name).write_text(trecho, encoding="utf-8")

    # Cenário 1: pasta com falta de cliente.csv -> botão Confirmar bloqueado
    jan_err = app._carregar_pasta_csv(pasta_forcada=pasta_err)
    try:
        assert jan_err is not None
        assert app.grab_current() is jan_err
        app._formulario_empresa(nova=False)
        assert _janela_do_formulario(app) is jan_err
        assert jan_err._relatorio_csv["ok"] is False
        assert jan_err._bt_confirmar.instate(("disabled",))
        assert len(jan_err._grade_csv.get_children()) == 8
    finally:
        if jan_err and jan_err.winfo_exists():
            jan_err.destroy()

    # Cenário 2: pasta 8/8 OK -> botão habilitado; ao confirmar importa e vai para Endpoints
    app.abas.select(app.aba_empresa)
    jan_ok = app._carregar_pasta_csv(pasta_forcada=pasta_amostra_ok)
    try:
        assert jan_ok is not None
        assert jan_ok._relatorio_csv["ok"] is True
        assert not jan_ok._bt_confirmar.instate(("disabled",))
        jan_ok._bt_confirmar.invoke()
        app.update_idletasks()
        assert not jan_ok.winfo_exists()
        assert app.abas.select() == str(app.aba_endpoints)
    finally:
        if jan_ok and jan_ok.winfo_exists():
            jan_ok.destroy()


def test_aba_endpoints_mostra_recebidos_sem_duplicidade_executar_e_bloqueia_nf(app):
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

    _selecionar_endpoint_por_recurso(app, "notas-fiscais")
    assert len(app.grade_dados.get_children()) >= 1
    assert "Somente leitura" in str(app.painel_dir.cget("text"))
    itens_nf = {rot: (hab, perigo) for rot, _cmd, hab, perigo in app._itens_menu_acoes()}
    assert "Novo registro" not in itens_nf
    assert "Inativar no ERP" not in itens_nf
    assert itens_nf.get("Ver detalhe") == (True, False)

    # Modo JSON (plataforma): botão "Executar este endpoint" visível no rodapé e AUSENTE no menu Ações ▾ (zero duplicidade!)
    _selecionar_endpoint_por_recurso(app, "plataforma")
    assert app._modo_painel_dir == "json"
    assert app.bt_exec_ep.winfo_manager() == "pack"
    itens_json = {rot for rot, _cmd, _hab, _perigo in app._itens_menu_acoes()}
    assert "Executar este endpoint" not in itens_json

    # Modo Dados (filiais): botão oculto no rodapé e presente em Ações ▾
    _selecionar_endpoint_por_recurso(app, "filiais")
    assert app._modo_painel_dir == "dados"
    assert app.bt_exec_ep.winfo_manager() == ""
    itens_fil = {rot: (hab, perigo) for rot, _cmd, hab, perigo in app._itens_menu_acoes()}
    assert "Executar este endpoint" in itens_fil
    assert "Importar pasta CSV…" in itens_fil
    assert itens_fil.get("Inativar no ERP") == (True, True)
    assert itens_fil.get("Excluir só local") == (True, True)


def test_aba_endpoints_86_coluna_status_e_erro_403(app):
    from simulador import endpoints as ep
    from simulador.api import Resposta, ResultadoSimulacaoEndpoint, explicar_resposta

    app._limpar_filtros_endpoints()
    total_eps = len(ep.CATALOGO_ENDPOINTS_REST)
    assert total_eps == 86
    assert len(app.grade_ep.get_children()) == total_eps
    assert str(total_eps) in str(app.lbl_ep_cont.cget("text"))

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

    app.var_ep_busca.set("simular-impostos")
    app._aplicar_filtros_endpoints()
    assert list(app.grade_ep.get_children()) == ["POST /v1/pedidos/simular-impostos"]
    assert "suframa_ativo" in app.txt_ep_corpo.get("1.0", "end")

    app._limpar_filtros_endpoints()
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


def test_aba_endpoints_rodape_v1020_sem_zerar_e_carga_completa(app, monkeypatch):
    from tkinter import messagebox

    botoes_ep = _textos_botoes(app.aba_endpoints)
    assert "enviar tudo" in botoes_ep
    assert "receber tudo" in botoes_ep
    assert "testar tudo" in botoes_ep
    assert "ações ▾" in botoes_ep
    assert "exportar txt" in botoes_ep
    assert "limpar filtros" in botoes_ep
    assert "parar" in botoes_ep
    assert not hasattr(app, "chk_zerar_bap")
    for proibido in ("bap central", "pacote vm", "simular leitura", "simular todos", "hoje", "ontem", "7 dias", "30 dias"):
        assert all(proibido not in b for b in botoes_ep), f"Botão redundante/proibido encontrado: {proibido}"

    app.abas.select(app.aba_endpoints)
    app.var_carga_completa_bap.set(False)
    app._ao_alternar_carga_completa()
    app.update_idletasks()
    assert app.faixa_aviso_completa.winfo_manager() == ""

    app.var_carga_completa_bap.set(True)
    app._ao_alternar_carga_completa()
    app.update_idletasks()
    assert app.faixa_aviso_completa.winfo_manager() == "pack"

    confirmacoes = []
    monkeypatch.setattr(app, "_cliente", lambda **_kw: object())
    monkeypatch.setattr(app.banco, "detectar_base_legada", lambda: [])
    monkeypatch.setattr(messagebox, "askyesno", lambda titulo, msg: confirmacoes.append((titulo, msg)) or False)
    app._enviar()
    assert len(confirmacoes) == 1
    assert "carga completa" in confirmacoes[0][0].lower()
    assert app.rodando is False

    app.var_carga_completa_bap.set(False)
    app._ao_alternar_carga_completa()
    assert app.faixa_aviso_completa.winfo_manager() == ""


def test_log_unificado_em_endpoints_tempo_real_datas_trava_30_e_exportar_txt(app, tmp_path, monkeypatch):
    from tkinter import filedialog, messagebox
    from simulador import contrato as k
    from simulador.api import VERSAO_SIMULADOR

    app._limpar_filtros_endpoints()

    # Progresso em tempo real atualiza barra, rótulo e coluna Status do catálogo
    app._aplicar_progresso_live({
        "fase": "envio", "cadastro": "produto", "rotulo": "Produtos",
        "endpoint": "POST /v1/produtos/lotes", "indice": 5, "total_cadastros": 8,
        "lote_num": 2, "lotes_est": 4, "status": "enviando", "http_status": 202,
        "texto": "Enviando Produtos (5/8) · lote 2/4",
    })
    assert float(app.pb_live["value"]) > 0
    assert "Enviando Produtos" in str(app.lbl_live_status.cget("text"))
    assert "Lote 2/4" in app.grade_ep.item("POST /v1/produtos/lotes", "values")[3]

    # Trava 30% exibe botão contextual no rodapé
    app.banco.registrar_operacao_rest("estoque", "lote_completo", "POST /v1/estoque/lotes", "aguardando_confirmacao", 200, "lote-trava-ui", recebidas=50)
    app._atividade_atual = None
    app._listar_hist()
    item_trava = next(i for i in app.hist.get_children() if app.hist.item(i, "values")[4] == "A confirmar")
    app.hist.selection_set(item_trava)
    app._atualizar_detalhe_hist()
    assert app.bt_confirmar_inativacao.winfo_manager() == "pack"

    # Faixa vermelha compacta ao selecionar registro com erro por linha
    app.banco.registrar_operacao_rest(
        "cliente", "lote", "POST /v1/clientes/lotes", "concluido_com_erros", 200, "lote-err-ui",
        recebidas=10, com_erro=1,
        erros=[{"external_id": "CL-1", "campo": "endereco.cep", "codigo": "INVALIDO", "mensagem": "CEP obrigatório"}],
    )
    app._listar_hist()
    item_err = next(i for i in app.hist.get_children() if app.hist.item(i, "values")[4] == "Com recusas")
    app.hist.selection_set(item_err)
    app._atualizar_detalhe_hist()
    assert app.faixa_erro_log.winfo_manager() == "grid"
    assert "CEP obrigatório" in str(app.lbl_erro_log.cget("text"))

    # Filtro por dia De/Até + Exportar TXT sanitizado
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
    app._limpar_filtros_endpoints()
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
    app._limpar_filtros_endpoints()
    assert app.var_data_de.get() == "" and app.var_data_ate.get() == ""


def test_formulario_cliente_campos_aditivos_e_altura_tela(app, monkeypatch):
    from tkinter import messagebox

    def sem_confirmacao(*_args, **_kwargs):
        raise AssertionError("Aviso inesperado ao gravar cliente válido")

    monkeypatch.setattr(messagebox, "askyesno", sem_confirmacao)
    app._formulario("cliente", {
        "external_id": "CLI-V1020-UI",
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
        janela.bt_gravar.invoke()
        assert not janela.winfo_exists()
        [gravada] = [r for r in app.banco.linhas("cliente", "CLI-V1020-UI") if r["external_id"] == "CLI-V1020-UI"]
        assert gravada["inscricao_suframa"] == "200123456"
        assert gravada["credito_disponivel_cents"] == "75000"
        assert gravada["restringir_categorias"] == "1"
    finally:
        if janela.winfo_exists():
            janela.destroy()


def test_links_ambiente_saude_aviso_base_legada_e_reiniciar(app, monkeypatch):
    from tkinter import messagebox
    from simulador.api import Resposta, resumir_saude

    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: None)
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **kw: None)
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)

    app.vars["erp_url"].set("https://erp.macuxifdv.com.br")
    app._salvar_empresa(conectar=False)
    app.update_idletasks()

    assert app._urls_links_ambiente == {
        "erp": "https://erp.macuxifdv.com.br",
        "fdv": "https://fdv.macuxifdv.com.br",
        "biblioteca": "https://biblioteca.macuxifdv.com.br",
        "mail": "https://mail.macuxifdv.com.br",
    }
    assert str(app.lbl_links_ambiente["erp"].cget("text")) == "Macuxi ERP ↗"
    assert "erp.macuxifdv.com.br" in str(app.lbl_modo_badge.cget("text"))
    assert "API REST" not in str(app.lbl_modo_badge.cget("text"))
    assert app.faixa_empresa_status.winfo_manager() == "pack"

    # Troca de conector guarda o estado anterior em seu perfil.
    perguntas = []
    monkeypatch.setattr(messagebox, "askyesno", lambda tit, msg: perguntas.append((tit, msg)) or False)
    app.banco.salvar_cursor_recebimento("dest-ui", "pedidos", "2026-12-09T10:00:00.000Z", None, 1)
    app.vars["conector_id"].set("outroconector")
    app._salvar_empresa(conectar=False)
    assert perguntas == []
    assert not app.banco.tem_estado_sincronizacao()
    app.vars["conector_id"].set("bancocliente")
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    app._salvar_empresa(conectar=False)

    # Faixa condicional de saúde
    app._mostrar_saude_servidor(None)
    assert app.faixa_saude.winfo_manager() == ""
    app._mostrar_saude_servidor(
        resumir_saude(
            Resposta(200, {"versao": "v0.3.82", "modo": "operacao", "banco": "ok", "smtp": "ativo"}, latencia_ms=35),
        )
    )
    assert app.faixa_saude.winfo_manager() == "pack"
    assert "Servidor online · v0.3.82" in str(app.lbl_saude_resumo.cget("text"))

    # Reiniciar sincronização limpa cursores/retornos e preserva os 8 cadastros locais
    app.banco.gravar("produto", {"external_id": "P-REINICIO", "sku": "P-REINICIO", "nome": "Produto local"})
    app.banco.salvar_cursor_recebimento("dest-ui", "pedidos", "2026-12-09T10:00:00.000Z", None, 1)
    assert app.banco.tem_estado_sincronizacao() is True
    qtd_produtos_antes = app.banco.contar("produto")
    assert qtd_produtos_antes > 0
    app._reiniciar_sincronizacao()
    assert app.banco.tem_estado_sincronizacao() is False
    assert app.banco.contar("produto") == qtd_produtos_antes
    assert app.faixa_saude.winfo_manager() == ""


def test_recebimento_em_andamento_fica_no_perfil_que_iniciou(tmp_path, monkeypatch, biblioteca_tk):
    import threading

    from simulador import config
    from simulador.api import ClienteApi, Resposta
    from simulador.app import App
    from simulador.banco import EnvioLote

    monkeypatch.setenv("APPDATA", str(tmp_path))
    primeira = config.Empresa(
        erp_url="https://erp-a.example.test", conector_id="a", cnpj="11222333000181",
        nome_fantasia="Empresa A", empresa_conectada=True,
    )
    segunda = config.Empresa(
        erp_url="https://erp-b.example.test", conector_id="b", cnpj="12345678000195",
        nome_fantasia="Empresa B", empresa_conectada=True,
    )
    config.registrar_empresa_salva(segunda)
    primeira.empresas_salvas = segunda.empresas_salvas
    config.registrar_empresa_salva(primeira)
    config.salvar(primeira)
    janela = App()
    try:
        def mudar(conector):
            rotulo = next(rotulo for rotulo, item in janela._mapa_empresas_salvas.items()
                          if item["conector_id"] == conector)
            janela.grade_empresas.selection_set(rotulo)
            janela._ao_selecionar_empresa_salva()

        def listar(cli, recurso, **_):
            itens = [{"id": "pedido-a"}] if cli.conector_id == "a" and recurso == "pedidos" else []
            return Resposta(200, {"itens": itens, "servidor_em": "2026-12-11T12:00:00Z"})

        monkeypatch.setattr(ClienteApi, "listar_delta", listar)
        monkeypatch.setattr(janela, "_ler_chave_ativa", lambda *_: "chave-ficticia")
        banco_a = janela.banco.caminho
        janela.banco.gravar("filial", {"external_id": "filial-a"})
        pendente = EnvioLote("lote-a", "impressao-a", {"entidade": "filial"})
        janela.banco.preparar_envio("destino-a", "filial", pendente, None)
        threads = []
        iniciar = threading.Thread.start
        monkeypatch.setattr(threading.Thread, "start", lambda thread: threads.append(thread))

        janela._receber()
        [operacao] = threads
        mudar("b")
        assert janela.banco.caminho != banco_a
        assert janela.banco.contar("filial") == 0
        assert janela.banco.ler_envio("destino-a", "filial") is None
        iniciar(operacao)
        operacao.join(timeout=5)
        assert not operacao.is_alive()
        janela._ler_fila()
        assert janela.banco.contar_recebidos("pedidos_erp") == 0

        mudar("a")
        assert janela.banco.caminho == banco_a
        assert janela.banco.contar("filial") == 1
        assert janela.banco.ler_envio("destino-a", "filial") == pendente
        assert janela.banco.contar_recebidos("pedidos_erp") == 1
        destino = ClienteApi(primeira.erp_url, "a", "chave-ficticia").destino
        assert janela.banco.ler_cursor_recebimento(destino, "pedidos")
    finally:
        janela.banco.close()
        janela.destroy()


def test_v6_mrk_3c_01_assinatura_macuxi_erp_e_compatibilidade_appdata(app):
    from simulador import config
    from simulador.api import VERSAO_SIMULADOR
    from simulador.app import AZUL_NOITE

    assert VERSAO_SIMULADOR == "1.0.27"
    assert app.title() == f"Macuxi ERP · Simulador v{VERSAO_SIMULADOR}"
    assert "Macuxi FDV" not in app.title()
    assert str(app.faixa_cabecalho_marca.cget("bg")).upper() == AZUL_NOITE
    assert app._img_logo_macuxi_erp is not None
    assert app._img_logo_macuxi_erp.width() == 130
    assert app._img_logo_macuxi_erp.height() == 28
    assert str(app.lbl_marca_titulo.cget("text")) == "Macuxi ERP · Simulador"
    assert str(app.lbl_marca_subtitulo.cget("text")) == "Simulador · Banco local do cliente"
    # Compatibilidade de pasta e cofre existentes mantida intacta
    assert config.pasta_dados().name == "MacuxiFDV-Simulador"
    assert config.SERVICO_COFRE == "MacuxiFDV-Simulador"


def test_v6_ux_3c_04_campos_obrigatorios_rodape_desabilitado_colunas_e_contraste(app, tmp_path):
    from pathlib import Path
    from tkinter import ttk
    from simulador import app as mod_app

    s = ttk.Style(app)

    # 1) Campos obrigatórios nas duas fichas de conexão da aba Empresa
    for botao in (app.bt_nova_empresa, app.bt_editar_conexao):
        botao.invoke()
        janela = _janela_do_formulario(app)
        try:
            for nome in ("erp_url", "conector_id", "chave", "pasta_mockup"):
                estilo_ent = str(janela.entradas[nome].cget("style"))
                assert estilo_ent == ("ObrigatorioMono.TEntry" if nome == "pasta_mockup" else "Obrigatorio.TEntry")
                assert str(s.lookup(estilo_ent, "fieldbackground")).upper() == mod_app.CAMPO_OBRIG_BG
                assert str(s.lookup(estilo_ent, "bordercolor")).upper() == mod_app.CAMPO_OBRIG_BORDA
                _, ast = janela.rotulos[nome].winfo_children()
                assert str(ast.cget("text")) == "*"
                assert str(ast.cget("fg")).upper() == mod_app.VERMELHO
        finally:
            janela.bt_cancelar.invoke()

    # 2) Botões desabilitados legíveis (#EDF0F4 / #CBD5E1 / #475569)
    for estilo_bt in ("TButton", "Primary.TButton", "Danger.TButton"):
        mapa_bg = dict(s.map(estilo_bt, "background"))
        mapa_fg = dict(s.map(estilo_bt, "foreground"))
        mapa_bd = dict(s.map(estilo_bt, "bordercolor"))
        assert str(mapa_bg["disabled"]).upper() == mod_app.DESAB_BG
        assert str(mapa_fg["disabled"]).upper() == mod_app.DESAB_TEXTO
        assert str(mapa_bd["disabled"]).upper() == mod_app.DESAB_BORDA
    assert app.bt_parar.instate(("disabled",))

    # 3) Botões agrupados juntos no rodapé (sem divisão para extremidade direita)
    bts_emp = [w for w in app.rodape_empresa.winfo_children() if isinstance(w, ttk.Button)]
    assert [str(b.cget("text")) for b in bts_emp] == [
        "Nova empresa",
        "Editar conexão",
        "Carregar pasta CSV…",
        "Reiniciar sincronização",
        "Limpar chave",
    ]
    assert all(b.pack_info()["side"] == "left" for b in bts_emp)

    bts_ep_vis = [
        w for w in app.rodape_ep.winfo_children()
        if isinstance(w, ttk.Button) and w.winfo_manager() == "pack"
    ]
    assert all(b.pack_info()["side"] == "left" for b in bts_ep_vis)
    assert str(bts_ep_vis[0].cget("text")) == "Enviar tudo"
    assert str(bts_ep_vis[-1].cget("text")) == "Parar"

    # 4) Larguras mínimas das tabelas em Endpoints (sem truncamento em 1366 px)
    assert int(app.grade_ep.column("metodo", "minwidth")) >= 64
    assert int(app.grade_ep.column("caminho", "minwidth")) >= 170
    assert int(app.grade_ep.column("http", "minwidth")) >= 48
    assert int(app.grade_ep.column("status", "minwidth")) >= 96
    assert int(app.hist.column("em", "minwidth")) >= 112
    assert int(app.hist.column("operacao", "minwidth")) >= 88
    assert int(app.hist.column("recurso_rest", "minwidth")) >= 156
    assert int(app.hist.column("http_status", "minwidth")) >= 48
    assert int(app.hist.column("com_erro", "minwidth")) >= 48

    # 5) Seleção em tabelas com contraste >= 7:1 (#7FD1A8 / #FFFFFF sobre #1E3350)
    assert dict(s.map("Treeview", "background"))["selected"].upper() == mod_app.AZUL_NOITE
    assert dict(s.map("Treeview", "foreground"))["selected"].upper() == mod_app.BRANCO
    assert str(app.grade_ep.tag_configure("ok_sel", "foreground")).upper() == mod_app.SELECAO_OK_FG
    assert str(app.grade_ep.tag_configure("erro_sel", "foreground")).upper() == mod_app.BRANCO
    app._limpar_filtros_endpoints()
    app._atualizar_status_permissoes({
        "permissoes": [{"endpoint": "/v1/produtos", "tipo": "Cadastro", "liberado": True, "situacao": "200 OK · Liberado"}],
        "erros_403": [],
    })
    app.grade_ep.selection_set("GET /v1/produtos")
    app._atualizar_tags_selecao_treeview(app.grade_ep)
    assert "ok_sel" in app.grade_ep.item("GET /v1/produtos", "tags")
    app.grade_ep.selection_set("GET /v1/filiais")
    app._atualizar_tags_selecao_treeview(app.grade_ep)
    assert "ok" in app.grade_ep.item("GET /v1/produtos", "tags")
    app._limpar_resultados_endpoints()

    # 6) Popup Conferência CSV: botões juntos, colunas sem truncamento e sem colunas vazias quando OK
    pasta_oficial = Path(__file__).resolve().parent.parent / "mockup-data"
    pasta_ok = tmp_path / "v6-csv-ok"
    pasta_ok.mkdir()
    pasta_err = tmp_path / "v6-csv-err"
    pasta_err.mkdir()
    for arq in pasta_oficial.glob("*.csv"):
        trecho = "\n".join(arq.read_text(encoding="utf-8-sig").splitlines()[:10]) + "\n"
        (pasta_ok / arq.name).write_text(trecho, encoding="utf-8")
        if arq.name != "cliente.csv":
            (pasta_err / arq.name).write_text(trecho, encoding="utf-8")

    jan_ok = app._carregar_pasta_csv(pasta_forcada=pasta_ok)
    try:
        bts_csv = [w for w in jan_ok._rodape_csv.winfo_children() if isinstance(w, ttk.Button)]
        assert [str(b.cget("text")) for b in bts_csv] == [
            "Confirmar e ir para Endpoints",
            "Escolher outra pasta…",
            "Fechar",
        ]
        assert all(b.pack_info()["side"] == "left" for b in bts_csv)
        assert tuple(jan_ok._grade_csv["columns"]) == ("arquivo", "rotulo", "status", "linhas")
        assert int(jan_ok._grade_csv.column("arquivo", "minwidth")) >= 190
        assert int(jan_ok._grade_csv.column("rotulo", "minwidth")) >= 185
    finally:
        if jan_ok and jan_ok.winfo_exists():
            jan_ok.destroy()

    jan_err = app._carregar_pasta_csv(pasta_forcada=pasta_err)
    try:
        assert "detalhe" in tuple(jan_err._grade_csv["columns"])
        assert int(jan_err._grade_csv.column("arquivo", "minwidth")) >= 180
        assert jan_err._bt_confirmar.instate(("disabled",))
    finally:
        if jan_err and jan_err.winfo_exists():
            jan_err.destroy()


def test_v6_rd_3c_04_zero_nomes_sql_crus_nas_tabelas_e_formulario(app):
    from tkinter import ttk
    from simulador import contrato as k

    app.banco.gravar_recebidos("pedidos_erp", [
        {
            "id": "ped-v6-1",
            "external_id": "0101001-900012",
            "numero_erp": "900012",
            "cliente_external_id": "000015-01",
            "filial_external_id": "0101001",
            "status": "aprovado",
            "total_cents": 248000,
            "updated_at": "2026-12-12T17:51:34.000Z",
        },
    ])
    app._alternar_painel_dir("dados")

    # Confere pedidos recebidos: cabeçalhos amigáveis idênticos à V6 e total formatado em R$
    _selecionar_endpoint_por_recurso(app, "pedidos")
    cabs_ped = [str(app.grade_dados.heading(c, "text")) for c in app.grade_dados["columns"]]
    assert "Código externo" in cabs_ped
    assert "Nº pedido ERP" in cabs_ped
    assert "Cód. cliente" in cabs_ped
    assert "Cód. filial" in cabs_ped
    assert "Situação" in cabs_ped
    assert "Total" in cabs_ped
    assert all("_" not in h for h in cabs_ped)
    vals_ped = app.grade_dados.item("ped-v6-1", "values")
    idx_total = list(app.grade_dados["columns"]).index("total_cents")
    assert vals_ped[idx_total] == "R$ 2.480,00"

    # Confere TODOS os 8 cadastros locais + 4 retornos do ERP: zero nome SQL cru com "_" nos cabeçalhos
    for rec in (*k.RECURSOS_CADASTROS_REST, "pedidos", "pre-cadastros", "notas-fiscais", "titulos"):
        _selecionar_endpoint_por_recurso(app, rec)
        cabs = [str(app.grade_dados.heading(c, "text")) for c in app.grade_dados["columns"]]
        assert cabs, f"sem colunas para {rec}"
        for h in cabs:
            assert "_" not in h, f"Cabeçalho SQL cru encontrado em {rec}: {h!r}"
        titulo_painel = str(app.painel_dir.cget("text"))
        for tabela_crua in ("pedidos_erp", "pre_cadastros_erp", "notas_fiscais_erp", "titulos_erp", "forma_pagamento", "prazo_pagamento"):
            assert tabela_crua not in titulo_painel

    # Formulário: campos obrigatórios destacados e zero rótulo SQL cru com "_"
    app._formulario("filial", {"external_id": "F-V6", "codigo": "9901", "nome": "Filial V6"}, novo=True)
    jan = _janela_do_formulario(app)
    try:
        corpo = jan.corpo
        entries_obrig = [w for w in corpo.winfo_children() if isinstance(w, ttk.Entry) and str(w.cget("style")) == "Obrigatorio.TEntry"]
        assert len(entries_obrig) >= 3  # external_id, codigo, nome
        for w in corpo.winfo_children():
            if isinstance(w, ttk.Label):
                assert "_" not in str(w.cget("text"))
    finally:
        if jan.winfo_exists():
            jan.destroy()



def test_lote_recusado_nao_permite_confirmar_inativacao(app, monkeypatch):
    from tkinter import simpledialog

    def proibido(*args, **kwargs):
        raise AssertionError("Não deve solicitar token em um lote com erros")

    monkeypatch.setattr(simpledialog, "askstring", proibido)
    app.banco.registrar_operacao_rest(
        "produto", "lote_completo", "POST /v1/produtos/lotes", "aguardando_confirmacao", 200, "lote-recusa",
        recebidas=4695, com_erro=4695,
    )
    app._listar_hist()
    app.hist.selection_set("0")
    app._atualizar_detalhe_hist()
    assert app.bt_confirmar_inativacao.winfo_manager() == ""
    assert app.faixa_erro_log.winfo_manager() == "grid"
    app._confirmar_inativacao()
