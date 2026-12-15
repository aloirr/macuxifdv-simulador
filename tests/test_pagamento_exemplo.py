"""Baterias com cadastros fictícios no SQLite e respostas do ERP sem rede."""
import pytest

from simulador import endpoints as ep
from simulador.api import ClienteApi, Resposta, SimuladorEndpoints
from simulador.banco import Banco


FORMAS = "/formas-pagamento"
PRAZOS = "/prazos-pagamento"
CODIGOS = {"BOLETO": "15", "CARTAO_DEBITO": "04", "CARTAO_CREDITO": "03", "DINHEIRO": "01", "PIX": "17"}


class ErpPagamento(ClienteApi):
    def __init__(self):
        super().__init__("https://erp.exemplo.invalid", "simulador", "")
        self.formas = [
            {"codigo": codigo.lower(), "tpag": tpag, "external_id": f"ERP/{codigo}", "ativo": True}
            for codigo, tpag in CODIGOS.items()
        ]
        self.prazos = [{"external_id": "PRAZO-ERP", "id": "id-prazo-erp", "forma_codigo": "BOLETO"}]
        self.respostas = {}
        self.chamadas = []

    def _chamar(self, metodo, caminho, corpo=None, idem=None, cabecalhos_extras=None):
        rota = caminho.split("?")[0]
        self.chamadas.append((metodo, rota, corpo))
        if (metodo, rota) in self.respostas:
            resposta = self.respostas[metodo, rota]
            return resposta(corpo) if callable(resposta) else resposta
        if metodo == "GET" and rota in (FORMAS, PRAZOS):
            return Resposta(200, {"itens": self.formas if rota == FORMAS else self.prazos, "tem_mais": False})
        if metodo == "POST" and rota.endswith("/lotes"):
            return Resposta(202, {"lote_id": "lote-de-teste"})
        if metodo == "POST" and rota.endswith("/confirmar-inativacao"):
            return Resposta(412, {"codigo": "PRECONDICAO_FALHOU"})
        if metodo == "DELETE" and rota.startswith("/titulos/"):
            return Resposta(422, {"codigo": "RN-FAT-06"})
        if metodo == "POST" and (corpo or {}).get("external_id"):
            return Resposta(201, {"id": f"id-criado{rota}", **corpo})
        return Resposta(200, {"itens": []})

    def escritas(self, recurso):
        return [(m, r, c) for m, r, c in self.chamadas if m != "GET" and r.startswith(recurso)]


@pytest.fixture
def simulador():
    with Banco(":memory:") as banco:
        banco.gravar("forma_pagamento", {"external_id": "LOCAL-FORMA", "codigo": "PIX", "ativo": "1"})
        banco.gravar("prazo_pagamento", {"external_id": "LOCAL-PRAZO", "forma_external_id": "LOCAL-FORMA"})
        yield SimuladorEndpoints(banco, ErpPagamento())


def conferir_ciclo(erp, recurso):
    criacao, patch, put, lote, exclusao = erp.escritas(recurso)
    assert criacao[:2] == ("POST", recurso)
    registro = criacao[2]
    assert registro["external_id"].startswith("TST-")
    alvo = f"{recurso}/ext:{registro['external_id']}"
    assert ("GET", alvo, None) in erp.chamadas
    assert patch[:2] == ("PATCH", alvo)
    assert put == ("PUT", alvo, registro)
    assert lote[:2] == ("POST", f"{recurso}/lotes")
    assert lote[2]["modo"] == "delta"
    linha, = lote[2]["registros"]
    assert {k: v for k, v in linha.items() if k != "alterado_em"} == registro
    assert exclusao == ("DELETE", alvo, None)
    return registro


@pytest.mark.parametrize("metodo, caminho", [("POST", ""), ("POST", "/lotes"), ("PUT", "/{id}")])
def test_previa_local_nao_duplica_pix_nem_inventa_identificador_do_vinculo(simulador, metodo, caminho):
    banco = simulador.banco
    banco.gravar("forma_pagamento", {"external_id": "LOCAL-FORMA", "codigo": "PIX", "ativo": "sim"})
    forma = ep.buscar_endpoint(metodo, f"/v1{FORMAS}{caminho}")
    prazo = ep.buscar_endpoint(metodo, f"/v1{PRAZOS}{caminho}")

    def linha(spec):
        _, _, corpo = ep.gerar_exemplo_endpoint(spec, banco=banco)
        return corpo["registros"][0] if caminho == "/lotes" else corpo

    assert linha(forma)["codigo"] == "BOLETO"
    assert linha(prazo)["forma_external_id"] == "LOCAL-FORMA"
    for codigo in CODIGOS:
        if codigo != "PIX":
            banco.gravar("forma_pagamento", {"external_id": f"LOCAL-{codigo}", "codigo": codigo})
    assert ep.gerar_exemplo_endpoint(forma, banco=banco)[2] == {}
    assert linha(prazo)["forma_external_id"] == "LOCAL-FORMA"


