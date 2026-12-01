"""Botão "Atualizar banco de dados": conversão, pseudonimização, só o que mudou e falha sem internet.

Tudo aqui é sintético (nenhum trecho das bases reais): os "dados pessoais" são sentinelas inventadas que não podem chegar ao banco.
"""
import gzip
import io
import sqlite3
import urllib.error

import pytest

from simulador import atualizar as a
from simulador import contrato as k
from simulador.banco import Banco

openpyxl = pytest.importorskip("openpyxl")

# Sentinelas: se qualquer uma aparecer no banco, a pseudonimização falhou.
SEGREDOS = ["NOME SECRETO SINTETICO", "FANTASIA SECRETA", "11222333000181", "52998224725", "123456789IE", "92999990000",
            "segredo@exemplo.invalid", "RUA DO SEGREDO", "BAIRRO SECRETO", "ENTREGA SECRETA", "VENDEDOR SECRETO", "69057123"]


def _xlsx(linhas):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PRODUTOS"
    ws.append(["CODIGO_BAP", "DESCRICAO", "STATUS_CADASTRO", "CATEGORIA", "SISTEMA", "FAMILIA", "LINHA", "APLICACAO",
               "REFERENCIAS_CRUZADAS", "OFERECA_JUNTO", "PRECO_VENDA", "ESTOQUE"])
    for ln in linhas:
        ws.append(ln)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _gz(linhas):
    return gzip.compress(("\n".join(";".join(ln) for ln in linhas) + "\n").encode("utf-8-sig"))


CLI_COLS = ["Limite", "A1_FILIAL", "A1_COD", "A1_LOJA", "A1_NOME", "A1_PESSOA", "A1_END", "A1_NREDUZ", "A1_BAIRRO", "A1_EST", "A1_CEP",
            "A1_MUN", "A1_ENDENT", "A1_TEL", "A1_CGC", "A1_INSCR", "A1_VEND", "A1_COND", "A1_LC", "A1_TABELA", "A1_EMAIL", "A1_MSBLQL", "STATUS"]


def _cliente(cod, loja="01", pessoa="J", uf="AM", vend="000015", cond="016", tab="AM1", lc="5000", entrega="", status="ATIVO", bloq="2"):
    v = {"Limite": lc, "A1_FILIAL": "0101", "A1_COD": cod, "A1_LOJA": loja, "A1_NOME": "NOME SECRETO SINTETICO", "A1_PESSOA": pessoa,
         "A1_END": "RUA DO SEGREDO 42", "A1_NREDUZ": "FANTASIA SECRETA", "A1_BAIRRO": "BAIRRO SECRETO", "A1_EST": uf, "A1_CEP": "69057123",
         "A1_MUN": "CIDADE TESTE", "A1_ENDENT": entrega, "A1_TEL": "92999990000", "A1_CGC": "11222333000181" if pessoa == "J" else "52998224725",
         "A1_INSCR": "123456789IE", "A1_VEND": vend, "A1_COND": cond, "A1_LC": lc, "A1_TABELA": tab, "A1_EMAIL": "segredo@exemplo.invalid",
         "A1_MSBLQL": bloq, "STATUS": status}
    return [v[c] for c in CLI_COLS]


