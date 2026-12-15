"""Preservação de referências na massa, na ficha e no contrato de saída."""
import json

import pytest

from simulador import contrato as k
from simulador.banco import Banco
from simulador.referencias import colunas_referencias, parse_referencias


@pytest.mark.parametrize(("texto", "pares"), [
    ("REFERENCIAS CRUZADAS: Expedibor W-60.028K", [("Expedibor", "W-60.028K")]),
    ("Valeo 827483", [("Valeo", "827483")]),
    ("SKF VKHB 2218 / FAG 32218", [("SKF", "VKHB 2218"), ("FAG", "32218")]),
    ("REFERENCIAS CRUZADAS: SK926S", [("", "SK926S")]),
    ("COFAP PN: 32208, 35937; 00998 | 00880", [("COFAP", "32208"), ("COFAP", "35937")]),
    ("CROSS REFERENCES - TRW PN: BLS4375, JTSB0004, AXIOS PN: BR19253102125",
     [("TRW", "BLS4375"), ("TRW", "JTSB0004"), ("AXIOS", "BR19253102125")]),
    ("REFERENCIAS CROSS FARJ: 000 254 14 47 (MERCEDES BENZ) 1518246 (DAF)",
     [("MERCEDES BENZ", "000 254 14 47"), ("DAF", "1518246")]),
    ("WABCO PN: 970 051 128 0 (WABCO) 970 051 186 0 (WABCO), Wabco: 9700511280",
     [("WABCO", "970 051 128 0"), ("WABCO", "970 051 186 0")]),
    ("TIMKEN: GE 25 KRRB (INA205)", [("TIMKEN", "GE 25 KRRB (INA205)")]),
    ("CADASTRO MASTER DESCRIÇÃO - BAPTA PN: 02117; DESCRIÇÃO DO PRODUTO ANTIGO: SOMENTE",
     [("BAPTA", "02117")]),
    ("CÓD. ORIGINAL: 1L5Z-3504-DA/RM; OEM: A 3454608101; OEM: MB 892982",
     [("CÓD. ORIGINAL", "1L5Z-3504-DA/RM"), ("OEM", "A 3454608101"), ("OEM", "MB 892982")]),
    ("OEM: LR014405/ LR014406/; OEM: 123456 010203", [("OEM", c) for c in ("LR014405", "LR014406", "123456", "010203")]),
    ("3-RHO: 11333; 3RHO: 11333; AXIOS PN: 0; AXIOS: -", [("3-RHO", "11333"), ("3RHO", "11333")]),
    ("DS: 30046TD / .TE", [("DS", "30046TD / .TE")]),
])
def test_exemplos_da_fonte(texto, pares):
    assert parse_referencias(texto) == pares


def test_lista_inteira_ate_o_limite_sem_truncamento():
    pares = [("Fabricante", str(1000 + n)) for n in range(32)]
    texto = ";".join(f"{m}: {c}" for m, c in pares)
    linha = dict(external_id="P", sku="P", nome="Exemplo", unidade="UN", **colunas_referencias(parse_referencias(texto)))
    reg, erros = k.para_registro("produto", linha)
    assert erros == []
    assert reg["referencias"] == [{"marca_nome": m, "codigo": c} for m, c in pares]
    with pytest.raises(ValueError, match="32"):
        parse_referencias(texto + ";Fabricante: 9999")


@pytest.mark.parametrize("referencia", [{"referencia_1": "01234"},
    {"referencias_adicionais": json.dumps([{"codigo": "123", "marca_nome": "A"}])}])
def test_remocao_explicita_limpa_lista_no_delta_mesmo_apos_reabrir(tmp_path, referencia):
    caminho = tmp_path / "sim.db"
    produto = dict(external_id="P", sku="P", nome="Produto", unidade="UN")
    with Banco(caminho) as banco:
        banco.gravar("produto", dict(produto, **referencia))
        assert banco.gravar_manual("produto", produto, banco.obter("produto", "P"))
    with Banco(caminho) as banco:
        for _ in range(2):
            linha = banco.obter("produto", "P")
            reg, erros = k.para_registro("produto", linha)
            assert not erros and reg["referencias"] == []
            assert banco.gravar_manual("produto", dict(produto, nome="Atualizado"), linha)
        banco.importar_linhas("produto", [dict(produto, nome="Alterado")], cabecalho=set(produto))
        assert k.para_registro("produto", banco.obter("produto", "P"))[0]["referencias"] == []
    assert "referencias" not in k.para_registro("produto", produto)[0]