def test_cinco_formas_ativas_consulta_pix_e_cria_apenas_prazo_ficticio(simulador):
    erp = simulador.cliente
    res = simulador.simular_todos(somente_leitura=False)

    assert res["total"] == len(erp.chamadas) == 81
    assert res["sucesso_2xx"] == 79 and res["pre_condicao"] == 2 and res["erros"] == 0
    assert res["nao_aplicavel"] == 5
    pulados = {s.id for s in ep.CATALOGO_ENDPOINTS_REST if s.cadastro_local == "forma_pagamento" and not s.eh_leitura}
    assert set(res["nao_aplicaveis"]) == pulados
    assert len({r.spec.id for r in res["resultados"]} | pulados) == res["esperado"] == 86
    assert not erp.escritas(FORMAS)
    assert ("GET", f"{FORMAS}/ext:ERP%2FPIX", None) in erp.chamadas
    prazo = conferir_ciclo(erp, PRAZOS)
    assert prazo["forma_external_id"] == "ERP/PIX" and prazo["parcelas_dias"] == "0"
    assert erp.escritas("/pedidos")[1][2]["condicao_pagamento_id"] == f"id-criado{PRAZOS}"
    historico = simulador.banco.historico(limite=100, operacao="simulacao")
    assert len(historico) == 86
    ignorados = [h for h in historico if h["status"] == "nao_aplicavel"]
    assert {h["recurso_rest"] for h in ignorados} == pulados
    assert all(h["http_status"] is None and h["recebidas"] == h["com_erro"] == 0 for h in ignorados)
    assert all("códigos" in h["detalhe"] for h in ignorados)


@pytest.mark.parametrize("livre", CODIGOS)
def test_codigo_livre_usa_mesma_forma_no_ciclo_inteiro(simulador, livre):
    erp = simulador.cliente
    erp.prazos = []
    for item in erp.formas:
        if item["codigo"] == livre.lower():
            item["ativo"] = False
    res = simulador.simular_todos(somente_leitura=False)
    assert res["total"] == 86 and res["sucesso_2xx"] == 84 and res["nao_aplicavel"] == 0
    assert {r.spec.id for r in res["resultados"]} == {s.id for s in ep.CATALOGO_ENDPOINTS_REST}
    assert res["erros"] == 0 and res["pre_condicao"] == 2
    forma = conferir_ciclo(erp, FORMAS)
    assert forma["codigo"] == livre
    assert conferir_ciclo(erp, PRAZOS)["forma_external_id"] == forma["external_id"]
    assert livre in erp.escritas("/clientes")[0][2]["formas_pagamento"]


def test_prazo_que_ja_usa_pix_tambem_reserva_o_codigo(simulador):
    erp = simulador.cliente
    erp.formas[-1]["deleted_at"] = "2026-12-01T00:00:00Z"
    erp.prazos.append({"forma_tpag": "17", "forma_external_id": "PIX-ANTIGO"})
    simulador.simular_todos(somente_leitura=False)
    assert not erp.escritas(FORMAS)
    assert conferir_ciclo(erp, PRAZOS)["forma_external_id"] == "ERP/BOLETO"


@pytest.mark.parametrize("campo", ["forma_nome", "forma_tpag", "forma_codigo"])
@pytest.mark.parametrize("ativo", [True, False])
def test_prazo_irmao_divergente_impede_propagacao_mesmo_inativo(simulador, campo, ativo):
    erp = simulador.cliente
    erp.formas[-1].update(codigo="PIX", nome="Pix atual")
    atual = {"forma_external_id": "ERP/PIX", "forma_codigo": "PIX", "forma_nome": "Pix atual", "forma_tpag": "17"}
    erp.prazos = [
        {**atual, "id": "1", "ativo": ativo, campo: "antigo"},
        {**atual, "id": "2", "ativo": True},
    ]
    simulador.simular_todos(somente_leitura=False)
    assert not erp.escritas(FORMAS)
    assert conferir_ciclo(erp, PRAZOS)["forma_external_id"] == "ERP/BOLETO"