def fontes(**troca):
    """As cinco fontes sintéticas, no formato das reais (linha de tipos, cabeçalho repetido, linhas de lixo)."""
    f = {
        "catalogo": _xlsx([
            ["TST0001", "PASTILHA TESTE", "ATIVO", "FREIOS", "FREIO", "PASTILHA", "LINHA A", "CARRO TESTE", "REFERENCIAS CRUZADAS - MARCAX: 123", "TST0002", 99999, 999],
            ["TST0002", "DISCO TESTE", "ATIVO", "FREIOS", "FREIO", "DISCO", "", "", "", "", 88888, 888],
            ["TST0003", "BATERIA TESTE", "INATIVO", "BATERIAS", "", "", "", "", "", "", 1, 1],
        ]),
        "clientes": _gz([CLI_COLS, ["s"] * len(CLI_COLS),
                         _cliente("004512", entrega="ENTREGA SECRETA 1"),
                         _cliente("004512", loja="02", tab="PA1", uf="PA"),
                         _cliente("000777", loja="1", pessoa="F", vend="000000", cond="Z30", tab="", uf="AM", lc="0"),
                         _cliente("000888", status="INATIVO", bloq="1", cond="XYZ")]),
        "precos": _gz([["DA1_FILIAL", "DA1_FILIAL", "DA1_CODTAB", "DA1_CODPRO", "B1_DESC", "DA1_PRCVEN"], ["s", "s", "s", "s", "s", "f"],
                       ["40101002", "0101002", "AM1", "TST0001", "PASTILHA", "28.99"],
                       ["40101002", "0101002", "AM1", "TST0002", "DISCO", "150.5"],
                       ["40101005", "0101005", "PA1", "TST0001", "PASTILHA", "30"],
                       ["40101005", "0101005", "PA1", "FORA9999", "SEM CATALOGO", "10"]]),
        "estoque": _gz([["B2_FILIAL", "ID_PRODUTO", "CONCAT", "B2_FILIAL_ORIGINAL", "B2_LOCAL", "B2_COD", "B1_DESC", "B2_QATU", "B2_RESERVA"],
                        ["s"] * 9,
                        ["40101002", "X", "0101002TST0001", "0101002", "01", "TST0001", "PASTILHA", "12", "0"],
                        ["40101005", "X", "0101005TST0002", "0101005", "01", "TST0002", "DISCO", "3", "0"],
                        ["4", "~i:0", "", "", "", "", "", "", ""], [""] * 9]),
        "pedidos": _gz([["D2FILIAL", "D2_FILIAL", "D2_CLIENTE", "C5_VEND1", "C5_VEND2", "C5_CONDPAG", "RAZÃO_SOCIAL"], ["s"] * 7,
                        ["40101002", "0101002", "004512", "000015", "", "016", "VENDEDOR SECRETO"],
                        ["40101005", "0101005", "004512", "000034", "000016", "023", "VENDEDOR SECRETO"],
                        ["40101005", "0101005", "004512", "000034", "", "", "VENDEDOR SECRETO"]]),
    }
    f.update(troca)
    return f


def baixador_de(conteudos):
    por_url = {a.URL_RAW.format(repo=r, caminho=c): conteudos[n] for n, (r, c) in a.FONTES.items() if n in conteudos}

    def baixar(url):
        if url not in por_url:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        return por_url[url]
    return baixar


def _por_id(linhas):
    return {ln["external_id"]: ln for ln in linhas}