@pytest.mark.parametrize(("texto", "esperado"), [
    ("SKF: BT10507, 594 A/592 A/VM900", ("SKF", "594 A/592 A/VM900")),
    ("FAG: 6208-ZE, 6208-Z-HLH E", ("FAG", "6208-Z-HLH E")),
    ("Cofap GP33190 / Monroe SP354", ("Monroe", "SP354")),
    ("Cofap GP33191 / Monroe SP355", ("Monroe", "SP355")),
    ("FORD: ORIGINAL MOTORCRAFT DCP12C299B1B", ("FORD", "DCP12C299B1B")),
])
def test_codigos_compostos_e_caminho_do_fabricante(texto, esperado):
    assert esperado in parse_referencias(texto)


@pytest.fixture
def servidor_catalogo(monkeypatch):
    import io
    import urllib.request

    from simulador.api import ClienteApi

    produto = {"properties": {"aplicacao": {"maxLength": 20_000}, "referencias": {"maxItems": 10}}}
    chamadas = []

    def responder(req, **kwargs):
        chamadas.append((req.method, req.full_url))
        if req.full_url.endswith("/openapi.json"):
            assert req.get_header("Cache-control") == "no-cache"
            assert not any(h.lower() in ("authorization", "x-macuxi-conector-id") for h in req.headers)
            corpo = {"components": {"schemas": {"ProdutoEntrada": produto}}}
        else:
            corpo = {"cursor": None}
        resposta = io.BytesIO(json.dumps(corpo).encode())
        resposta.status = 200
        return resposta

    monkeypatch.setattr(urllib.request, "urlopen", responder)
    return ClienteApi("https://erp.example", "teste", "ficticia"), produto, chamadas


@pytest.mark.parametrize("campo,valor", [
    ("aplicacao", "á" * 2_001), ("aplicacao", "🚗" * 1_001),
    ("referencias", [{"codigo": str(i)} for i in range(4)]),
])
def test_servidor_antigo_aceita_mas_corta_nao_transmitir(servidor_catalogo, campo, valor):
    from simulador.api import ErroLimiteCatalogo

    cli, produto, chamadas = servidor_catalogo
    for limites in [None, "inválido", {"aplicacao": 1_000, "referencias": 3}]:
        if limites is not None:
            produto["x-macuxi-limites-catalogo"] = limites
        with pytest.raises(ErroLimiteCatalogo):
            cli.atualizar_parcial("produto", "P", {campo: valor})
    assert chamadas == [("GET", "https://erp.example/v1/openapi.json")] * 3


def test_cadastro_antigo_nao_faz_consulta_extra(servidor_catalogo):
    cli, _, chamadas = servidor_catalogo
    cli.criar_unitario("produto", {"aplicacao": "a" * 2000, "referencias": [{"codigo": str(i)} for i in range(3)]})
    cli.atualizar_parcial("produto", "P", {"referencias": [], "aplicacao": None})
    cli.enviar_lote("cliente", {"registros": [{"aplicacao": "a" * 3000}]}, "cliente")
    assert [metodo for metodo, _ in chamadas] == ["POST", "PATCH", "POST"]


@pytest.mark.parametrize("legado", [False, True])
def test_mede_o_maior_de_cada_campo_e_revalida_servidor(servidor_catalogo, legado):
    from simulador import config
    from simulador.api import ClienteApi, ErroLimiteCatalogo

    cli, produto, chamadas = servidor_catalogo
    if legado:
        cli = ClienteApi(cli.base_url, cli.conector_id, cli.chave, config.MODO_ENTRADA_LEGADO)
    refs = [{"codigo": str(i)} for i in range(32)]
    a, b = {"referencias": refs}, {"aplicacao": "🚗" * 20_000}
    limites = {"aplicacao": 20_000, "referencias": 32}
    produto["x-macuxi-limites-catalogo"] = limites
    cli.enviar(k.envelope("produto", [a, b], None), "a")
    for excessivo in ({"referencias": refs + [{"codigo": "extra"}]}, {"aplicacao": b["aplicacao"] + "x"}):
        with pytest.raises(ErroLimiteCatalogo):
            cli.enviar(k.envelope("produto", [a, b, excessivo], None), "b")
    produto.clear()
    with pytest.raises(ErroLimiteCatalogo):
        cli.enviar(k.envelope("produto", [a, b], None), "c")
    assert [metodo for metodo, _ in chamadas] == ["GET", "POST", "GET", "GET", "GET"]