def test_sem_vinculo_coerente_nao_grava_prazos_e_irmaos_identicos_permanecem_validos(simulador):
    erp = simulador.cliente
    for forma in erp.formas:
        forma["nome"] = "Nome atual"
        erp.prazos.append({"forma_external_id": forma["external_id"], "forma_codigo": forma["codigo"],
                           "forma_tpag": forma["tpag"], "forma_nome": "Nome antigo"})
    simulador.simular_todos(somente_leitura=False)
    assert not erp.escritas(FORMAS) and not erp.escritas(PRAZOS)
    erp.prazos[-1]["forma_nome"] = "Nome atual"
    simulador.simular_todos(somente_leitura=False)
    assert conferir_ciclo(erp, PRAZOS)["forma_external_id"] == "ERP/PIX"


def test_prazo_inativo_sem_id_externo_tambem_impede_a_adocao_pelo_codigo(simulador, monkeypatch):
    from uuid import UUID

    monkeypatch.setattr("simulador.api.uuid4", lambda: UUID("12345678-1234-4123-8123-123456789abc"))
    erp = simulador.cliente
    erp.prazos.append({"ativo": False, "codigo": "P12345678", "external_id": None})
    res = simulador.simular_todos(somente_leitura=False)
    assert not erp.escritas(PRAZOS)
    assert "código" in res["nao_aplicaveis"]["POST /v1/prazos-pagamento"]
    assert ("GET", f"{PRAZOS}/ext:PRAZO-ERP", None) in erp.chamadas


@pytest.mark.parametrize("ausente", [True, False])
def test_nao_usa_forma_sem_tpag_nem_primeira_linha_local_como_vinculo(simulador, ausente):
    erp = simulador.cliente
    for forma in erp.formas:
        if ausente:
            forma.pop("tpag")
        else:
            forma["tpag"] = None
    res = simulador.simular_todos(somente_leitura=False)
    assert not erp.escritas(FORMAS) and not erp.escritas(PRAZOS)
    assert "Nenhuma forma ativa" in res["nao_aplicaveis"]["POST /v1/prazos-pagamento"]


@pytest.mark.parametrize("recurso", [FORMAS, PRAZOS])
@pytest.mark.parametrize("resposta", [
    Resposta(409, {"codigo": "CONFLITO"}),
    Resposta(403, {"codigo": "ESCOPO_INSUFICIENTE"}),
    Resposta(201, {"external_id": "OUTRO-ID"}),
])
def test_criacao_nao_confirmada_nao_autoriza_edicao_lote_ou_limpeza(simulador, recurso, resposta):
    erp = simulador.cliente
    erp.formas.pop()  # PIX disponível na consulta
    erp.respostas["POST", recurso] = resposta
    erp.respostas["GET", f"{PRAZOS}/ext:PRAZO-ERP"] = Resposta(200, erp.prazos[0])
    res = simulador.simular_todos(somente_leitura=False)
    assert res["bloqueado_403"] == int(resposta.status == 403)
    assert res["pre_condicao"] == 2 + int(resposta.status == 409)
    assert res["nao_aplicavel"] == 4
    tentativa, = erp.escritas(recurso)
    assert tentativa[:2] == ("POST", recurso)
    if recurso == FORMAS:
        assert conferir_ciclo(erp, PRAZOS)["forma_external_id"] == "ERP/BOLETO"
    else:
        assert "condicao_pagamento_id" not in erp.escritas("/pedidos")[1][2]


@pytest.mark.parametrize("recurso", [FORMAS, PRAZOS])
@pytest.mark.parametrize("resposta", [
    Resposta(403, {}), Resposta(200, {"itens": [], "tem_mais": True}), Resposta(200, {"itens": 3}),
    Resposta(200, {"itens": [], "tem_mais": False, "proximo_cursor": "outra-pagina"}),
])
def test_consulta_incompleta_bloqueia_escrita_sem_recorrer_ao_sqlite(simulador, recurso, resposta):
    erp = simulador.cliente
    erp.respostas["GET", recurso] = resposta
    res = simulador.simular_todos(somente_leitura=False)
    assert not erp.escritas(FORMAS) and not erp.escritas(PRAZOS)
    assert res["total"] + res["nao_aplicavel"] == 86
    assert res["bloqueado_403"] == int(resposta.status == 403)