# ------------------------------------------------------------------------------------------------------------ conversão
def test_converte_as_fontes_para_os_cadastros_do_contrato():
    conv = a.converter(fontes())
    L = conv.linhas
    assert [f["external_id"] for f in L["filial"]] == ["THA-FIL-0101002", "THA-FIL-0101005"]
    assert _por_id(L["produto"])["THA-PRO-TST0003"]["ativo"] == "0"
    assert {n["nivel"] for n in L["catalogo_no"]} >= {"1", "2", "3"}
    # preço e estoque vêm da BAP Central, nunca das colunas da base do catálogo
    precos = _por_id(L["preco"])
    assert precos["THA-PRE-AM1-TST0001"]["preco_cents"] == "2899"
    assert precos["THA-PRE-AM1-TST0002"]["preco_cents"] == "15050"
    assert precos["THA-PRE-PA1-TST0001"]["filial_external_id"] == "THA-FIL-0101005"
    assert "THA-PRE-PA1-FORA9999" not in precos and conv.descartadas["preco"] == 1  # produto fora do catálogo
    assert not any(p["preco_cents"] in ("9999900", "8888800") for p in L["preco"])
    est = _por_id(L["estoque"])
    assert set(est) == {"THA-EST-0101002-01-TST0001", "THA-EST-0101005-01-TST0002"}
    assert est["THA-EST-0101002-01-TST0001"]["saldo"] == "12"
    assert est["THA-EST-0101002-01-TST0001"]["deposito_external_id"] == "THA-DEP-0101002-01"
    # vendedores dos pedidos e da carteira, com a filial onde mais venderam
    vend = _por_id(L["vendedor"])
    assert set(vend) == {"THA-VEN-000015", "THA-VEN-000016", "THA-VEN-000034"}
    assert vend["THA-VEN-000034"]["filial_external_id"] == "THA-FIL-0101005"
    assert vend["THA-VEN-000015"]["nome"] == "Vendedor 000015"
    # condições usadas: as da tabela da autopeças e ZNN como boleto; a sem cadastro fica de fora com aviso
    przs = _por_id(L["prazo_pagamento"])
    assert set(przs) == {"THA-PRZ-016", "THA-PRZ-023", "THA-PRZ-Z30"}
    assert przs["THA-PRZ-Z30"]["parcelas_dias"] == "30" and przs["THA-PRZ-Z30"]["forma_external_id"] == "THA-FOR-BOLETO"
    assert any("condição" in av for av in conv.avisos)
    # clientes: filial pela tabela (sem tabela, pela UF), vínculo com o vendedor, limite em centavos, situação
    cli = _por_id(L["cliente"])
    assert set(cli) == {"THA-CLI-004512-01", "THA-CLI-004512-02", "THA-CLI-000777-1", "THA-CLI-000888-01"}
    assert cli["THA-CLI-004512-01"]["filial_external_id"] == "THA-FIL-0101002"
    assert cli["THA-CLI-004512-02"]["filial_external_id"] == "THA-FIL-0101005"
    assert cli["THA-CLI-000777-1"]["filial_external_id"] == "THA-FIL-0101002"
    assert cli["THA-CLI-004512-01"]["vendedor_external_id"] == "THA-VEN-000015"
    assert cli["THA-CLI-000777-1"]["vendedor_external_id"] == ""
    assert cli["THA-CLI-004512-01"]["limite_credito_cents"] == "500000"
    assert cli["THA-CLI-004512-01"]["formas_pagamento"] == "BOLETO" and cli["THA-CLI-004512-01"]["prazo_medio_max_dias"] == "30"
    assert cli["THA-CLI-000888-01"]["ativo"] == "0"
    end = _por_id(L["cliente_endereco"])
    assert set(end) == {"THA-END-004512-01-E"} and end["THA-END-004512-01-E"]["cliente_external_id"] == "THA-CLI-004512-01"
    # tudo passa no contrato
    for cad, linhas in L.items():
        for ln in linhas:
            assert k.para_registro(cad, ln)[1] == [], (cad, ln["external_id"])


def test_le_csv_com_cabecalho_repetido_linha_de_tipos_e_lixo():
    linhas = a.ler_csv(_gz([["A", "A", "B"], ["s", "s", "f"], ["1", "2", "x"], ["", "", ""], ["-", "", "i"]]))
    assert linhas == [{"A": "1", "A_2": "2", "B": "x"}]


# ------------------------------------------------------------------------------------------------------- pseudonimização
def test_pseudonimiza_cliente_e_vendedor_de_forma_estavel_e_sem_dado_real(tmp_path):
    c1 = a.converter(fontes())
    c2 = a.converter(fontes())
    assert c1.linhas == c2.linhas  # estável: o mesmo cliente recebe sempre o mesmo nome falso
    cli = _por_id(c1.linhas["cliente"])
    pj = cli["THA-CLI-004512-01"]
    assert pj["razao_social"] == "Cliente 004512 Ltda" and pj["nome_fantasia"] == "Autopecas 004512"
    assert k.cnpj_valido(pj["documento"]) and pj["documento"] == a.cnpj_ficticio("004512", "01")
    assert cli["THA-CLI-004512-02"]["razao_social"] == "Cliente 004512-02 Ltda"
    assert cli["THA-CLI-004512-02"]["documento"] != pj["documento"]
    pf = cli["THA-CLI-000777-1"]
    assert pf["razao_social"] == "Cliente 000777-1" and pf["nome_fantasia"] == "" and k.cpf_valido(pf["documento"])
    assert pj.get("inscricao_estadual", "") == ""  # a inscrição real não vai
    # cidade, UF e o CEP geral ficam; logradouro, número e bairro são fictícios
    assert pj["endereco_cidade"] == "CIDADE TESTE" and pj["endereco_uf"] == "AM" and pj["endereco_cep"] == "69057000"
    assert pj["endereco_logradouro"].startswith("Rua Ficticia ") and pj["endereco_bairro"].startswith("Bairro Ficticio ")
    # nenhuma sentinela chega ao banco
    b = Banco(tmp_path / "b.sqlite3")
    a.aplicar(b, a.planejar(b, c1))
    despejo = "\n".join(b.con.iterdump())
    for s in SEGREDOS:
        assert s not in despejo, s