@pytest.mark.parametrize("retomada", [False, True])
def test_capacidade_desconhecida_preserva_pendente_e_bloqueia_dependentes(
    servidor_catalogo, tmp_path, retomada, monkeypatch,
):
    from simulador.api import ErroRede, Sincronizador
    from simulador.banco import EnvioLote

    cli, _, chamadas = servidor_catalogo
    avisos = []

    def sem_conexao(caminho):
        raise ErroRede("indisponível")

    monkeypatch.setattr(cli, "_consultar_publico", sem_conexao)
    with Banco(tmp_path / "pendente.db") as banco:
        banco.gravar("produto", dict(external_id="P", sku="P", nome="A", unidade="UN", aplicacao="a" * 2001))
        if retomada:
            reg, erros = k.para_registro("produto", banco.obter("produto", "P"))
            assert not erros
            envio = EnvioLote("mesma-chave", "hash", k.envelope("produto", [reg], None))
            assert banco.preparar_envio(cli.destino, "produto", envio, None)
        resultado = Sincronizador(banco, cli, aviso=avisos.append).rodada(["produto", "preco", "estoque"])
        assert resultado["parados"] == ["estoque", "preco", "produto"]
        assert "perda de dados" in avisos[0] and "ficticia" not in avisos[0]
        assert not any(metodo != "GET" for metodo, _ in chamadas)
        pendente = banco.ler_envio(cli.destino, "produto")
        if retomada:
            assert pendente == envio
        else:
            assert pendente.corpo["registros"][0]["aplicacao"] == "a" * 2001
            assert pendente.chave and not pendente.recusado
        assert banco.pendentes("produto", None, destino=cli.destino) == 1


def test_queda_durante_o_envio_revalida_erp_antes_de_repetir(servidor_catalogo, monkeypatch):
    import urllib.request

    from simulador.api import ErroLimiteCatalogo

    cli, produto, chamadas = servidor_catalogo
    produto["x-macuxi-limites-catalogo"] = {"aplicacao": 20_000, "referencias": 32}
    original = urllib.request.urlopen

    def perder_resposta(req, **kwargs):
        resposta = original(req, **kwargs)
        if req.method == "POST":
            produto.clear()
            raise TimeoutError()
        return resposta

    monkeypatch.setattr(urllib.request, "urlopen", perder_resposta)
    monkeypatch.setattr("simulador.api.time.sleep", lambda _: None)
    with pytest.raises(ErroLimiteCatalogo):
        cli.criar_unitario("produto", {"aplicacao": "x" * 2_001})
    assert [metodo for metodo, _ in chamadas] == ["GET", "POST", "GET"]


def test_consulta_em_paralelo_preserva_lote_ja_aceito(servidor_catalogo, monkeypatch, tmp_path):
    from simulador.api import ErroRede, Sincronizador

    cli, _, _ = servidor_catalogo
    caminho = tmp_path / "duas-janelas.db"
    with Banco(caminho) as banco, Banco(caminho) as outro:
        banco.gravar("produto", dict(external_id="P", sku="P", nome="A", unidade="UN", aplicacao="a" * 2001))

        def confirmar_no_outro_antes_da_falha(_):
            envio = outro.ler_envio(cli.destino, "produto")
            outro.confirmar_envio(cli.destino, "produto", envio.chave, "L-1")
            raise ErroRede("indisponível")

        monkeypatch.setattr(cli, "_consultar_publico", confirmar_no_outro_antes_da_falha)
        assert Sincronizador(banco, cli).rodada(["produto"])["parados"] == ["produto"]
        pendente = banco.ler_envio(cli.destino, "produto")
        assert pendente.lote_id == "L-1" and pendente.corpo is not None


def test_resposta_publica_interrompida_para_envio_sem_revelar_corpo(servidor_catalogo, monkeypatch):
    import http.client
    import urllib.request

    from simulador.api import ErroLimiteCatalogo

    cli, _, _ = servidor_catalogo

    def interromper(req, **kwargs):
        assert req.method == "GET"
        raise http.client.IncompleteRead(b"resposta-parcial", 7)

    monkeypatch.setattr(urllib.request, "urlopen", interromper)
    with pytest.raises(ErroLimiteCatalogo) as erro:
        cli.upsert_unitario("produto", "P", {"aplicacao": "t" * 2_001})
    assert "resposta-parcial" not in str(erro.value)