def test_pix_na_ultima_pagina_impede_segunda_forma_sem_inflar_cobertura(simulador):
    erp = simulador.cliente
    paginas = iter([
        Resposta(200, {"itens": erp.formas[:-1], "tem_mais": True, "proximo_cursor": "pagina-2"}),
        Resposta(200, {"itens": erp.formas[-1:], "tem_mais": False}),
    ])
    erp.respostas["GET", FORMAS] = lambda _: next(paginas)
    res = simulador.simular_todos(somente_leitura=False)
    assert not erp.escritas(FORMAS)
    assert conferir_ciclo(erp, PRAZOS)["forma_external_id"] == "ERP/PIX"
    assert any("cursor=pagina-2" in item.caminho_resolvido for item in res["resultados"])
    assert res["total"] == 82 and res["paginas_adicionais"] == 1
    assert len({r.spec.id for r in res["resultados"]}) + res["nao_aplicavel"] == res["esperado"] == 86


@pytest.mark.parametrize("recusada", [True, False])
def test_erro_ou_cursor_repetido_na_segunda_pagina_nao_autoriza_escrita(simulador, recusada):
    erp = simulador.cliente
    pagina = Resposta(200, {"itens": erp.prazos, "tem_mais": True, "proximo_cursor": "repetido"})
    paginas = iter([pagina, Resposta(403, {}) if recusada else pagina])
    erp.respostas["GET", PRAZOS] = lambda _: next(paginas)
    res = simulador.simular_todos(somente_leitura=False)
    assert res["paginas_adicionais"] == 1 and res["bloqueado_403"] == int(recusada)
    assert not erp.escritas(FORMAS) and not erp.escritas(PRAZOS)


def test_leitura_mantem_os_31_gets(simulador):
    res = simulador.simular_todos(somente_leitura=True)
    chamadas = simulador.cliente.chamadas
    assert res["total"] == res["sucesso_2xx"] == len(chamadas) == 31
    assert res["nao_aplicavel"] == 0 and all(m == "GET" for m, _, _ in chamadas)
    assert {r.spec.id for r in res["resultados"]} == {s.id for s in ep.CATALOGO_ENDPOINTS_REST if s.eh_leitura}
    assert ("GET", f"{FORMAS}/ext:ERP%2FBOLETO", None) in chamadas
    assert ("GET", f"{PRAZOS}/ext:PRAZO-ERP", None) in chamadas


def test_exemplos_individuais_de_escrita_nao_usam_linha_local_nem_id_consultado(simulador):
    ctx = {"forma_pagamento_external_id": "ERP/PIX", "prazo_pagamento_external_id": "PRAZO-ERP"}
    for spec in ep.CATALOGO_ENDPOINTS_REST:
        if spec.cadastro_local not in ("forma_pagamento", "prazo_pagamento") or spec.eh_leitura:
            continue
        params, _, corpo = ep.gerar_exemplo_endpoint(spec, banco=simulador.banco, contexto=ctx)
        if spec.parametros_caminho:
            assert params["id"].startswith("ext:TST-")
        if spec.metodo in ("POST", "PUT"):
            linha = corpo["registros"][0] if spec.caminho.endswith("/lotes") else corpo
            assert linha["external_id"].startswith("TST-")
            if spec.cadastro_local == "prazo_pagamento":
                assert linha["forma_external_id"] == "ERP/PIX"


@pytest.mark.parametrize("recurso", ["/pedidos", "/pre-cadastros", "/titulos"])
@pytest.mark.parametrize("status", [200, 403, 409])
def test_consulta_ou_repeticao_nao_autoriza_escrita_sobre_registro_existente(simulador, recurso, status):
    erp = simulador.cliente
    erp.respostas["GET", recurso] = Resposta(200, {"itens": [{"id": "id-existente"}]})
    erp.respostas["POST", recurso] = lambda corpo: Resposta(status, {
        "id": "id-existente", "external_id": corpo["external_id"],
    })
    res = simulador.simular_todos(somente_leitura=False)
    assert ("GET", f"{recurso}/id-existente", None) in erp.chamadas
    assert not any(
        metodo != "GET" and rota.startswith(recurso + "/") and rota != "/pedidos/simular-impostos"
        for metodo, rota, _ in erp.chamadas
    )
    assert f"DELETE /v1{recurso}/{{id}}" in res["nao_aplicaveis"]