def test_cnpj_e_cpf_ficticios_tem_digito_valido_e_nao_colidem():
    docs = {a.cnpj_ficticio(f"{i:06d}", loja) for i in range(0, 3000, 7) for loja in ("01", "1", "02")}
    assert len(docs) == len(range(0, 3000, 7)) * 3 and all(k.cnpj_valido(d) for d in docs)
    cpfs = {a.cpf_ficticio(f"{i:06d}", loja) for i in range(0, 3000, 7) for loja in ("01", "1")}
    assert len(cpfs) == len(range(0, 3000, 7)) * 2 and all(k.cpf_valido(d) for d in cpfs)
    assert a.cnpj_ficticio("ABC12") == a.cnpj_ficticio("ABC12")
    # código curto e loja curta são outros clientes na fonte: o documento não pode repetir
    assert len({a.cnpj_ficticio(c, l) for c in ("123", "000123") for l in ("1", "01")}) == 4
    assert len({a.cpf_ficticio(c, l) for c in ("123", "000123") for l in ("1", "01")}) == 4


# ------------------------------------------------------------------------------------------------------------ só o que mudou
def test_grava_so_o_que_mudou_e_o_delta_leva_so_a_diferenca(tmp_path):
    b = Banco(tmp_path / "b.sqlite3")
    planos, _ = a.preparar(b, baixador_de(fontes()))
    assert all(not p.alterados and not p.inativar for p in planos.values())
    assert a.aplicar(b, planos) == sum(len(p.novos) for p in planos.values())
    marca = b.con.execute("SELECT max(alterado_em) FROM preco").fetchone()[0]
    # de novo, sem mudança na fonte: nada a gravar
    planos, _ = a.preparar(b, baixador_de(fontes()))
    assert sum(p.mudancas for p in planos.values()) == 0
    assert "Total a gravar: 0" in a.resumo(planos)
    # muda um preço e some um cliente
    precos = gzip.decompress(fontes()["precos"]).decode("utf-8-sig").replace("28.99", "31.50")
    clientes = gzip.decompress(fontes()["clientes"]).decode("utf-8-sig").split("\n")
    clientes = [ln for ln in clientes if ";000888;" not in ln]
    novas = fontes(precos=gzip.compress(precos.encode()), clientes=gzip.compress("\n".join(clientes).encode()))
    planos, _ = a.preparar(b, baixador_de(novas))
    assert [p["external_id"] for p in planos["preco"].alterados] == ["THA-PRE-AM1-TST0001"]
    assert planos["cliente"].inativar == [] and planos["cliente"].iguais == 3  # o 000888 já estava inativo: não muda
    assert sum(p.mudancas for p in planos.values()) == 1
    a.aplicar(b, planos)
    delta = b.delta("preco", {"alterado_em": marca, "external_id": "￿"})
    assert [(d["external_id"], d["preco_cents"]) for d in delta] == [("THA-PRE-AM1-TST0001", "3150")]