def test_baixa_e_retorno_nao_trocam_o_id_dos_alvos_de_limpeza(simulador):
    erp = simulador.cliente
    erp.respostas["POST", "/pedidos"] = lambda c: Resposta(201, {"id": "novo-pedido", **c})
    erp.respostas["POST", "/titulos"] = lambda c: Resposta(201, {"id": "novo-titulo", **c})
    erp.respostas["POST", "/pedidos/novo-pedido/retorno"] = Resposta(200, {"id": "id-do-retorno"})
    erp.respostas["POST", "/titulos/novo-titulo/baixas"] = Resposta(201, {"id": "id-da-baixa"})
    simulador.simular_todos(somente_leitura=False)
    assert ("DELETE", "/pedidos/novo-pedido", None) in erp.chamadas
    assert ("DELETE", "/titulos/novo-titulo", None) in erp.chamadas


def test_colisao_na_outra_pagina_bloqueia_ate_o_post_que_pode_alterar_vencimento(simulador, monkeypatch):
    from uuid import UUID

    monkeypatch.setattr("simulador.api.uuid4", lambda: UUID("12345678-1234-4123-8123-123456789abc"))
    erp = simulador.cliente
    paginas = iter([
        Resposta(200, {"itens": [{"id": "primeiro"}], "tem_mais": True, "proximo_cursor": "pagina-2"}),
        Resposta(200, {"itens": [{"id": "segundo", "external_id": "TST-123456781234-1"}]}),
    ])
    erp.respostas["GET", "/titulos"] = lambda _: next(paginas)
    res = simulador.simular_todos(somente_leitura=False)
    assert not erp.escritas("/titulos")
    assert "já pertence" in res["nao_aplicaveis"]["POST /v1/titulos"]


def test_falha_ao_criar_produto_nao_reaproveita_produto_do_erp_no_saldo(simulador):
    erp = simulador.cliente
    erp.respostas["POST", "/produtos"] = Resposta(409, {"codigo": "CONFLITO"})
    erp.respostas["GET", "/produtos"] = Resposta(200, {"itens": [{"external_id": "PRODUTO-ERP"}]})
    simulador.simular_todos(somente_leitura=False)
    assert len(erp.escritas("/produtos")) == 1
    assert not erp.escritas("/estoque") and not erp.escritas("/precos")
    assert not erp.escritas("/clientes")
    assert all(rota == "/pedidos/simular-impostos" for _, rota, _ in erp.escritas("/pedidos"))


def test_exemplos_avulsos_nao_alteram_pedidos_titulos_pre_cadastros_ou_saldos_locais(simulador):
    banco = simulador.banco
    for tabela in ("pedidos_erp", "titulos_erp", "pre_cadastros_erp"):
        banco.gravar_recebidos(tabela, [{"id": "ID-LOCAL"}])
    for cad in ("filial", "produto", "estoque"):
        banco.gravar(cad, {"external_id": "ID-LOCAL", "ativo": "1"})
    for spec in ep.CATALOGO_ENDPOINTS_REST:
        if spec.eh_leitura or spec.recurso not in ("pedidos", "titulos", "pre-cadastros", "estoque"):
            continue
        params, _, corpo = ep.gerar_exemplo_endpoint(spec, banco=banco)
        assert params.get("id") != "ID-LOCAL"
        if spec.caminho == "/estoque/lotes":
            reg, = corpo["registros"]
            assert reg["filial_external_id"].startswith("TST-")
            assert reg["produto_external_id"].startswith("TST-")


def test_historico_nao_autoriza_confirmacao_de_lote_alheio(simulador):
    erp = simulador.cliente
    simulador.banco.registrar_operacao_rest("produto", "lote", "POST /v1/produtos/lotes", "ok", 200, "anterior")
    for rec in ep.RECURSO_PARA_CADASTRO_LOCAL:
        erp.respostas["POST", f"/{rec}/lotes"] = Resposta(403, {})
    erp.respostas["GET", "/lotes/anterior"] = Resposta(200, {"lote_id": "anterior"})
    res = simulador.simular_todos(somente_leitura=False)
    assert ("GET", "/lotes/anterior", None) in erp.chamadas
    assert not erp.escritas("/lotes/")
    assert "POST /v1/lotes/{id}/confirmar-inativacao" in res["nao_aplicaveis"]