def test_o_que_some_da_fonte_e_inativado_e_unidade_extra_fica(tmp_path):
    b = Banco(tmp_path / "b.sqlite3")
    b.gravar("cliente", {"external_id": "THA-CLI-000001", "ativo": "1", "razao_social": "Ficticio", "filial_external_id": "THA-FIL-0101001",
                         "limite_credito_cents": "0"})
    b.gravar("produto_unidade", {"external_id": "THA-PUN-TST0001-CX", "ativo": "1", "produto_external_id": "THA-PRO-TST0001", "unidade": "CX",
                                 "fator": "10", "padrao": "0"})
    planos, _ = a.preparar(b, baixador_de(fontes()))
    assert planos["cliente"].inativar == ["THA-CLI-000001"]
    assert "produto_unidade" not in planos
    a.aplicar(b, planos)
    assert b.linhas("cliente", "THA-CLI-000001")[0]["ativo"] == "0"
    assert b.linhas("produto_unidade")[0]["ativo"] == "1"


def test_resumo_avisa_acima_de_dez_mil():
    plano = a.Plano("preco", novos=[{}] * 10_001)
    texto = a.resumo({"preco": plano})
    assert "Preços: 10001 novos, 0 alterados, 0 inativados" in texto and "Atenção: passa de 10.000" in texto
    assert "Atenção" not in a.resumo({"preco": a.Plano("preco", novos=[{}] * 10_000)})


# ------------------------------------------------------------------------------------------------------------ falha sem quebrar
def _foto(b):
    return {c: b.contar(c) for c in k.ORDEM}, b.con.execute("SELECT max(alterado_em) FROM preco").fetchone()[0]


@pytest.fixture
def banco_cheio(tmp_path):
    b = Banco(tmp_path / "b.sqlite3")
    a.aplicar(b, a.planejar(b, a.converter(fontes())))
    return b


def test_sem_internet_nao_grava_e_diz_o_que_faltou(banco_cheio):
    antes = _foto(banco_cheio)

    def sem_rede(url):
        raise urllib.error.URLError(OSError("rede indisponível"))
    with pytest.raises(a.FonteIndisponivel) as e:
        a.preparar(banco_cheio, sem_rede)
    msg = str(e.value)
    for (_repo, caminho) in a.FONTES.values():
        assert caminho.rsplit("/", 1)[-1] in msg
    assert "sem conexão" in msg and "ficou como estava" in msg
    assert _foto(banco_cheio) == antes


def test_arquivo_faltando_ou_fora_do_formato_nao_grava(banco_cheio):
    antes = _foto(banco_cheio)
    parcial = fontes()
    del parcial["estoque"]
    with pytest.raises(a.FonteIndisponivel) as e:
        a.preparar(banco_cheio, baixador_de(parcial))
    assert "ftEstoqueBap.csv.gz (o GitHub respondeu 404)" in str(e.value) and "dClientesBap" not in str(e.value)
    with pytest.raises(a.FonteIndisponivel, match="fora do formato"):
        a.preparar(banco_cheio, baixador_de(fontes(precos=_gz([["OUTRA", "COLUNA"], ["1", "2"]]))))
    with pytest.raises(a.FonteIndisponivel, match="fora do formato"):
        a.preparar(banco_cheio, baixador_de(fontes(catalogo=b"isto nao e um xlsx")))
    assert _foto(banco_cheio) == antes


def test_falha_no_meio_da_gravacao_desfaz_tudo(banco_cheio, monkeypatch):
    antes = _foto(banco_cheio)
    precos = gzip.decompress(fontes()["precos"]).decode("utf-8-sig").replace("28.99", "31.50")
    planos, _ = a.preparar(banco_cheio, baixador_de(fontes(precos=gzip.compress(precos.encode()))))
    planos["estoque"].inativar = None  # força erro depois de gravar o preço
    with pytest.raises(TypeError):
        a.aplicar(banco_cheio, planos)
    assert _foto(banco_cheio) == antes
    assert banco_cheio.linhas("preco", "THA-PRE-AM1-TST0001")[0]["preco_cents"] == "2899"
    assert isinstance(banco_cheio.con, sqlite3.Connection)
