import json
import sqlite3
from pathlib import Path

import pytest

from simulador import contrato as k
from simulador.api import ClienteEntrada, ErroRede, Resposta, Sincronizador
from simulador.banco import Banco

RAIZ = Path(__file__).resolve().parent.parent


def test_dv():
    assert k.cnpj_valido("11222333000181")
    assert not k.cnpj_valido("11222333000182")
    assert k.cpf_valido("52998224725")
    assert not k.cpf_valido("52998224724")


def test_para_registro_converte_e_confere():
    reg, erros = k.para_registro("cliente", {
        "external_id": "C1", "ativo": "1", "razao_social": "X", "filial_external_id": "F1",
        "limite_credito_cents": "1500", "formas_pagamento": "BOLETO|PIX",
        "endereco_principal_codigo_uf": "13", "endereco_principal_uf": "AM",
        "endereco_principal_codigo_municipio": "1302603", "endereco_principal_municipio": "Manaus",
        "documento": "529.982.247-25",
    })
    assert erros == []
    assert reg["formas_pagamento"] == ["BOLETO", "PIX"]
    assert reg["endereco_principal"] == {"codigo_uf": "13", "uf": "AM", "codigo_municipio": "1302603", "municipio": "Manaus"}
    assert reg["endereco"]["cidade"] == "Manaus"
    assert reg["documento"] == "52998224725"
    _, erros = k.para_registro("produto", {"external_id": "P1", "sku": "S", "nome": "N", "unidade": "un", "ncm": "123"})
    assert any(e.startswith("unidade") for e in erros) and any(e.startswith("ncm") for e in erros)
    # o erro nunca ecoa o valor
    _, erros = k.para_registro("cliente", {"external_id": "C2", "razao_social": "Fulano Secreto", "filial_external_id": "F", "limite_credito_cents": "0", "documento": "12345678900"})
    assert erros and not any("12345678900" in e or "Fulano" in e for e in erros)


def test_mockup_data_passa_no_contrato():
    pasta = RAIZ / "mockup-data"
    for cad in k.ORDEM:
        arq = pasta / f"{cad}.csv"
        assert arq.exists(), cad
    b = Banco(":memory:")
    b.importar_pasta(pasta)
    for cad in k.ORDEM:
        assert b.contar(cad) > 0, cad
        for ln in b.linhas(cad, "", 10**9):
            _, erros = k.para_registro(cad, ln)
            assert not erros, (cad, ln["external_id"], erros)


def test_importar_de_novo_so_marca_o_que_mudou(tmp_path):
    arq = tmp_path / "vendedor.csv"
    arq.write_text("external_id;ativo;alterado_em;nome;filial_external_id\nV1;1;;Ana;F1\nV2;1;;Bia;F1\n", encoding="utf-8")
    b = Banco(":memory:")
    assert b.importar_csv("vendedor", arq) == {"novas": 2, "alteradas": 0, "iguais": 0, "ignoradas": 0}
    arq.write_text("external_id;ativo;alterado_em;nome;filial_external_id\nV1;1;;Ana;F1\nV2;1;;Bia Souza;F1\n", encoding="utf-8")
    assert b.importar_csv("vendedor", arq) == {"novas": 0, "alteradas": 1, "iguais": 1, "ignoradas": 0}


class ErpFalso:
    """Dublê de ERP vazio que guarda o cursor por cadastro e conclui todo lote."""
    destino = "erp-falso"

    def listar_delta(self, recurso, **kwargs):
        assert recurso in ("filiais", "formas-pagamento", "produtos", "estoque")
        return Resposta(200, {"itens": [], "tem_mais": False})

    def __init__(self):
        self.cursores = {}
        self.lotes = {}
        self.enviados = []

    def cursor(self, cad):
        return Resposta(200, {"entidade": cad, "cursor": self.cursores.get(cad)})

    def enviar(self, corpo, idem):
        regs = corpo["registros"]
        lid = f"lote-{len(self.lotes)}"
        ult = regs[-1]
        self.cursores[corpo["entidade"]] = {"alterado_em": ult["alterado_em"], "external_id": ult["external_id"]}
        self.lotes[lid] = {"lote_id": lid, "status": "concluido", "contagens": {"recebidas": len(regs), "novas": len(regs), "com_erro": 0},
                           "cursor": self.cursores[corpo["entidade"]], "erros": []}
        self.enviados.append((corpo["entidade"], len(regs), idem))
        json.dumps(corpo)  # o corpo é serializável
        return Resposta(202, {"lote_id": lid, "status": "recebido"})

    def lote(self, lid, limite_erros=100):
        return Resposta(200, self.lotes[lid])


def test_delta_estoque_envia_o_saldo_de_todos_os_depositos_do_par(monkeypatch):
    class ErpComSaldo(ErpFalso):
        saldos = {}

        def enviar(self, corpo, idem):
            for reg in corpo["registros"]:
                self.saldos[reg["filial_external_id"], reg["produto_external_id"]] = reg["saldo"]
            return super().enviar(corpo, idem)

    monkeypatch.setattr(k, "LIMITE_REGISTROS_LOTE", 1)
    with Banco(":memory:") as banco:
        def gravar(ext, filial, produto, deposito, saldo, minuto):
            banco.gravar("estoque", {
                "external_id": ext, "filial_external_id": filial, "produto_external_id": produto,
                "deposito_external_id": deposito, "saldo": saldo, "alterado_em": f"2026-12-11T12:{minuto}:00.000Z",
            }, tocar=False)

        gravar("F1-D1-P1", "F1", "P1", "D1", "7", "00")
        gravar("F2-D1-P1", "F2", "P1", "D1", "5", "01")
        gravar("F1-D1-P2", "F1", "P2", "D1", "2", "02")
        gravar("F1-D2-P1", "F1", "P1", "D2", "4", "03")
        erp = ErpComSaldo()
        sinc = Sincronizador(banco, erp, espera_lote_s=0)
        assert sinc.rodada(["estoque"])["parados"] == []
        assert erp.saldos == {("F1", "P1"): 11, ("F2", "P1"): 5, ("F1", "P2"): 2}
        gravar("F1-D1-P1", "F1", "P1", "D1", "9", "04")
        assert sinc.rodada(["estoque"])["resumo"]["estoque"]["enviados"] == 1
        assert erp.saldos == {("F1", "P1"): 13, ("F2", "P1"): 5, ("F1", "P2"): 2}
        assert sinc.rodada(["estoque"])["resumo"]["estoque"]["enviados"] == 0
        gravar("F1-D1-P1", "F1", "P1", "D1", "0", "05")
        gravar("F1-D2-P1", "F1", "P1", "D2", "0", "06")
        assert sinc.rodada(["estoque"])["parados"] == []
        assert erp.saldos["F1", "P1"] == 0


def test_banco_legado_so_e_copiado_quando_o_destino_e_atribuivel(tmp_path):
    caminho = tmp_path / "banco_cliente.sqlite3"
    with Banco(caminho) as legado:
        legado.gravar_recebidos("pedidos_erp", [{"id": "pedido-legado"}])
        legado.salvar_cursor_recebimento("origem-a", "pedidos", "2026-12-11T12:00:00Z", None, 1)
    with Banco.abrir_perfil(tmp_path, "perfil-a", "origem-a") as atual:
        assert atual.contar_recebidos("pedidos_erp") == 1
        assert atual.ler_cursor_recebimento("origem-a", "pedidos")
    with Banco.abrir_perfil(tmp_path, "perfil-b", "origem-b") as outro:
        assert outro.contar_recebidos("pedidos_erp") == 0
    with Banco(caminho) as legado:
        legado.salvar_cursor_recebimento("origem-b", "pedidos", "2026-12-11T12:00:00Z", None, 1)
    with Banco.abrir_perfil(tmp_path, "perfil-ambiguo", "origem-a") as ambiguo:
        assert ambiguo.contar_recebidos("pedidos_erp") == 0
    with Banco(caminho) as legado:
        assert legado.contar_recebidos("pedidos_erp") == 1


def test_banco_do_rascunho_e_adotado_por_um_unico_perfil(tmp_path):
    with Banco.abrir_perfil(tmp_path, "rascunho") as base:
        base.gravar("filial", {"external_id": "filial-a"})
        rascunho = Path(base.caminho)
    with Banco.abrir_perfil(tmp_path, "perfil-a", rascunho=rascunho) as primeiro:
        assert primeiro.contar("filial") == 1
    with Banco.abrir_perfil(tmp_path, "perfil-b", rascunho=rascunho) as segundo:
        assert segundo.contar("filial") == 0
    with Banco(rascunho) as base:
        assert base.contar("filial") == 1


def test_sincronizador_envia_delta_em_ordem_e_depois_nada():
    b = Banco(":memory:")
    b.importar_pasta(RAIZ / "mockup-data")
    erp = ErpFalso()
    s = Sincronizador(b, erp, aviso=lambda _m: None, espera_lote_s=0)
    res = s.rodada()
    assert res["parados"] == []
    ordem = [e for e, _, _ in erp.enviados]
    assert ordem == sorted(ordem, key=k.ORDEM.index)
    total = sum(n for _, n, _ in erp.enviados)
    assert total == sum(b.contar(c) for c in k.ORDEM)
    assert all(n <= k.LIMITE_REGISTROS_LOTE for _, n, _ in erp.enviados)
    antes = len(erp.enviados)
    s.rodada()
    assert len(erp.enviados) == antes  # nada mudou, nada enviado
    lin = b.linhas("vendedor", "", 1)[0]
    lin["nome"] = "Outro nome"
    b.gravar("vendedor", lin)
    s.rodada()
    assert erp.enviados[-1][:2] == ("vendedor", 1)


class ErpIdempotente(ClienteEntrada):
    """Dublê da entrada que associa a chave a todo o envelope e só avança o cursor ao concluir."""

    def __init__(self, url="https://erp.exemplo.invalid", conector="ficticio", chave="credencial-ficticia"):
        super().__init__(url, conector, chave)
        self.pedidos = {}
        self.chamadas = []
        self.ultimo_cursor = None
        self.perder_resposta = False
        self.recusa = None
        self.falhar_lote = False

    def cursor(self, cadastro):
        self.chamadas.append(("cursor", cadastro))
        return Resposta(200, {"cursor": self.ultimo_cursor})

    def enviar(self, corpo, idem):
        envelope = json.dumps(corpo, ensure_ascii=False)
        self.chamadas.append(("post", idem, envelope))
        if self.recusa is not None:
            return Resposta(self.recusa, {})
        lote_id, original = self.pedidos.setdefault(idem, (f"lote-{len(self.pedidos)}", envelope))
        if envelope != original:
            return Resposta(409, {})
        if self.perder_resposta:
            self.perder_resposta = False
            raise ErroRede("resposta perdida após aceite")
        return Resposta(202, {"lote_id": lote_id})

    def lote(self, lote_id, limite_erros=100):
        self.chamadas.append(("lote", lote_id))
        if self.falhar_lote:
            return Resposta(200, {"lote_id": lote_id, "status": "falhou", "cursor": None})
        envelope = next(envelope for lid, envelope in self.pedidos.values() if lid == lote_id)
        registros = json.loads(envelope)["registros"]
        ultimo = registros[-1]
        self.ultimo_cursor = {campo: ultimo[campo] for campo in ("alterado_em", "external_id")}
        return Resposta(200, {"lote_id": lote_id, "status": "concluido", "cursor": self.ultimo_cursor,
                              "contagens": {"recebidas": len(registros)}})


def _salvar_vendedor(banco, nome, instante="2026-11-28T15:00:00.000Z"):
    banco.gravar("vendedor", {"external_id": "VEN-FICTICIO", "nome": nome, "alterado_em": instante}, tocar=False)


def test_reabre_banco_e_repete_exatamente_o_lote_com_resposta_perdida(tmp_path):
    caminho = tmp_path / "cliente-ficticio.sqlite3"
    banco = Banco(caminho)
    _salvar_vendedor(banco, "Vendedora fictícia")
    erp = ErpIdempotente()
    erp.perder_resposta = True
    with pytest.raises(ErroRede, match="resposta perdida"):
        Sincronizador(banco, erp).rodada(["vendedor"])
    primeiro_post = erp.chamadas[-1]
    banco.con.close()

    banco = Banco(caminho)
    _salvar_vendedor(banco, "Vendedora fictícia editada", "2026-11-28T15:01:00.000Z")
    erp.chamadas.clear()
    resultado = Sincronizador(banco, erp).rodada(["vendedor"])
    assert resultado == {"resumo": {"vendedor": {"enviados": 2}}, "parados": []}
    assert erp.chamadas[0] == primeiro_post  # Sem consulta ao cursor antes da retomada.
    assert erp.chamadas[1] == ("lote", "lote-0")
    posts = [chamada for chamada in erp.chamadas if chamada[0] == "post"]
    assert len(posts) == len(erp.pedidos) == 2  # Lote recuperado e delta da edição.
    assert posts[0][1] != posts[1][1]
    assert json.loads(posts[1][2])["registros"][0]["nome"] == "Vendedora fictícia editada"
    assert {linha["lote_id"] for linha in banco.historico()} == {"lote-0", "lote-1"}
    assert b"credencial-ficticia" not in caminho.read_bytes()


@pytest.mark.parametrize("motivo", ["tempo_esgotado", "cancelado_no_simulador"])
def test_reabre_banco_e_consulta_id_do_lote_ja_aceito(tmp_path, monkeypatch, motivo):
    caminho = tmp_path / "cliente-ficticio.sqlite3"
    banco = Banco(caminho)
    _salvar_vendedor(banco, "Vendedor fictício")
    erp = ErpIdempotente()
    sincronizador = Sincronizador(banco, erp, espera_lote_s=0)
    with monkeypatch.context() as ajuste:
        if motivo == "tempo_esgotado":
            sincronizador.tempo_max_lote_s = 0
        else:
            def cancelar_durante_a_consulta(lote_id):
                sincronizador.cancelado = True
                return Resposta(200, {"lote_id": lote_id, "status": "processando"})

            ajuste.setattr(erp, "lote", cancelar_durante_a_consulta)
        assert sincronizador.rodada(["vendedor"])["parados"] == ["vendedor"]
    assert banco.historico()[0]["status"] == motivo
    banco.con.close()

    banco = Banco(caminho)
    erp.chamadas.clear()
    assert Sincronizador(banco, erp).rodada(["vendedor"])["parados"] == []
    assert erp.chamadas == [("lote", "lote-0"), ("cursor", "vendedor")]
    assert {linha["status"] for linha in banco.historico()} == {motivo, "concluido"}


def test_conflito_definitivo_aguarda_mudanca_no_delta():
    banco = Banco(":memory:")
    _salvar_vendedor(banco, "Vendedor fictício")
    erp = ErpIdempotente()
    erp.recusa = 409
    avisos = []
    sincronizador = Sincronizador(banco, erp, aviso=avisos.append)
    assert sincronizador.rodada(["vendedor"])["parados"] == ["vendedor"]
    assert any("HTTP 409" in aviso for aviso in avisos)
    primeiro_post = erp.chamadas[-1]
    assert primeiro_post[0] == "post"

    erp.recusa = None
    erp.chamadas.clear()
    assert sincronizador.rodada(["vendedor"])["parados"] == ["vendedor"]
    assert erp.chamadas == [("cursor", "vendedor")]

    _salvar_vendedor(banco, "Vendedor fictício corrigido", "2026-11-28T15:01:00.000Z")
    assert sincronizador.rodada(["vendedor"])["parados"] == []
    novo_post = next(chamada for chamada in erp.chamadas if chamada[0] == "post")
    assert novo_post[1] != primeiro_post[1]
    assert len(erp.pedidos) == 1


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_resposta_http_sem_aceite_preserva_o_pedido(status):
    banco = Banco(":memory:")
    _salvar_vendedor(banco, "Vendedora fictícia")
    erp = ErpIdempotente()
    erp.recusa = status
    sincronizador = Sincronizador(banco, erp)
    assert sincronizador.rodada(["vendedor"])["parados"] == ["vendedor"]
    primeiro_post = erp.chamadas[-1]

    erp.recusa = None
    erp.chamadas.clear()
    assert sincronizador.rodada(["vendedor"])["parados"] == []
    assert erp.chamadas[0] == primeiro_post


@pytest.mark.parametrize("status", [400, 422])
def test_recusa_do_formato_permite_novo_envio_em_outra_rodada(status):
    banco = Banco(":memory:")
    _salvar_vendedor(banco, "Vendedora fictícia")
    erp = ErpIdempotente()
    erp.recusa = status
    sincronizador = Sincronizador(banco, erp)
    assert sincronizador.rodada(["vendedor"])["parados"] == ["vendedor"]
    primeiro_post = erp.chamadas[-1]

    erp.recusa = None
    erp.chamadas.clear()
    assert sincronizador.rodada(["vendedor"])["parados"] == []
    novo_post = next(chamada for chamada in erp.chamadas if chamada[0] == "post")
    assert novo_post[1] != primeiro_post[1]
    assert len(erp.pedidos) == 1


@pytest.mark.parametrize("reprocessavel", [False, True])
def test_resultado_com_erros_usa_a_indicacao_de_reprocessamento(monkeypatch, reprocessavel):
    banco = Banco(":memory:")
    _salvar_vendedor(banco, "Vendedora fictícia")
    erp = ErpIdempotente()
    sincronizador = Sincronizador(banco, erp)

    def concluir_com_erro(lote_id):
        return Resposta(200, {"lote_id": lote_id, "status": "concluido_com_erros", "cursor": None,
                              "contagens": {"recebidas": 1, "com_erro": 1},
                              "erros": [{"external_id": "VEN-FICTICIO", "reprocessavel": reprocessavel}]})

    with monkeypatch.context() as ajuste:
        ajuste.setattr(erp, "lote", concluir_com_erro)
        assert sincronizador.rodada(["vendedor"])["parados"] == ["vendedor"]
    assert banco.historico()[0]["status"] == "concluido_com_erros"
    if not reprocessavel:
        assert sincronizador.rodada(["vendedor"])["parados"] == ["vendedor"]
        assert len(erp.pedidos) == 1
        _salvar_vendedor(banco, "Vendedora fictícia corrigida", "2026-11-28T15:01:00.000Z")
    assert sincronizador.rodada(["vendedor"])["parados"] == []
    assert len(erp.pedidos) == 2


def test_lote_que_falhou_definitivamente_pode_ser_enviado_em_outra_rodada():
    banco = Banco(":memory:")
    _salvar_vendedor(banco, "Vendedora fictícia")
    erp = ErpIdempotente()
    erp.falhar_lote = True
    sincronizador = Sincronizador(banco, erp)
    assert sincronizador.rodada(["vendedor"])["parados"] == ["vendedor"]
    assert len(erp.pedidos) == 1
    primeiro_post = next(chamada for chamada in erp.chamadas if chamada[0] == "post")

    erp.falhar_lote = False
    erp.chamadas.clear()
    assert sincronizador.rodada(["vendedor"])["parados"] == []
    novo_post = next(chamada for chamada in erp.chamadas if chamada[0] == "post")
    assert novo_post[1] != primeiro_post[1]
    assert len(erp.pedidos) == 2
    assert {linha["status"] for linha in banco.historico()} == {"falhou", "concluido"}


@pytest.mark.parametrize("status", [401, 403, 404])
def test_consulta_recusada_preserva_id_para_rodada_seguinte(monkeypatch, status):
    banco = Banco(":memory:")
    _salvar_vendedor(banco, "Vendedora fictícia")
    erp = ErpIdempotente()
    avisos = []
    sincronizador = Sincronizador(banco, erp, aviso=avisos.append)
    consultas = []

    def recusar_consulta(lote_id):
        consultas.append(lote_id)
        return Resposta(status, {})

    with monkeypatch.context() as ajuste:
        ajuste.setattr(erp, "lote", recusar_consulta)
        assert sincronizador.rodada(["vendedor"])["parados"] == ["vendedor"]
    assert consultas == ["lote-0"]
    assert any(f"HTTP {status}" in aviso for aviso in avisos)
    assert banco.historico()[0]["status"] == "consulta_recusada"

    erp.chamadas.clear()
    assert sincronizador.rodada(["vendedor"])["parados"] == []
    assert erp.chamadas[0] == ("lote", "lote-0")
    assert all(acao[0] != "post" for acao in erp.chamadas)


def test_retomada_do_mesmo_lote_depois_da_troca_da_credencial():
    banco = Banco(":memory:")
    _salvar_vendedor(banco, "Vendedora fictícia")
    erp = ErpIdempotente()
    erp.perder_resposta = True
    with pytest.raises(ErroRede):
        Sincronizador(banco, erp).rodada(["vendedor"])
    novo_cliente = ErpIdempotente(chave="nova-credencial-ficticia")
    novo_cliente.pedidos = erp.pedidos

    assert Sincronizador(banco, novo_cliente).rodada(["vendedor"])["parados"] == []
    assert novo_cliente.chamadas[0] == erp.chamadas[-1]
    assert len(novo_cliente.pedidos) == 1


def test_pendencia_nao_e_retomada_em_outro_destino():
    banco = Banco(":memory:")
    _salvar_vendedor(banco, "Vendedora fictícia")
    erp = ErpIdempotente()
    erp.perder_resposta = True
    with pytest.raises(ErroRede):
        Sincronizador(banco, erp).rodada(["vendedor"])

    for outro in (ErpIdempotente(url="https://outro.exemplo.invalid"), ErpIdempotente(conector="outro")):
        assert Sincronizador(banco, outro).rodada(["vendedor"])["parados"] == []
        assert outro.chamadas[0] == ("cursor", "vendedor")
        assert next(iter(outro.pedidos)) != next(iter(erp.pedidos))


def test_abre_sqlite_v1_sem_perder_cadastro_ou_historico(tmp_path):
    caminho = tmp_path / "cliente-v1.sqlite3"
    legado = sqlite3.connect(caminho)
    with legado:
        legado.executescript("""
            CREATE TABLE vendedor (external_id TEXT PRIMARY KEY, ativo TEXT, alterado_em TEXT, nome TEXT, filial_external_id TEXT);
            CREATE TABLE historico (em TEXT, cadastro TEXT, lote_id TEXT, status TEXT, recebidas INT, novas INT,
                atualizadas INT, inalteradas INT, obsoletas INT, com_erro INT, detalhe TEXT);
            CREATE TABLE erros_linha (lote_id TEXT, cadastro TEXT, external_id TEXT, campo TEXT, codigo TEXT, mensagem TEXT);
            INSERT INTO vendedor VALUES ('VEN-FICTICIO', '0', '2026-11-28T15:00:00.000Z', 'Edição fictícia', 'FIL-FICTICIA');
            INSERT INTO historico VALUES ('2026-11-28T14:00:00.000Z', 'vendedor', 'lote-antigo', 'concluido_com_erros', 1, 0, 0, 0, 0, 1, '');
            INSERT INTO erros_linha VALUES ('lote-antigo', 'vendedor', 'VEN-FICTICIO', 'filial_external_id', 'referencia_ausente', 'Filial fictícia ausente');
        """)
    legado.close()

    banco = Banco(caminho)
    assert banco.linhas("vendedor") == [{"external_id": "VEN-FICTICIO", "ativo": "0", "alterado_em": "2026-11-28T15:00:00.000Z",
                                         "nome": "Edição fictícia", "filial_external_id": "FIL-FICTICIA"}]
    assert banco.historico()[0]["status"] == "concluido_com_erros"
    assert banco.erros("lote-antigo")[0]["codigo"] == "referencia_ausente"
    assert Sincronizador(banco, ErpIdempotente()).rodada(["vendedor"])["parados"] == []
    assert {linha["lote_id"] for linha in banco.historico()} == {"lote-antigo", "lote-0"}


def _filial_fiscal(**extras):
    return {"external_id": "F-TESTE", "ativo": "1", "alterado_em": "2026-11-28T15:00:00.000Z",
            "codigo": "9101", "nome": "Filial fictícia", "crt": "3", **extras}


def _produto_fiscal(**extras):
    return {"external_id": "P-TESTE", "ativo": "1", "alterado_em": "2026-11-28T15:00:00.000Z",
            "sku": "P1", "nome": "Produto fictício", "unidade": "UN", "ncm": "22021000", **extras}


def _csv_fiscal(path, linha):
    import csv

    with path.open("w", encoding="utf-8-sig", newline="") as arquivo:
        escritor = csv.DictWriter(arquivo, fieldnames=list(linha), delimiter=";")
        escritor.writeheader()
        escritor.writerow(linha)
    return path


def test_migracao_fiscal_preserva_cadastros_historico_e_envio_pendente(tmp_path):
    from simulador.banco import EnvioLote

    caminho = tmp_path / "legado.sqlite3"
    original = Banco(caminho)
    dados = {"filial": _filial_fiscal(), "produto": _produto_fiscal()}
    campos = {"filial": "regime_pis_cofins", "produto": "cest"}
    instante = dados["filial"]["alterado_em"]
    envio = EnvioLote("idem-ficticia", "hash-ficticio", k.envelope(
        "produto", [{"external_id": "P-TESTE", "ativo": True, "alterado_em": instante}], None,
    ))
    for cadastro, linha in dados.items():
        original.gravar(cadastro, linha, tocar=False)
    original.registrar_lote("produto", {"lote_id": "fiscal-antigo", "status": "concluido_com_erros",
        "contagens": {"recebidas": 1, "com_erro": 1}, "erros": [
            {"external_id": "P-TESTE", "campo": "ncm", "codigo": "regra_invalida", "mensagem": "Inválido"},
        ]})
    assert original.preparar_envio("destino-ficticio", "produto", envio, None)
    original.confirmar_envio("destino-ficticio", "produto", envio.chave, "lote-pendente")
    historico = original.historico()
    erros = original.erros("fiscal-antigo")
    pendente = original.ler_envio("destino-ficticio", "produto")
    assert pendente is not None and pendente.lote_id == "lote-pendente"
    with original.con:
        original.con.execute("ALTER TABLE filial DROP COLUMN regime_pis_cofins")
        original.con.execute("ALTER TABLE produto DROP COLUMN cest")
    original.con.close()

    for _ in range(2):
        migrado = Banco(caminho)
        for cadastro, linha in dados.items():
            [atual] = migrado.linhas(cadastro)
            assert atual[campos[cadastro]] in (None, "")
            assert {chave: atual[chave] for chave in linha} == linha
            assert migrado.pendentes(cadastro, {"alterado_em": instante, "external_id": linha["external_id"]}) == 0
        assert migrado.historico() == historico
        assert migrado.erros("fiscal-antigo") == erros
        assert migrado.ler_envio("destino-ficticio", "produto") == pendente
        migrado.con.close()


@pytest.mark.parametrize(("cadastro", "montar", "campo", "valor"), [
    ("filial", _filial_fiscal, "regime_pis_cofins", "nao_cumulativo"),
    ("produto", _produto_fiscal, "cest", "0600700"),
])
def test_csv_fiscal_novo_e_legado_preservam_zeros_e_delta(tmp_path, monkeypatch, cadastro, montar, campo, valor):
    banco = Banco(":memory:")
    arquivo = tmp_path / (cadastro + ".csv")
    linha = montar(**{campo: valor})
    assert banco.importar_csv(cadastro, _csv_fiscal(arquivo, linha))["novas"] == 1
    [gravada] = banco.linhas(cadastro)
    assert gravada[campo] == valor
    assert k.para_registro(cadastro, gravada)[0][campo] == valor
    assert banco.exportar_csv(cadastro, arquivo) == 1
    assert valor in arquivo.read_text(encoding="utf-8-sig")
    assert banco.importar_csv(cadastro, arquivo)["iguais"] == 1

    legado = montar()
    assert campo not in legado
    assert banco.importar_csv(cadastro, _csv_fiscal(arquivo, legado))["iguais"] == 1
    cursor = {chave: gravada[chave] for chave in ("alterado_em", "external_id")}
    assert banco.delta(cadastro, cursor) == []
    legado["nome"] += " atualizado"
    monkeypatch.setattr(k, "agora_utc", lambda: "2026-11-28T15:15:00.000Z")
    assert banco.importar_csv(cadastro, _csv_fiscal(arquivo, legado))["alteradas"] == 1
    [delta] = banco.delta(cadastro, cursor)
    assert delta[campo] == valor and delta["nome"] == legado["nome"]

    assert banco.importar_csv(cadastro, _csv_fiscal(arquivo, {**legado, campo: ""}))["alteradas"] == 1
    [atual] = banco.linhas(cadastro)
    registro, erros = k.para_registro(cadastro, atual)
    assert atual[campo] in (None, "") and campo not in registro and not erros


@pytest.mark.parametrize(("cadastro", "montar", "campo", "valor"), [
    ("filial", _filial_fiscal, "regime_pis_cofins", "cumulativo"),
    ("filial", _filial_fiscal, "regime_pis_cofins", "nao_cumulativo"),
    ("produto", _produto_fiscal, "cest", "0600700"),
])
def test_contrato_fiscal_preserva_opcoes_e_omissao(cadastro, montar, campo, valor):
    registro, erros = k.para_registro(cadastro, montar(**{campo: valor}))
    assert not erros and registro[campo] == valor
    registro_omitido, erros = k.para_registro(cadastro, montar(**{campo: ""}))
    assert not erros and campo not in registro_omitido


@pytest.mark.parametrize(("cadastro", "montar", "campo", "invalido"), [
    ("filial", _filial_fiscal, "regime_pis_cofins", "CUMULATIVO"),
    ("filial", _filial_fiscal, "regime_pis_cofins", "não cumulativo"),
    ("produto", _produto_fiscal, "cest", "0"),
    ("produto", _produto_fiscal, "cest", "06.007.00"),
    ("produto", _produto_fiscal, "cest", "０６００７００"),
])
def test_contrato_fiscal_recusa_formato_sem_ecoar_valor(cadastro, montar, campo, invalido):
    _, erros = k.para_registro(cadastro, montar(**{campo: invalido}))
    assert len(erros) == 1 and erros[0].startswith(campo + ":")
    if len(invalido) > 1:  # O código do campo pode citar a quantidade de caracteres.
        assert invalido not in erros[0]


def test_sincronizador_envia_campos_fiscais_por_delta(tmp_path, monkeypatch):
    class ErpComEnvelope(ErpFalso):
        def __init__(self):
            super().__init__()
            self.envelopes = []

        def enviar(self, corpo, idem):
            self.envelopes.append(corpo)
            return super().enviar(corpo, idem)

    banco = Banco(":memory:")
    filial = _filial_fiscal(regime_pis_cofins="cumulativo")
    produto = _produto_fiscal(cest="0600700")
    pasta = tmp_path
    _csv_fiscal(pasta / "filial.csv", filial)
    _csv_fiscal(pasta / "produto.csv", produto)
    banco.importar_pasta(pasta)
    erp = ErpComEnvelope()
    sinc = Sincronizador(banco, erp, aviso=lambda _m: None, espera_lote_s=0)
    assert sinc.rodada()["parados"] == []
    assert [lote["entidade"] for lote in erp.envelopes] == ["filial", "produto"]
    assert erp.envelopes[0]["registros"][0]["regime_pis_cofins"] == "cumulativo"
    assert erp.envelopes[1]["registros"][0]["cest"] == "0600700"
    assert all(lote["modo"] == "delta" for lote in erp.envelopes)

    assert sinc.rodada()["parados"] == []
    assert len(erp.envelopes) == 2
    monkeypatch.setattr(k, "agora_utc", lambda: "2026-11-28T15:15:00.000Z")
    _csv_fiscal(pasta / "filial.csv", {**filial, "regime_pis_cofins": "nao_cumulativo"})
    assert banco.importar_pasta(pasta)["filial"]["alteradas"] == 1
    assert sinc.rodada()["parados"] == []
    assert [lote["entidade"] for lote in erp.envelopes] == ["filial", "produto", "filial"]
    assert erp.envelopes[-1]["registros"][0]["regime_pis_cofins"] == "nao_cumulativo"


@pytest.mark.parametrize(("cadastro", "linha"), [
    ("filial", _filial_fiscal(regime_pis_cofins="CUMULATIVO")),
    ("produto", _produto_fiscal(cest="0")),
])
def test_dado_fiscal_malformado_para_antes_do_post(cadastro, linha):
    banco = Banco(":memory:")
    banco.gravar(cadastro, linha, tocar=False)
    erp = ErpFalso()
    mensagens = []

    resultado = Sincronizador(banco, erp, aviso=mensagens.append).rodada([cadastro])

    assert resultado == {"resumo": {cadastro: {"enviados": 0}}, "parados": [cadastro]}
    assert not erp.enviados
    assert any("1 linha(s) fora do formato" in aviso for aviso in mensagens)


def test_data_hora_local_mostra_dia_e_hora_legiveis():
    import os
    import time
    if not hasattr(time, "tzset"):
        return
    antes = os.environ.get("TZ")
    os.environ["TZ"] = "America/Manaus"
    time.tzset()
    try:
        assert k.data_hora_local("2026-11-30T13:36:54.123Z") == "30/11/2026 09:36:54"
        assert k.data_hora_local("") == ""
    finally:
        if antes is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = antes
        time.tzset()


def test_mockup_passa_nas_regras_fiscais_do_erp():
    """RN-FIS-02: filial de CRT 3 leva o regime de PIS/COFINS. RN-CAD-04: NCM de ST leva o CEST do mesmo NCM; NCM 85071000 não está vigente."""
    import csv
    from pathlib import Path
    pasta = Path(__file__).resolve().parent.parent / "mockup-data"
    ler = lambda n: list(csv.DictReader(open(pasta / f"{n}.csv", encoding="utf-8-sig"), delimiter=";"))
    assert all(f["regime_pis_cofins"] in ("cumulativo", "nao_cumulativo") for f in ler("filial") if f["crt"] == "3")
    cest_ncm = {"87089990": "0107500", "85071090": "0105300", "27101932": "0600700", "40111000": "1600100", "38190000": ""}
    for p in ler("produto"):
        assert p["ncm"] in cest_ncm, p["external_id"]
        assert p["cest"] == cest_ncm[p["ncm"]], p["external_id"]


# ---------------------------------------------------------------------------------------------- catálogo na entrada (T-0146)
def _carregar_gerador():
    import importlib.util
    espec = importlib.util.spec_from_file_location("gerar_mockup", RAIZ / "ferramentas" / "gerar_mockup.py")
    modulo = importlib.util.module_from_spec(espec)
    espec.loader.exec_module(modulo)
    return modulo


def test_catalogo_no_removido_e_arvore_catalogo_embutida_em_produto():
    assert "catalogo_no" not in k.ORDEM
    assert "catalogo_no" not in k.ROTULOS
    assert "catalogo_no" not in k.RECURSO_REST
    assert "catalogo_no" not in k.CAMPOS
    assert "catalogo" not in k.RECURSOS_CADASTROS_REST
    assert "catalogo" not in k.ROTULOS_RECURSOS_REST
    cols_prod = k.colunas("produto")
    assert "arvore_catalogo" in cols_prod
    assert "catalogo_no_external_id" not in cols_prod


def test_produto_arvore_catalogo_converte_preserva_virgulas_e_confere():
    # Split por | e > preservando vírgulas em nomes de categorias (ADR 0035)
    reg, erros = k.para_registro("produto", {
        "external_id": "P1", "sku": "S1", "nome": "N", "unidade": "UN",
        "arvore_catalogo": "Peças, Acessórios | Freios > Pastilhas, Discos | Linha Leve",
    })
    assert erros == []
    assert reg["arvore_catalogo"] == ["Peças, Acessórios", "Freios", "Pastilhas, Discos", "Linha Leve"]

    # 8 níveis exatos e segmento com 120 caracteres são aceitos
    oito_niveis = "|".join(f"Nivel {i}" for i in range(1, 9))
    reg8, erros8 = k.para_registro("produto", {
        "external_id": "P8", "sku": "S8", "nome": "N", "unidade": "UN", "arvore_catalogo": oito_niveis,
    })
    assert erros8 == [] and len(reg8["arvore_catalogo"]) == 8

    reg120, erros120 = k.para_registro("produto", {
        "external_id": "P120", "sku": "S120", "nome": "N", "unidade": "UN", "arvore_catalogo": "A" * 120,
    })
    assert erros120 == [] and reg120["arvore_catalogo"] == ["A" * 120]

    # Lista vazia explícita ("[]") desvincula no ERP; campo vazio é omitido
    reg_limpa, erros_limpa = k.para_registro("produto", {
        "external_id": "P0", "sku": "S0", "nome": "N", "unidade": "UN", "arvore_catalogo": "[]",
    })
    assert erros_limpa == [] and reg_limpa["arvore_catalogo"] == []

    # PATCH limpando arvore_catalogo envia [] para desvincular no ERP
    patch_limpa, erros_patch = k.para_payload_unitario(
        "produto",
        {"external_id": "P0", "sku": "S0", "nome": "N", "unidade": "UN", "arvore_catalogo": ""},
        campos_alterados={"arvore_catalogo"},
    )
    assert erros_patch == [] and patch_limpa == {"arvore_catalogo": []}


@pytest.mark.parametrize("valor", [
    "|".join(f"N{i}" for i in range(1, 10)),  # 9 níveis (> 8)
    "Freios||Pastilhas",                      # segmento vazio no meio
    "|",                                      # somente separador
    "Freios|   |Leve",                        # segmento só espaços
    "X" * 121,                                # segmento acima de 120 caracteres
    "Freios|" + "Y" * 121,                    # segundo segmento acima de 120 caracteres
])
def test_produto_arvore_catalogo_recusa_fora_dos_tetos(valor):
    _, erros = k.para_registro("produto", {"external_id": "P-ERR", "sku": "S", "nome": "N", "unidade": "UN", "arvore_catalogo": valor})
    assert any(e.startswith("arvore_catalogo:") for e in erros), erros
    assert valor not in "".join(erros)  # o erro não ecoa o valor


def test_produto_monta_referencias_e_oferece_junto():
    reg, erros = k.para_registro("produto", {
        "external_id": "P1", "sku": "S1", "nome": "N", "unidade": "UN",
        "arvore_catalogo": "Freios|Disco|Pastilha|Linha Leve", "categoria": "Freios", "marca_codigo": "BAP01",
        "aplicacao": "Gol 1.0 2010 a 2014", "referencia_1": "123", "marca_referencia_1": "Bosch", "referencia_3": "789", "marca_referencia_3": "Cobreq",
        "oferece_junto": "THA-PRO-A|THA-PRO-B"})
    assert erros == []
    assert reg["arvore_catalogo"] == ["Freios", "Disco", "Pastilha", "Linha Leve"]
    assert reg["categoria"] == "Freios" and reg["marca_codigo"] == "BAP01" and reg["aplicacao"] == "Gol 1.0 2010 a 2014"
    assert reg["referencias"] == [{"marca_nome": "Bosch", "codigo": "123"}, {"marca_nome": "Cobreq", "codigo": "789"}]
    assert reg["oferece_junto"] == ["THA-PRO-A", "THA-PRO-B"]
    assert not any(c.startswith(("referencia_", "marca_referencia_")) for c in reg)


def test_produto_sem_catalogo_continua_valido_e_sem_arrays():
    reg, erros = k.para_registro("produto", {"external_id": "P2", "sku": "S2", "nome": "N", "unidade": "UN"})
    assert erros == [] and "referencias" not in reg and "oferece_junto" not in reg and "arvore_catalogo" not in reg


@pytest.mark.parametrize("campo, valor", [("categoria", "X" * 81), ("marca_codigo", "X" * 31), ("referencia_2", "X" * 31), ("arvore_catalogo", "X" * 121)])
def test_produto_catalogo_recusa_acima_do_teto(campo, valor):
    _, erros = k.para_registro("produto", {"external_id": "P3", "sku": "S", "nome": "N", "unidade": "UN", campo: valor})
    assert any(e.startswith(campo) for e in erros), erros


def test_banco_antigo_ganha_as_colunas_novas_e_o_csv_antigo_nao_apaga_o_catalogo(tmp_path):
    caminho = tmp_path / "antigo.sqlite3"
    con = sqlite3.connect(caminho)
    con.execute("CREATE TABLE produto (external_id TEXT PRIMARY KEY, ativo TEXT, alterado_em TEXT, sku TEXT, nome TEXT, unidade TEXT, ean TEXT, marca TEXT, ncm TEXT, cest TEXT)")
    con.execute("INSERT INTO produto VALUES ('P1','1','2026-01-01T00:00:00.000Z','S1','Nome','UN','','BAP','87089990','0107500')")
    con.commit()
    con.close()
    b = Banco(caminho)
    cols = {r["name"] for r in b.con.execute("PRAGMA table_info(produto)")}
    assert {"arvore_catalogo", "categoria", "marca_codigo", "aplicacao", "oferece_junto", "referencia_1", "marca_referencia_3"} <= cols
    b.con.execute("UPDATE produto SET categoria='Freios', arvore_catalogo='Freios|Pastilhas' WHERE external_id='P1'")
    b.con.commit()
    csv_antigo = tmp_path / "produto.csv"
    csv_antigo.write_text("external_id;ativo;alterado_em;sku;nome;unidade;ean;marca;ncm;cest\nP1;1;;S1;Nome;UN;;BAP;87089990;0107500\n", encoding="utf-8-sig")
    assert b.importar_csv("produto", csv_antigo)["iguais"] == 1
    p1 = b.linhas("produto")[0]
    assert p1["categoria"] == "Freios" and p1["arvore_catalogo"] == "Freios|Pastilhas"


def test_gerador_monta_a_arvore_do_catalogo():
    g = _carregar_gerador()
    base = [
        {"CODIGO_BAP": "A1", "CATEGORIA": "Freios", "SISTEMA": "Disco", "FAMILIA": "Pastilha", "LINHA": "Linha Leve", "DESCRICAO": "Pastilha A1"},
        {"CODIGO_BAP": "A2", "CATEGORIA": "Freios", "SISTEMA": "Disco", "FAMILIA": "Disco", "LINHA": "Linha Leve", "DESCRICAO": "Disco A2"},
        {"CODIGO_BAP": "B1", "CATEGORIA": "Motor", "SISTEMA": "", "FAMILIA": "Ignorada", "DESCRICAO": "Sem sistema"},
        {"CODIGO_BAP": "C1", "DESCRICAO": "Sem catálogo"},
    ]
    produtos = g.montar_produtos(base)
    p = {x["sku"]: x for x in produtos}
    assert p["A1"]["arvore_catalogo"] == "Freios|Disco|Pastilha|Linha Leve" and p["A1"]["categoria"] == "Freios"
    assert p["A2"]["arvore_catalogo"] == "Freios|Disco|Disco|Linha Leve"
    assert p["B1"]["arvore_catalogo"] == "Motor" and p["C1"]["arvore_catalogo"] == ""
    for ln in produtos:
        assert k.para_registro("produto", ln)[1] == []


def test_gerador_separa_referencias_e_oferece_junto():
    g = _carregar_gerador()
    real = "REFERENCIAS CRUZADAS - AMPRI: 24125, TRW: 16900255S, NAKATA: NCDH50002, CÓD. ORIGINAL: 16151141S; INDISA: CX450255"
    assert g.parse_referencias(real) == [("AMPRI", "24125"), ("TRW", "16900255S"), ("NAKATA", "NCDH50002"), ("CÓD. ORIGINAL", "16151141S"), ("INDISA", "CX450255")]
    assert g.parse_referencias("REFERENCIAS CRUZADAS - CÓD. ORIGINAL: 46450678 / 46540679 / 51787666; INDISA: CX350162") == [("CÓD. ORIGINAL", "46450678"), ("CÓD. ORIGINAL", "46540679"), ("CÓD. ORIGINAL", "51787666"), ("INDISA", "CX350162")]
    assert g.parse_referencias("REFERENCIAS CRUZADAS - NAKATA: NCDH 10002, SEM CODIGO:, : 55, LONGA: " + "9" * 31) == [("NAKATA", "NCDH 10002")]
    assert g.parse_referencias(None) == [] and g.parse_referencias("") == []
    existentes = {"A", "B", "C", "D", "E"}
    assert g.parse_oferece_junto("A, B / Z; C D E", existentes, "E") == ["A", "B", "C"]
    assert g.parse_oferece_junto("E;A;A", existentes, "E") == ["A"]
    produtos = g.montar_produtos([
        {"CODIGO_BAP": "A", "CATEGORIA": "Freios", "REFERENCIAS_CRUZADAS": "REFERENCIAS CRUZADAS - BOSCH: 1; TRW: 2", "OFERECA_JUNTO": "B,Z", "APLICACAO": "  Gol   1.0 " + "x" * 3000},
        {"CODIGO_BAP": "B", "CATEGORIA": "Freios"}])
    a = produtos[0]
    assert (a["referencia_1"], a["marca_referencia_1"], a["referencia_2"], a["marca_referencia_2"]) == ("1", "BOSCH", "2", "TRW") and "referencia_3" not in a
    assert a["oferece_junto"] == "B" and a["aplicacao"] == "Gol 1.0 " + "x" * 3000
    assert a["arvore_catalogo"] == "Freios"
    assert k.para_registro("produto", a)[1] == []


def test_mockup_data_usa_chaves_naturais_limpas_sem_prefixo():
    import csv, re
    pasta = RAIZ / "mockup-data"
    prefixo_proibido = re.compile(r"^(THA-|BAP-|FIL-|CLI-|PRO-|VEN-|FOR-|PRZ-|TAB-|PRE-|EST-|PED-|NF-|TIT-|DEP-|BAP-USR-)")
    for cad in k.ORDEM:
        arq = pasta / f"{cad}.csv"
        assert arq.exists(), f"Falta {arq}"
        with open(arq, encoding="utf-8-sig", newline="") as f:
            r = csv.DictReader(f, delimiter=";")
            cols = [c for c in (r.fieldnames or []) if c == "external_id" or c.endswith("_external_id")]
            assert "external_id" in cols
            for i, row in enumerate(r, start=2):
                for c in cols:
                    v = (row.get(c) or "").strip()
                    if v:
                        assert not prefixo_proibido.match(v), f"{cad}.csv:{i} {c}={v}"
                if cad == "produto":
                    for ref_col in ("oferece_junto", "similares"):
                        for item in (row.get(ref_col) or "").split("|"):
                            item = item.strip()
                            if item:
                                assert not prefixo_proibido.match(item), f"produto.csv:{i} {ref_col}={item}"


def test_massa_do_catalogo_respeita_o_contrato_e_os_tetos():
    import csv
    pasta = RAIZ / "mockup-data"
    assert not (pasta / "catalogo_no.csv").exists()
    with open(pasta / "produto.csv", encoding="utf-8-sig") as f:
        produtos = list(csv.DictReader(f, delimiter=";"))
    assert produtos
    existentes = {p["external_id"] for p in produtos}
    com_arvore = 0
    for p in produtos:
        reg, erros = k.para_registro("produto", p)
        assert erros == [], p["external_id"]
        if p["arvore_catalogo"]:
            com_arvore += 1
            niveis = reg["arvore_catalogo"]
            assert 1 <= len(niveis) <= k.NIVEL_MAXIMO_CATALOGO, p["external_id"]
            assert all(1 <= len(seg) <= k.MAX_ARVORE_CATALOGO_CHARS for seg in niveis), p["external_id"]
            assert niveis[0][:80] == p["categoria"], p["external_id"]
        juntos = [x for x in p["oferece_junto"].split("|") if x]
        assert len(juntos) <= k.MAX_OFERECE_JUNTO and set(juntos) <= existentes and p["external_id"] not in juntos
        assert len(reg.get("referencias", [])) <= k.MAX_REFERENCIAS and len(p["aplicacao"]) <= k.MAX_APLICACAO
    assert com_arvore == len(produtos)  # todo produto da massa tem árvore do catálogo embutida


def test_aba_dados_mostra_alterado_em_na_hora_local():
    from simulador import contrato as k
    exibido = k.valor_exibido("alterado_em", "2026-11-30T13:54:01.473Z")
    assert "T" not in exibido and "Z" not in exibido
    assert exibido.startswith(("30/11/2026", "29/11/2026", "01/12/2026"))
    assert k.valor_exibido("codigo", "0101001") == "0101001"
    assert k.valor_exibido("alterado_em", None) == ""


# ---------------------------------------------------------------------------------------------- API REST /v1 (ADR 0027)
def test_resposta_vazia_nao_autoriza_envio_ampliado(monkeypatch):
    from simulador.api import ClienteApi, ErroLimiteCatalogo

    cli = ClienteApi("https://erp.example", "teste", "ficticia")
    monkeypatch.setattr(cli, "_consultar_publico", lambda caminho: Resposta(200, None))
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: pytest.fail("Não deve enviar o produto"))
    with pytest.raises(ErroLimiteCatalogo, match="evitar perda de dados"):
        cli.atualizar_parcial("produto", "P", {"aplicacao": "x" * 2001})


def test_versao_simulador_nao_sobe_antes_da_release():
    from simulador.api import VERSAO_SIMULADOR
    assert VERSAO_SIMULADOR == "1.0.27"


def test_config_modo_api_retrocompativel_e_sem_chave_no_json(tmp_path, monkeypatch):
    from simulador import config

    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(config, "keyring", None)
    pasta = config.pasta_dados()
    # Arquivo empresa.json antigo (v1.0.7) sem `modo_api`
    (pasta / "empresa.json").write_text(json.dumps({
        "razao_social": "Autopecas Simulada",
        "conector_id": "con-ficticio",
        "erp_url": "https://erp.exemplo.invalid",
    }), encoding="utf-8")

    emp = config.carregar()
    assert emp.modo_api == config.MODO_REST_V1
    assert emp.conector_id == "con-ficticio"

    emp.modo_api = config.MODO_ENTRADA_LEGADO
    config.salvar(emp)
    config.gravar_chave("con-ficticio", "mk_live_SEGREDO_TOTAL_NAO_GRAVAR_EM_JSON")

    recarregada = config.carregar()
    assert recarregada.modo_api == config.MODO_ENTRADA_LEGADO
    conteudo = (pasta / "empresa.json").read_text(encoding="utf-8")
    assert "mk_live_" not in conteudo and "SEGREDO_TOTAL" not in conteudo
    assert config.prefixo("mk_live_SEGREDO_TOTAL_NAO_GRAVAR_EM_JSON") == "mk_live_••••••••"
    assert config.remover_chave("con-ficticio") is True
    assert config.ler_chave("con-ficticio") == ""


def test_contrato_mapeamento_rest_url_external_id_e_envelope_completo():
    assert len(k.RECURSO_REST) == 8
    assert set(k.RECURSO_REST.keys()) == set(k.ORDEM)
    assert set(k.RECURSO_REST.values()) == set(k.RECURSOS_CADASTROS_REST)
    assert len(k.RECURSOS_CADASTROS_REST) == 8
    assert "enderecos" not in k.RECURSOS_CADASTROS_REST
    assert "catalogo" not in k.RECURSOS_CADASTROS_REST
    assert "produto_unidade" not in k.ORDEM
    assert "cliente_endereco" not in k.ORDEM
    assert "catalogo_no" not in k.ORDEM
    assert set(k.RECURSOS_RETORNO_ERP.keys()) == {"pedidos", "pre-cadastros", "notas-fiscais", "titulos"}
    assert k.RECURSOS_RETORNO_ERP["notas-fiscais"]["somente_leitura"] is True

    # RN-INF-24: prefixo ext: com URL-encoding seguro
    assert k.url_external_id("THA-PRO-CXD13062") == "ext:THA-PRO-CXD13062"
    assert k.url_external_id("SKU/10 20 ç") == "ext:SKU%2F10%2020%20%C3%A7"
    assert k.caminho_unitario("produto", "SKU/10") == "/produtos/ext:SKU%2F10"
    with pytest.raises(ValueError):
        k.url_external_id("")

    # Envelope carga completa (RN-INF-22) e rejeição de sessao no modo delta (ADR 0027)
    env = k.envelope("estoque", [{"external_id": "E1"}], None, modo="completo", sessao={"id": "sess-1", "parte": 1, "ultimo": True})
    assert env["modo"] == "completo"
    assert env["sessao"] == {"id": "sess-1", "parte": 1, "ultimo": True}
    with pytest.raises(ValueError):
        k.envelope("estoque", [], None, modo="completo")
    with pytest.raises(ValueError, match="delta"):
        k.envelope("estoque", [], None, modo="delta", sessao={"id": "sess-1", "parte": 1, "ultimo": True})


def test_contrato_payload_unitario_post_put_patch_caixa_master_e_enderecos_ibge():
    prod = {
        "external_id": "THA-PRO-1", "ativo": "1", "alterado_em": "2026-12-04T10:00:00.000Z",
        "sku": "CXD1", "nome": "Caixa Direção", "unidade": "UN",
        "caixa_master_unidade": "CX", "caixa_master_quantidade": "12", "caixa_master_ean": "7891234567895",
        "ncm": "87089990", "cest": "0107500",
        "referencia_1": "24125", "marca_referencia_1": "AMPRI",
    }

    payload_put, erros = k.para_payload_unitario("produto", prod)
    assert erros == []
    assert "alterado_em" not in payload_put
    assert payload_put["sku"] == "CXD1"
    assert payload_put["unidade"] == "UN"
    assert payload_put["caixa_master_unidade"] == "CX"
    assert payload_put["caixa_master_quantidade"] == 12
    assert payload_put["caixa_master_ean"] == "7891234567895"

    payload_patch, erros_p = k.para_payload_unitario(
        "cliente",
        {
            "external_id": "C1", "razao_social": "Empresa Nova",
            "endereco_principal_codigo_uf": "13", "endereco_principal_uf": "AM",
            "endereco_principal_codigo_municipio": "1302603", "endereco_principal_municipio": "Manaus",
        },
        campos_alterados={"razao_social", "endereco_principal_municipio", "endereco_principal_codigo_municipio"},
    )
    assert erros_p == []
    assert payload_patch == {
        "razao_social": "Empresa Nova",
        "endereco_principal": {"codigo_municipio": "1302603", "municipio": "Manaus"},
    }


class ClienteRestGravador:
    """Stub de ClienteApi que registra chamadas reais sem rede usando o próprio ClienteApi._chamar."""

    @staticmethod
    def criar(monkeypatch, manipulador, modo_api="rest_v1", chave="mk_live_CHAVE_SECRETA_TESTE_1234567890"):
        from simulador.api import ClienteApi

        chamadas = []
        cli = ClienteApi("https://erp.exemplo.invalid", "bancocliente", chave, modo_api=modo_api)

        def fake_chamar(metodo, caminho, corpo=None, idem=None, cabecalhos_extras=None):
            chamadas.append({
                "metodo": metodo,
                "url": cli.base + caminho,
                "caminho": caminho,
                "corpo": corpo,
                "idem": idem,
                "cabecalhos_extras": cabecalhos_extras or {},
            })
            return manipulador(metodo, caminho, corpo, idem, cabecalhos_extras or {})

        monkeypatch.setattr(cli, "_chamar", fake_chamar)
        return cli, chamadas


def test_fluxo1_rotas_rest_e_compatibilidade_entrada_legado(monkeypatch):
    from simulador import config
    from simulador.api import ErroModoApi

    # Modo REST v1 (padrão)
    def criar_handler():
        estado = {"cursor": None}

        def ok_rest(metodo, caminho, corpo, idem, _extras):
            if caminho.startswith("/cursores/"):
                return Resposta(200, {"cursor": estado["cursor"]})
            if metodo == "POST" and caminho.endswith("/lotes"):
                ult = corpo["registros"][-1]
                estado["prox"] = {"alterado_em": ult["alterado_em"], "external_id": ult["external_id"]}
                return Resposta(202, {"lote_id": "lote-rest-1", "status": "recebido"})
            if caminho.startswith("/lotes/"):
                estado["cursor"] = estado["prox"]
                return Resposta(200, {"lote_id": "lote-rest-1", "status": "concluido", "cursor": estado["cursor"], "contagens": {"recebidas": 1, "novas": 1, "com_erro": 0}, "erros": []})
            return Resposta(200, {"ok": True})

        return ok_rest

    cli_rest, calls_rest = ClienteRestGravador.criar(monkeypatch, criar_handler(), modo_api=config.MODO_REST_V1)
    banco = Banco(":memory:")
    _salvar_vendedor(banco, "Vendedor REST", "2026-12-04T10:00:00.000Z")
    res = Sincronizador(banco, cli_rest, aviso=lambda _m: None, espera_lote_s=0).rodada(["vendedor"])
    assert res["parados"] == []
    assert [c["url"] for c in calls_rest] == [
        "https://erp.exemplo.invalid/v1/cursores/vendedores",
        "https://erp.exemplo.invalid/v1/vendedores/lotes",
        "https://erp.exemplo.invalid/v1/lotes/lote-rest-1?limite_erros=100",
        "https://erp.exemplo.invalid/v1/cursores/vendedores",
    ]
    assert calls_rest[1]["idem"].startswith("sim-vendedor-")
    hist = banco.historico()[0]
    assert hist["operacao"] == "lote" and hist["recurso_rest"] == "POST /v1/vendedores/lotes" and hist["http_status"] == 200

    # Modo legado (/v1/entrada)
    cli_leg, calls_leg = ClienteRestGravador.criar(monkeypatch, criar_handler(), modo_api=config.MODO_ENTRADA_LEGADO)
    assert cli_leg.destino != cli_rest.destino
    banco_leg = Banco(":memory:")
    _salvar_vendedor(banco_leg, "Vendedor Legado", "2026-12-04T10:00:00.000Z")
    res_leg = Sincronizador(banco_leg, cli_leg, aviso=lambda _m: None, espera_lote_s=0).rodada(["vendedor"])
    assert res_leg["parados"] == []
    assert calls_leg[0]["url"] == "https://erp.exemplo.invalid/v1/entrada/cursores/vendedor"
    assert calls_leg[1]["url"] == "https://erp.exemplo.invalid/v1/entrada/lotes"
    assert banco_leg.historico()[0]["operacao"] == "lote_legado"
    assert banco_leg.historico()[0]["recurso_rest"] == "POST /v1/entrada/lotes"

    # Operações exclusivas REST bloqueadas com aviso claro no modo legado
    with pytest.raises(ErroModoApi):
        cli_leg.criar_unitario("vendedor", {"external_id": "V1", "nome": "Ana"})
    with pytest.raises(ErroModoApi):
        cli_leg.listar_delta("pedidos")
    with pytest.raises(ErroModoApi):
        cli_leg.confirmar_inativacao("lote-1", "tok-1")


def test_fluxo1_trava_30pct_aguardando_confirmacao_e_confirmar_inativacao(monkeypatch):
    def handler(metodo, caminho, corpo, idem, extras):
        if metodo == "POST" and caminho == "/vendedores/lotes":
            assert corpo["modo"] == "completo"
            assert corpo["sessao"]["ultimo"] is True
            return Resposta(202, {"lote_id": "lote-trava-30"})
        if metodo == "GET" and caminho.startswith("/lotes/lote-trava-30"):
            return Resposta(200, {
                "lote_id": "lote-trava-30",
                "status": "aguardando_confirmacao",
                "contagens": {"recebidas": 1, "novas": 0, "atualizadas": 1, "com_erro": 0},
                "inativacao": {"situacao": "aguardando_confirmacao", "candidatos": 45, "percentual": 45.0, "expira_em": "2026-12-11T10:00:00.000Z"},
                "cursor": None,
                "erros": [],
            })
        if metodo == "POST" and caminho == "/lotes/lote-trava-30/confirmar-inativacao":
            if extras.get("X-Macuxi-Confirmar-Inativacao") == "tok-expirado":
                return Resposta(412, {"codigo": "PRECONDICAO_FALHOU", "mensagem": "Token expirado", "request_id": "req_412"})
            return Resposta(200, {"lote_id": "lote-trava-30", "status": "concluido", "inativadas": 45})
        return Resposta(200, {})

    cli, calls = ClienteRestGravador.criar(monkeypatch, handler)
    banco = Banco(":memory:")
    _salvar_vendedor(banco, "Vendedor Trava")
    avisos = []
    sinc = Sincronizador(banco, cli, aviso=avisos.append, espera_lote_s=0)
    res = sinc.rodada(["vendedor"], modo="completo", sessao_id="sess-trava-1")
    assert res["parados"] == ["vendedor"]
    assert any("aguardando_confirmacao" in a and "45" in a for a in avisos)
    assert banco.historico()[0]["status"] == "aguardando_confirmacao"
    assert banco.historico()[0]["operacao"] == "lote_completo"

    # Falha 412 com token expirado
    ok_exp, resp_exp, err_exp = sinc.confirmar_inativacao_lote("lote-trava-30", "vendedor", "tok-expirado")
    assert not ok_exp and resp_exp.status == 412 and err_exp is not None and err_exp.codigo == "PRECONDICAO_FALHOU"

    # Sucesso com token válido
    ok_conf, resp_conf, err_conf = sinc.confirmar_inativacao_lote("lote-trava-30", "vendedor", "tok-valido-123")
    assert ok_conf and resp_conf.status == 200 and err_conf is None
    assert calls[-1]["cabecalhos_extras"]["X-Macuxi-Confirmar-Inativacao"] == "tok-valido-123"
    assert calls[-1]["idem"]
    assert banco.historico()[0]["status"] == "inativacao_confirmada"


def test_estoque_imediato_recalcula_o_par_e_mantem_o_id_do_saldo_do_lote(monkeypatch):
    from simulador.api import OperadorUnitario

    filial, produto, saldo = (f"00000000-0000-4000-8000-{n:012d}" for n in (1, 2, 3))
    fotos = []
    def handler(metodo, caminho, corpo, idem, _extras):
        if metodo == "GET":
            if caminho == "/filiais/ext:F1":
                return Resposta(200, {"id": filial})
            if caminho == "/produtos/ext:P1":
                return Resposta(200, {"id": produto})
            assert caminho.startswith("/estoque?") and f"filial_id={filial}" in caminho and f"produto_id={produto}" in caminho
            return Resposta(200, {"itens": [{"id": saldo, "external_id": None, "produto_id": produto, "filial_id": filial}]})
        assert (metodo, caminho) == ("PATCH", f"/estoque/{saldo}")
        fotos.append(corpo)
        return Resposta(200, {"id": saldo, **corpo})

    cli, _ = ClienteRestGravador.criar(monkeypatch, handler)
    with Banco(":memory:") as banco:
        op = OperadorUnitario(banco, cli)
        for dep, fil, prod, valor in [("D1", "F1", "P1", "9"), ("D2", "F1", "P1", "4"),
                                      ("D3", "F2", "P1", "99"), ("D4", "F1", "P2", "99")]:
            banco.gravar("estoque", {"external_id": dep, "filial_external_id": fil,
                                      "produto_external_id": prod, "deposito_external_id": dep, "saldo": valor})
        linha = next(l for l in banco.linhas("estoque") if l["external_id"] == "D1")
        assert op.atualizar_parcial("estoque", "D1", linha, {"saldo"})[0]
        for dep in ("D1", "D2", "D2"):
            banco.inativar("estoque", dep)
            assert op.inativar("estoque", dep)[0]
        assert fotos == [{"ativo": True, "saldo": v} for v in (13, 4, 0, 0)]


def test_fluxo2_unitario_post_patch_put_delete_erros_e_bloqueio_fiscal(monkeypatch):
    from simulador.api import OperadorUnitario

    respostas = {
        ("POST", "/vendedores"): Resposta(201, {"id": "0193c9a4-1", "external_id": "VEN/01"}),
        ("PATCH", "/vendedores/ext:VEN%2F01"): Resposta(200, {"id": "0193c9a4-1", "external_id": "VEN/01"}),
        ("PUT", "/vendedores/ext:VEN%2F01"): Resposta(200, {"id": "0193c9a4-1", "external_id": "VEN/01", "ativo": True}),
        ("DELETE", "/vendedores/ext:VEN%2F01"): Resposta(204, None),
        ("POST", "/produtos"): Resposta(201, {"id": "0193c9a4-p1", "external_id": "THA-PRO-1"}),
        ("POST", "/pedidos/0193-ped-1/cancelar"): Resposta(200, {"id": "0193-ped-1", "status": "cancelado"}),
        ("PUT", "/clientes/ext:CLI-CONFLITO"): Resposta(422, {"codigo": "RN-CAD-01", "mensagem": "Documento inválido", "request_id": "req_422"}),
    }

    def handler(metodo, caminho, corpo, idem, _extras):
        return respostas[(metodo, caminho)]

    cli, calls = ClienteRestGravador.criar(monkeypatch, handler)
    banco = Banco(":memory:")
    op = OperadorUnitario(banco, cli)

    # POST (201)
    ok, r, err, fmts = op.criar("vendedor", {"external_id": "VEN/01", "ativo": "1", "nome": "Ana"})
    assert ok and r.status == 201 and err is None and fmts == []
    assert calls[-1]["idem"].startswith("sim-post-vendedores-")

    # PATCH (200)
    ok, r, err, fmts = op.atualizar_parcial("vendedor", "VEN/01", {"external_id": "VEN/01", "nome": "Ana Maria"}, {"nome"})
    assert ok and r.status == 200 and calls[-1]["corpo"] == {"nome": "Ana Maria"}

    # PUT (200, reativação)
    ok, r, err, fmts = op.upsert("vendedor", {"external_id": "VEN/01", "ativo": "1", "nome": "Ana Maria"})
    assert ok and r.status == 200 and calls[-1]["corpo"]["ativo"] is True

    # DELETE (204)
    ok, r, err = op.inativar("vendedor", "VEN/01")
    assert ok and r.status == 204

    # Produto com Caixa Master embutida (sem endpoint /produtos/:id/unidades)
    ok, r, err, fmts = op.criar("produto", {
        "external_id": "THA-PRO-1", "ativo": "1", "sku": "SKU-1", "nome": "Óleo 5W30",
        "unidade": "BALDE", "caixa_master_unidade": "CX", "caixa_master_quantidade": "4",
        "caixa_master_ean": "7891234567895", "ncm": "27101932", "cest": "0600700",
    })
    assert ok and r.status == 201 and fmts == []
    assert calls[-1]["corpo"]["caixa_master_unidade"] == "CX" and calls[-1]["corpo"]["caixa_master_quantidade"] == 4

    # Cancelar pedido (POST /v1/pedidos/:id/cancelar)
    ok, r, err = op.cancelar_pedido("0193-ped-1", "Desistência simulada")
    assert ok and r.status == 200 and calls[-1]["idem"]

    # Erro 422 preserva dado local e grava histórico sem vazar payload
    cli_linha = {"external_id": "CLI-CONFLITO", "ativo": "1", "razao_social": "Cliente Teste", "filial_external_id": "F1", "limite_credito_cents": "1000"}
    banco.gravar("cliente", cli_linha)
    ok, r, err, fmts = op.upsert("cliente", cli_linha)
    assert not ok and r.status == 422 and err is not None and err.codigo == "RN-CAD-01"
    assert banco.contar("cliente") == 1  # registro preservado no SQLite

    # Bloqueio absoluto de escrita fiscal (RN-INF-19)
    with pytest.raises(ValueError, match="RN-INF-19"):
        cli.criar_unitario("notas-fiscais", {"numero": "1"})
    with pytest.raises(ValueError, match="RN-INF-19"):
        cli.inativar_unitario("notas-fiscais", "NF-1")

    ops = {h["operacao"] for h in banco.historico()}
    assert {"unitario_post", "unitario_patch", "unitario_put", "unitario_delete"} <= ops


def test_fluxo3_recebimento_delta_multipage_watermark_inativos_e_403_isolado(tmp_path, monkeypatch):
    from simulador.api import SincronizadorRecebimento

    chave_secreta = "mk_live_CHAVE_ULTRASSECRETA_NAO_PODE_VAZAR_999"
    paginas_pedidos = [
        {
            "itens": [
                {"id": "ped-1", "external_id": "EXT-P1", "numero_erp": "PED-001", "cliente_external_id": "C1", "filial_external_id": "F1",
                 "status": "aprovado", "total_cents": 15000, "ambiente": "homologacao", "updated_at": "2026-12-04T10:00:00.000Z", "deleted_at": None},
            ],
            "proximo_cursor": "cur-pag-2",
            "tem_mais": True,
            "servidor_em": "2026-12-04T10:05:00.000Z",
        },
        {
            "itens": [
                {"id": "ped-2", "external_id": "EXT-P2", "numero_erp": "PED-002", "cliente_external_id": "C2", "filial_external_id": "F1",
                 "status": "cancelado", "total_cents": 8900, "ambiente": "homologacao", "ativo": False,
                 "updated_at": "2026-12-04T10:02:00.000Z", "deleted_at": "2026-12-04T10:02:00.000Z"},
            ],
            "proximo_cursor": None,
            "tem_mais": False,
            "servidor_em": "2026-12-04T10:05:05.000Z",
        },
    ]

    def handler(metodo, caminho, _corpo, _idem, _extras):
        if caminho.startswith("/pedidos?"):
            if "cursor=cur-pag-2" in caminho:
                return Resposta(200, paginas_pedidos[1])
            if "alterado_desde=2026-12-04T10%3A05%3A00.000Z" in caminho:
                return Resposta(200, {"itens": [], "proximo_cursor": None, "tem_mais": False, "servidor_em": "2026-12-04T10:10:00.000Z"})
            return Resposta(200, paginas_pedidos[0])
        if caminho.startswith("/pre-cadastros?"):
            return Resposta(200, {
                "itens": [{
                    "id": "pre-1", "external_id": "EXT-PRE-1", "razao_social": "Oficina Simulada Ltda",
                    "documento": "52998224725", "vendedor_external_id": "V1", "status": "pendente",
                    "updated_at": "2026-12-04T10:01:00.000Z",
                }],
                "proximo_cursor": None,
                "tem_mais": False,
                "servidor_em": "2026-12-04T10:05:00.000Z",
            })
        if caminho.startswith("/notas-fiscais?"):
            return Resposta(403, {
                "codigo": "ESCOPO_INSUFICIENTE",
                "mensagem": "Escopo insuficiente",
                "detalhes": {"escopo_requerido": "notas-fiscais:ler"},
                "request_id": "req_nf_403",
            })
        if caminho.startswith("/titulos?"):
            return Resposta(200, {
                "itens": [{
                    "id": "tit-1", "external_id": "TIT-EXT-1", "nota_id": "nf-1",
                    "parcela": 1, "total_parcelas": 2, "vencimento": "2026-12-30",
                    "valor_cents": 12500, "saldo_cents": 12500, "status": "aberto",
                    "ambiente": "homologacao", "conta_como_real": False,
                    "updated_at": "2026-12-04T10:03:00.000Z",
                }],
                "proximo_cursor": None,
                "tem_mais": False,
                "servidor_em": "2026-12-04T10:05:00.000Z",
            })
        return Resposta(404, {})

    cli, calls = ClienteRestGravador.criar(monkeypatch, handler, chave=chave_secreta)
    caminho_db = tmp_path / "recebimento.sqlite3"
    banco = Banco(caminho_db)
    erros_403 = []
    avisos = []
    sinc = SincronizadorRecebimento(banco, cli, aviso=avisos.append, ao_erro_403=erros_403.append)

    res = sinc.rodada()
    # Pedidos, pré-cadastros e títulos concluíram normalmente mesmo com 403 em notas-fiscais
    assert res["resumo"]["pedidos"]["ok"] is True and res["resumo"]["pedidos"]["recebidos"] == 2
    assert res["resumo"]["pre-cadastros"]["ok"] is True and res["resumo"]["pre-cadastros"]["recebidos"] == 1
    assert res["resumo"]["titulos"]["ok"] is True and res["resumo"]["titulos"]["recebidos"] == 1
    assert res["resumo"]["notas-fiscais"]["ok"] is False and res["resumo"]["notas-fiscais"]["http_status"] == 403
    assert res["bloqueados"] == ["notas-fiscais"]
    assert len(erros_403) == 1 and erros_403[0].escopo_requerido == "notas-fiscais:ler"

    # Verifica incluir_inativos=true e deletado_em preservado
    assert all("incluir_inativos=true" in c["caminho"] for c in calls)
    peds = {p["id"]: p for p in banco.listar_recebidos("pedidos_erp")}
    assert peds["ped-2"]["deletado_em"] == "2026-12-04T10:02:00.000Z"
    tits = banco.listar_recebidos("titulos_erp")
    assert len(tits) == 1 and tits[0]["external_id"] == "TIT-EXT-1" and tits[0]["valor_cents"] == 12500

    # Watermark da primeira página salvo e enviado na segunda rodada
    cur = banco.ler_cursor_recebimento(cli.destino, "pedidos")
    assert cur is not None and cur["watermark"] == "2026-12-04T10:05:00.000Z"
    res2 = sinc.rodada(["pedidos"])
    assert res2["resumo"]["pedidos"]["ok"] is True
    assert "alterado_desde=2026-12-04T10%3A05%3A00.000Z" in calls[-1]["caminho"]

    # Privacidade: CPF cru e chave secreta nunca gravados no SQLite nem nos avisos
    pre = banco.listar_recebidos("pre_cadastros_erp")[0]
    assert pre["documento_mascarado"] == "***4725"
    banco.con.close()
    bruto_db = caminho_db.read_bytes()
    assert chave_secreta.encode() not in bruto_db
    assert b"52998224725" not in bruto_db
    assert all(chave_secreta not in a for a in avisos)


def test_http_403_explicar_resposta_e_testar_permissoes_sem_vazamento(monkeypatch):
    from simulador.api import explicar_resposta

    chave_secreta = "mk_live_SEGREDO_ABSOLUTO_403_XYZ"
    # ESCOPO_INSUFICIENTE
    r_esc = Resposta(403, {
        "codigo": "ESCOPO_INSUFICIENTE",
        "mensagem": "Sem permissão",
        "detalhes": {"escopo_requerido": "notas-fiscais:ler"},
        "request_id": "req_0193",
    })
    e1 = explicar_resposta(r_esc, recurso="notas-fiscais", acao="ler", endpoint="GET /v1/notas-fiscais", conector_id="bancocliente", chave_prefixo="mk_live_••••••••")
    assert e1.codigo == "ESCOPO_INSUFICIENTE" and e1.escopo_requerido == "notas-fiscais:ler"
    assert "notas-fiscais:ler" in e1.mensagem and "Plataforma › Integração" in e1.mensagem
    assert chave_secreta not in e1.mensagem and all(chave_secreta not in p for p in e1.passos)

    # MODULO_INATIVO e EMPRESA_INATIVA
    e2 = explicar_resposta(Resposta(403, {"codigo": "MODULO_INATIVO"}))
    assert e2.codigo == "MODULO_INATIVO" and "licença" in e2.mensagem.lower()
    e3 = explicar_resposta(Resposta(403, {"codigo": "EMPRESA_INATIVA"}))
    assert e3.codigo == "EMPRESA_INATIVA" and "inativa" in e3.mensagem.lower()

    # testar_permissoes sondando sinal + 12 recursos (8 cadastros + 4 retornos incluindo titulos, sem /v1/enderecos nem /v1/catalogo)
    def handler(metodo, caminho, _corpo, _idem, _extras):
        if metodo == "POST" and caminho == "/sinal":
            return Resposta(200, {"ok": True})
        if caminho == "/notas-fiscais?limite=1":
            return r_esc
        return Resposta(200, {"itens": []})

    cli, _ = ClienteRestGravador.criar(monkeypatch, handler, chave=chave_secreta)
    diag = cli.testar_permissoes()
    assert diag["sinal_ok"] is True
    assert len(diag["permissoes"]) == 12
    assert sum(1 for p in diag["permissoes"] if p["liberado"]) == 11
    assert len(diag["erros_403"]) == 1 and diag["erros_403"][0].escopo_requerido == "notas-fiscais:ler"
    assert chave_secreta not in json.dumps([p["situacao"] for p in diag["permissoes"]])


def test_migracao_sqlite_v107_preserva_tudo_e_cria_tabelas_rest(tmp_path):
    caminho = tmp_path / "simulador_v107.sqlite3"
    leg = sqlite3.connect(caminho)
    with leg:
        leg.executescript("""
            CREATE TABLE vendedor (external_id TEXT PRIMARY KEY, ativo TEXT, alterado_em TEXT, nome TEXT, filial_external_id TEXT);
            CREATE TABLE historico (em TEXT, cadastro TEXT, lote_id TEXT, status TEXT, recebidas INT, novas INT,
                atualizadas INT, inalteradas INT, obsoletas INT, com_erro INT, detalhe TEXT);
            CREATE TABLE erros_linha (lote_id TEXT, cadastro TEXT, external_id TEXT, campo TEXT, codigo TEXT, mensagem TEXT);
            CREATE TABLE envios_lotes (destino TEXT NOT NULL, cadastro TEXT NOT NULL, chave TEXT NOT NULL,
                impressao TEXT NOT NULL, corpo TEXT, lote_id TEXT, recusado INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (destino, cadastro));
            INSERT INTO vendedor VALUES ('V-107', '1', '2026-11-30T10:00:00.000Z', 'Vendedor v107', 'F1');
            INSERT INTO historico VALUES ('2026-11-30T10:05:00.000Z', 'vendedor', 'lote-107', 'concluido', 1, 1, 0, 0, 0, 0, '');
        """)
    leg.close()

    # Abre duas vezes para comprovar idempotência da migração
    for _ in range(2):
        banco = Banco(caminho)
        tabelas = {r["name"] for r in banco.con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"pedidos_erp", "pre_cadastros_erp", "notas_fiscais_erp", "titulos_erp", "cursores_recebimento"} <= tabelas
        cols_hist = {r["name"] for r in banco.con.execute("PRAGMA table_info(historico)")}
        assert {"operacao", "recurso_rest", "http_status"} <= cols_hist
        assert banco.linhas("vendedor")[0]["external_id"] == "V-107"
        assert banco.historico()[0]["lote_id"] == "lote-107"
        assert banco.historico()[0]["operacao"] == "lote"
        banco.con.close()


def test_resumo_seguro_remove_campos_sensiveis_recursivamente(tmp_path):
    from simulador.banco import _resumo_seguro

    item = {
        "id": "pre-rec-1",
        "razao_social": "Oficina Recursiva",
        "documento": "11122233344",
        "cliente": {
            "nome": "João",
            "CPF": "99988877766",
            "contato": {"Email": "joao@exemplo.invalid", "telefone": "92999990000", "cidade": "Manaus"},
        },
        "contatos": [
            {"nome": "Maria", "celular": "92988887777", "cargo": "Compras"},
            {"authorization": "Bearer segredo", "chave_api": "mk_live_oculto", "ok": True},
        ],
    }
    resumo = _resumo_seguro(item)
    for proibido in ("11122233344", "99988877766", "joao@exemplo.invalid", "92999990000", "92988887777", "Bearer segredo", "mk_live_oculto"):
        assert proibido not in resumo
    dados = json.loads(resumo)
    assert dados["cliente"]["contato"] == {"cidade": "Manaus"}
    assert dados["contatos"] == [{"nome": "Maria", "cargo": "Compras"}, {"ok": True}]

    caminho = tmp_path / "recursivo.sqlite3"
    banco = Banco(caminho)
    banco.gravar_recebidos("pre_cadastros_erp", [item])
    banco.con.close()
    bruto = caminho.read_bytes()
    for proibido in (b"99988877766", b"joao@exemplo.invalid", b"92988887777", b"mk_live_oculto"):
        assert proibido not in bruto


def test_esperar_usa_prefixo_do_cliente_em_erro_403_legado(monkeypatch):
    from simulador import config
    from simulador.api import ClienteApi, VERSAO_SIMULADOR

    assert VERSAO_SIMULADOR == "1.0.27"
    assert not hasattr(ClienteApi, "testar_conexao_e_permissoes")
    assert not hasattr(ClienteApi, "listar_unidades_produto")

    def handler(metodo, caminho, _corpo, _idem, _extras):
        if metodo == "GET" and caminho.startswith("/lotes/lote-leg-403"):
            return Resposta(403, {"codigo": "ESCOPO_INSUFICIENTE", "detalhes": {"escopo_requerido": "vendedores:lote"}})
        return Resposta(200, {})

    cli, _ = ClienteRestGravador.criar(monkeypatch, handler, modo_api=config.MODO_ENTRADA_LEGADO)
    erros_403 = []
    sinc = Sincronizador(Banco(":memory:"), cli, aviso=lambda _m: None, ao_erro_403=erros_403.append, espera_lote_s=0)
    res = sinc._esperar("lote-leg-403", "vendedor")
    assert res["status"] == "consulta_recusada"
    assert res["http_status"] == 403
    assert len(erros_403) == 1
    assert erros_403[0].endpoint == "GET /v1/entrada/lotes/lote-leg-403"
    assert not hasattr(sinc, "_ultimo_cursor_enviado")


def test_catalogo_86_endpoints_completo_e_exemplos_validos():
    from simulador import endpoints as ep

    assert len(ep.CATALOGO_ENDPOINTS_REST) == 86
    assert len(ep.ENDPOINTS_POR_ID) == 86
    assert len({e.caminho_completo for e in ep.CATALOGO_ENDPOINTS_REST}) == 44
    assert sum(1 for e in ep.CATALOGO_ENDPOINTS_REST if e.eh_leitura) == 31
    assert all(e.metodo == "GET" and e.somente_leitura for e in ep.CATALOGO_ENDPOINTS_REST if e.recurso == "notas-fiscais")
    # Novos endpoints do Macuxi ERP v0.3.58
    spec_ret = ep.buscar_endpoint("POST", "/v1/pedidos/{id}/retorno")
    assert spec_ret.escopo == "pedidos:escrever" and spec_ret.idempotencia == "opcional" and spec_ret.tem_corpo is True
    spec_imp = ep.buscar_endpoint("POST", "/v1/pedidos/simular-impostos")
    assert spec_imp.escopo == "pedidos:ler" and spec_imp.idempotencia == "nenhuma" and spec_imp.tem_corpo is True
    # Endpoints aposentados na Frente B e ADR 0035 removidos do catálogo
    assert not any(e.caminho.startswith("/enderecos") for e in ep.CATALOGO_ENDPOINTS_REST)
    assert not any("/unidades" in e.caminho for e in ep.CATALOGO_ENDPOINTS_REST)
    assert not any(e.caminho.startswith("/catalogo") for e in ep.CATALOGO_ENDPOINTS_REST)

    banco = Banco(":memory:")
    banco.importar_pasta(RAIZ / "mockup-data")
    for spec in ep.CATALOGO_ENDPOINTS_REST:
        params, query, corpo = ep.gerar_exemplo_endpoint(spec, banco=banco, sufixo_sim="TST01")
        caminho_res = ep.montar_caminho_endpoint(spec, params=params, query=query)
        assert "{" not in caminho_res and "}" not in caminho_res
        if spec.tem_corpo:
            assert isinstance(corpo, dict), spec.id
            json.dumps(corpo, ensure_ascii=False)
        else:
            assert corpo is None, spec.id


def test_simulador_endpoints_leitura_31_e_ciclo_completo_86(tmp_path, monkeypatch):
    from simulador import endpoints as ep
    from simulador.api import SimuladorEndpoints

    chave_secreta = "mk_live_SEGREDO_BATERIA_86_NAO_VAZAR"
    xml_exemplo = '<?xml version="1.0" encoding="UTF-8"?><nfeProc><NFe/></nfeProc>'
    pdf_exemplo = b"%PDF-1.4\n%DANFE SIMULADO\n%%EOF"

    def handler(metodo, caminho, corpo, idem, extras):
        if metodo == "GET" and caminho == "/openapi.json":
            return Resposta(200, {"openapi": "3.1.0", "paths": {}}, {"Content-Type": "application/json"}, latencia_ms=12)
        if metodo == "GET" and caminho.endswith("/xml"):
            return Resposta(200, None, {"Content-Type": "application/xml", "X-Request-Id": "req_xml_1"}, texto=xml_exemplo, conteudo_bytes=xml_exemplo.encode("utf-8"), content_type="application/xml", latencia_ms=25)
        if metodo == "GET" and caminho.endswith("/danfe"):
            return Resposta(200, None, {"Content-Type": "application/pdf", "X-Request-Id": "req_pdf_1"}, texto="", conteudo_bytes=pdf_exemplo, content_type="application/pdf", latencia_ms=40)
        if metodo == "POST" and caminho.endswith("/confirmar-inativacao"):
            assert (extras or {}).get("X-Macuxi-Confirmar-Inativacao")
            return Resposta(412, {"codigo": "PRECONDICAO_NAO_ATENDIDA", "mensagem": "Sem token de trava 30%", "request_id": "req_412"})
        if metodo == "POST" and "/lotes" in caminho:
            assert idem
            return Resposta(202, {"lote_id": "00000000-0000-4000-8000-000000009999", "status": "recebido"})
        if metodo == "POST" and caminho == "/titulos":
            return Resposta(403, {"codigo": "ESCOPO_INSUFICIENTE", "detalhes": {"escopo_requerido": "titulos:escrever"}, "request_id": "req_tit_403"})
        if metodo == "POST" and caminho == "/pedidos/simular-impostos":
            return Resposta(200, {"subtotal_cents": 9980, "icms_st_cents": 1681, "ipi_cents": 299, "desconto_suframa_cents": 699, "total_com_impostos_cents": 11261, "itens": []})
        if metodo == "POST":
            return Resposta(201, {"id": "00000000-0000-4000-8000-000000001234", "external_id": (corpo or {}).get("external_id", "SIM")})
        if metodo == "GET" and "?" in caminho:
            return Resposta(200, {"itens": [{"id": "00000000-0000-4000-8000-000000005555", "external_id": "EXT-MOCK-1"}], "tem_mais": False})
        return Resposta(200, {"id": "00000000-0000-4000-8000-000000005555", "ok": True})

    cli, calls = ClienteRestGravador.criar(monkeypatch, handler, chave=chave_secreta)
    caminho_db = tmp_path / "bateria86.sqlite3"
    banco = Banco(caminho_db)
    erros_403 = []
    sim = SimuladorEndpoints(banco, cli, ao_erro_403=erros_403.append)

    # Bateria de leitura (31 GETs)
    res_get = sim.simular_todos(somente_leitura=True)
    assert res_get["total"] == 31 and res_get["esperado"] == 31
    assert res_get["sucesso_2xx"] == 31 and res_get["erros"] == 0

    # O POST de título foi recusado. O GET pode consultar o título listado,
    # mas a bateria não pode editá-lo, baixá-lo ou cancelá-lo.
    res_full = sim.simular_todos(somente_leitura=False)
    assert res_full["total"] == 83 and res_full["esperado"] == 86
    assert res_full["nao_aplicavel"] == 3
    assert set(res_full["nao_aplicaveis"]) == {
        "PATCH /v1/titulos/{id}", "POST /v1/titulos/{id}/baixas", "DELETE /v1/titulos/{id}",
    }
    assert len({r.spec.id for r in res_full["resultados"]} | set(res_full["nao_aplicaveis"])) == 86
    assert not any(c["metodo"] != "GET" and c["caminho"].startswith("/titulos/") for c in calls)
    assert res_full["sucesso_2xx"] == 81
    assert res_full["bloqueado_403"] == 1
    assert res_full["pre_condicao"] == 1
    assert res_full["erros"] == 0
    assert len(erros_403) == 1 and erros_403[0].escopo_requerido == "titulos:escrever"

    # Confere XML e PDF na bateria
    res_xml = next(r for r in res_full["resultados"] if r.spec.id == "GET /v1/notas-fiscais/{id}/xml")
    res_pdf = next(r for r in res_full["resultados"] if r.spec.id == "GET /v1/notas-fiscais/{id}/danfe")
    assert res_xml.ok and "<nfeProc>" in res_xml.resposta.texto
    assert res_pdf.ok and res_pdf.resposta.conteudo_bytes.startswith(b"%PDF-1.4")

    # Histórico filtra simulações e nunca grava a chave
    hist_sim = banco.historico(limite=300, operacao="simulacao")
    assert len(hist_sim) == 117  # 31 + 86
    banco.con.close()
    assert chave_secreta.encode() not in caminho_db.read_bytes()

    # RN-INF-19: bloqueia tentativa forçada de escrita em notas-fiscais
    spec_invalida = ep.EspecificacaoEndpoint("POST", "/notas-fiscais", "notas-fiscais", "notas-fiscais:escrever", "faturamento", "Proibido")
    with pytest.raises(ValueError, match="RN-INF-19"):
        SimuladorEndpoints(Banco(":memory:"), cli).executar(spec_invalida)


def test_cliente_api_metodos_novos_e_decodificacao_xml_pdf(monkeypatch):
    from simulador.api import ClienteApi

    cli_dec = ClienteApi("https://erp.exemplo.invalid", "bancocliente", "chave-ficticia")
    r_xml = cli_dec._interpretar_resposta(200, b"<nfeProc/>", {"Content-Type": "application/xml; charset=utf-8"}, 15)
    assert r_xml.content_type == "application/xml" and r_xml.texto == "<nfeProc/>" and r_xml.json is None
    r_pdf = cli_dec._interpretar_resposta(200, b"%PDF-1.4\x00\xff", {"Content-Type": "application/pdf"}, 20)
    assert r_pdf.content_type == "application/pdf" and r_pdf.conteudo_bytes.startswith(b"%PDF-1.4") and r_pdf.json is None

    def handler(metodo, caminho, corpo, idem, extras):
        return Resposta(200, {"metodo": metodo, "caminho": caminho, "idem": bool(idem), "extras": extras or {}})

    cli, calls = ClienteRestGravador.criar(monkeypatch, handler)
    assert cli.openapi().json["caminho"] == "/openapi.json"
    assert cli.obter_unitario("produto", "PRO/1").json["caminho"] == "/produtos/ext:PRO%2F1"
    assert cli.criar_pedido({"origem": "bko"}).json["idem"] is True
    assert cli.obter_pedido("ped-1").json["caminho"] == "/pedidos/ped-1"
    assert cli.inativar_pedido("ped-1").json["caminho"] == "/pedidos/ped-1"
    assert cli.obter_retorno_pedido("ped-1").json["caminho"] == "/pedidos/ped-1/retorno"
    assert cli.registrar_retorno_pedido("ped-1", {"posicao_operacional": "em_separacao"}).json["caminho"] == "/pedidos/ped-1/retorno"
    assert cli.simular_impostos_pedido({"itens": [{"valor_unitario_cents": 1000}]}).json["caminho"] == "/pedidos/simular-impostos"
    assert cli.criar_pre_cadastro({"razao_social": "Oficina"}).json["idem"] is True
    assert cli.obter_pre_cadastro("pre-1").json["caminho"] == "/pre-cadastros/pre-1"
    assert cli.atualizar_pre_cadastro("pre-1", {"status": "recusado", "motivo": "Teste"}).json["caminho"] == "/pre-cadastros/pre-1"
    assert cli.inativar_pre_cadastro("pre-1").json["caminho"] == "/pre-cadastros/pre-1"
    nf_filtros = cli.listar_notas_fiscais(incluir_itens=True, dias=90, emitida_desde="2026-09-01").json["caminho"]
    assert "incluir_itens=true" in nf_filtros and "dias=90" in nf_filtros and "emitida_desde=2026-09-01" in nf_filtros
    assert cli.obter_nota_fiscal("nf-1").json["caminho"] == "/notas-fiscais/nf-1"
    assert cli.listar_eventos_nota_fiscal("nf-1").json["caminho"] == "/notas-fiscais/nf-1/eventos"
    assert cli.baixar_xml_nota_fiscal("nf-1").json["extras"]["Accept"] == "application/xml"
    assert cli.baixar_danfe_nota_fiscal("nf-1").json["extras"]["Accept"] == "application/pdf"
    assert cli.criar_titulo({"nota_id": "nf-1", "valor_cents": 100, "vencimento": "2026-12-30"}).json["idem"] is True
    assert cli.obter_titulo("tit-1").json["caminho"] == "/titulos/tit-1"
    assert cli.atualizar_titulo("tit-1", {"vencimento": "2027-01-10"}).json["caminho"] == "/titulos/tit-1"
    assert cli.inativar_titulo("tit-1").json["caminho"] == "/titulos/tit-1"
    assert cli.registrar_baixa_titulo("tit-1", {"valor_cents": 100}).json["idem"] is True
    assert len(calls) == 22


def test_delete_e_get_nao_enviam_content_type_application_json(monkeypatch):
    """Regressão Fastify FST_ERR_CTP_EMPTY_JSON_BODY: DELETE/GET sem corpo não podem enviar Content-Type."""
    import urllib.request
    from simulador.api import ClienteApi

    requisicoes = []

    class _RespFake:
        status = 200
        headers = {"Content-Type": "application/json"}

        def read(self):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None):
        requisicoes.append((req.get_method(), req.full_url, req.data, dict(req.header_items())))
        return _RespFake()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    cli = ClienteApi("https://erp.exemplo.invalid", "bancocliente", "chave-ficticia")

    cli.inativar_unitario("vendedor", "SIM-VEN-01")
    cli.inativar_pre_cadastro("00000000-0000-4000-8000-000000000501")
    cli.obter_unitario("filial", "SIM-FIL-01")
    cli.confirmar_inativacao("00000000-0000-4000-8000-000000000701", "tok-abc")
    cli.criar_unitario("vendedor", {"external_id": "V1", "ativo": True, "nome": "Ana"})

    assert len(requisicoes) == 5
    # DELETE e GET: corpo None e sem cabeçalho Content-Type
    for metodo, _url, data, headers in requisicoes[:3]:
        assert metodo in ("DELETE", "GET")
        assert data is None
        assert not any(h.lower() == "content-type" for h in headers), (metodo, headers)
    # POST com corpo {} ou dict: envia Content-Type: application/json
    for metodo, _url, data, headers in requisicoes[3:]:
        assert metodo == "POST"
        assert data is not None
        assert any(h.lower() == "content-type" and v == "application/json" for h, v in headers.items())


def test_payloads_rest_conformes_ao_contrato_real_do_erp():
    """Valida campo a campo os payloads de exemplo conforme o contrato REST v1 do ERP (incluindo Frente B v1.0.12)."""
    from simulador import endpoints as ep

    # 1. Filial: endereço completo obrigatório (logradouro, numero, bairro, cidade, uf, cep) + CNPJ válido determinístico/único
    _, _, fil_a = ep.gerar_exemplo_endpoint(ep.buscar_endpoint("POST", "/v1/filiais"), sufixo_sim="AAA111")
    _, _, fil_a2 = ep.gerar_exemplo_endpoint(ep.buscar_endpoint("PUT", "/v1/filiais/{id}"), sufixo_sim="AAA111")
    _, _, fil_b = ep.gerar_exemplo_endpoint(ep.buscar_endpoint("POST", "/v1/filiais"), sufixo_sim="BBB222")
    for campo in ("external_id", "codigo", "nome", "cnpj", "crt", "regime_pis_cofins", "logradouro", "numero", "bairro", "cidade", "uf", "cep"):
        assert fil_a.get(campo), f"filial sem {campo}"
    assert k.cnpj_valido(fil_a["cnpj"]) and k.cnpj_valido(fil_b["cnpj"])
    assert fil_a["cnpj"] == fil_a2["cnpj"]  # determinístico na mesma rodada (POST e PUT batem)
    assert fil_a["cnpj"] != fil_b["cnpj"]  # sem conflito 409 entre rodadas diferentes

    # 2. Produto (RN-CAD-04 + RN-CAD-24): NCM/CEST válidos + Caixa Master embutida
    _, _, prod = ep.gerar_exemplo_endpoint(ep.buscar_endpoint("POST", "/v1/produtos"), sufixo_sim="AAA111")
    assert prod["ncm"] == "84212300"
    assert prod["cest"] == "0103700"
    assert prod["unidade"] == "UN"
    assert prod["caixa_master_unidade"] == "CX"
    assert prod["caixa_master_quantidade"] == 12
    assert prod["caixa_master_ean"] == "7891234567895"

    # 2b. Preço (RN-CAD-24): campo obrigatório `unidade`
    _, _, prc = ep.gerar_exemplo_endpoint(ep.buscar_endpoint("POST", "/v1/precos"), sufixo_sim="AAA111")
    assert prc["unidade"] == "UN"

    # 3. Cliente (RN-CAD-03): 3 endereços IBGE completos (principal, cobranca, entrega) + CPF válido único por rodada
    _, _, cli_a = ep.gerar_exemplo_endpoint(ep.buscar_endpoint("POST", "/v1/clientes"), sufixo_sim="AAA111")
    _, _, cli_b = ep.gerar_exemplo_endpoint(ep.buscar_endpoint("POST", "/v1/clientes"), sufixo_sim="BBB222")
    assert k.cpf_valido(cli_a["documento"]) and k.cpf_valido(cli_b["documento"])
    assert cli_a["documento"] != cli_b["documento"]
    for chave_end in ("endereco_principal", "endereco_cobranca", "endereco_entrega"):
        end = cli_a[chave_end]
        for campo in ("codigo_uf", "uf", "codigo_municipio", "municipio", "bairro", "cep", "logradouro", "numero"):
            assert end.get(campo), f"cliente.{chave_end} sem {campo}"
        assert end["codigo_uf"] == "13" and end["uf"] == "AM" and end["codigo_municipio"] == "1302603"

    # 4. Pedido (RN-CAD-17): quantidade em Qtd4 (× 10^4 = 20000 para 2 UN) + condição e tabela do contexto
    ctx_ped = {
        "filial_id": "11111111-1111-4111-8111-111111111111",
        "cliente_id": "22222222-2222-4222-8222-222222222222",
        "produto_id": "33333333-3333-4333-8333-333333333333",
        "prazo_pagamento_id": "44444444-4444-4444-8444-444444444444",
        "tabela_preco_id": "55555555-5555-4555-8555-555555555555",
    }
    _, _, ped = ep.gerar_exemplo_endpoint(ep.buscar_endpoint("POST", "/v1/pedidos"), sufixo_sim="AAA111", contexto=ctx_ped)
    assert ped["itens"][0]["quantidade"] == 20000
    assert ped["itens"][0]["quantidade"] % 10_000 == 0
    assert ped["condicao_pagamento_id"] == ctx_ped["prazo_pagamento_id"]
    assert ped["tabela_preco_id"] == ctx_ped["tabela_preco_id"]

    # 5. PATCH pedido em_analise aprova para destravar POST /cancelar subsequente
    _, _, ped_patch_analise = ep.gerar_exemplo_endpoint(
        ep.buscar_endpoint("PATCH", "/v1/pedidos/{id}"), sufixo_sim="AAA111", contexto={"pedido_id": "p1", "pedido_status": "em_analise"}
    )
    assert ped_patch_analise["status"] == "aprovado" and ped_patch_analise.get("justificativa")

    # 6. PATCH estoque mantém saldo inteiro (RN-CAD-17 para UN)
    _, _, est_patch = ep.gerar_exemplo_endpoint(ep.buscar_endpoint("PATCH", "/v1/estoque/{id}"), sufixo_sim="AAA111")
    assert isinstance(est_patch["saldo"], int)


def test_bateria_86_encadeia_contexto_criado_no_erp_sem_vazar_ids_locais(monkeypatch):
    """Com mockup-data carregado no SQLite (THA-*), a bateria completa deve encadear os SIM-* criados no ERP."""
    from simulador.api import SimuladorEndpoints

    banco = Banco(":memory:")
    banco.importar_pasta(RAIZ / "mockup-data")

    criados: dict[str, dict] = {}
    uuid_fil = "10000000-0000-4000-8000-000000000001"
    uuid_pra = "10000000-0000-4000-8000-000000000002"
    uuid_pro = "10000000-0000-4000-8000-000000000003"
    uuid_tab = "10000000-0000-4000-8000-000000000004"
    uuid_cli = "10000000-0000-4000-8000-000000000005"
    uuid_ped = "10000000-0000-4000-8000-000000000006"
    uuid_nf_aut = "10000000-0000-4000-8000-000000000007"
    uuid_tit = "10000000-0000-4000-8000-000000000008"
    uuid_lote = "10000000-0000-4000-8000-000000000009"

    def handler(metodo, caminho, corpo, idem, extras):
        assert not caminho.startswith("/enderecos"), f"Endpoint aposentado chamado: {caminho}"
        assert "/unidades" not in caminho, f"Endpoint aposentado chamado: {caminho}"
        assert not caminho.startswith("/catalogo"), f"Endpoint aposentado chamado: {caminho}"
        if metodo == "GET" and caminho == "/openapi.json":
            return Resposta(200, {"openapi": "3.1.0", "paths": {}})
        if metodo == "POST" and caminho == "/sinal":
            return Resposta(200, {"ok": True})
        if metodo == "POST" and caminho.endswith("/lotes"):
            return Resposta(202, {"lote_id": uuid_lote, "status": "recebido"})
        if metodo == "POST" and caminho == f"/lotes/{uuid_lote}/confirmar-inativacao":
            assert (extras or {}).get("X-Macuxi-Confirmar-Inativacao")
            return Resposta(412, {"codigo": "PRECONDICAO_FALHOU", "mensagem": "Lote não está aguardando confirmação"})
        if metodo == "POST" and caminho == "/filiais":
            assert len(corpo["external_id"]) <= 20
            criados["filial"] = corpo
            return Resposta(201, {"id": uuid_fil, "external_id": corpo["external_id"]})
        if metodo == "POST" and caminho == "/vendedores":
            assert len(corpo["external_id"]) <= 20
            assert corpo["filial_external_id"] == criados["filial"]["external_id"]
            criados["vendedor"] = corpo
            return Resposta(201, {"id": "10000000-0000-4000-8000-000000000010", "external_id": corpo["external_id"]})
        if metodo == "POST" and caminho == "/formas-pagamento":
            criados["forma"] = corpo
            return Resposta(201, {"id": "10000000-0000-4000-8000-000000000011", "external_id": corpo["external_id"]})
        if metodo == "POST" and caminho == "/prazos-pagamento":
            assert corpo["forma_external_id"] == criados["forma"]["external_id"]
            criados["prazo"] = corpo
            return Resposta(201, {"id": uuid_pra, "external_id": corpo["external_id"]})
        if metodo == "POST" and caminho == "/produtos":
            assert corpo["ncm"] == "84212300" and corpo["cest"] == "0103700"
            assert corpo["caixa_master_unidade"] == "CX" and corpo["caixa_master_quantidade"] == 12
            assert corpo["arvore_catalogo"] == ["PEÇAS", "FILTRAÇÃO", "FILTROS DE ÓLEO", "LEVE"]
            criados["produto"] = corpo
            return Resposta(201, {"id": uuid_pro, "external_id": corpo["external_id"]})
        if metodo == "POST" and caminho == "/precos":
            assert corpo["filial_external_id"] == criados["filial"]["external_id"]
            assert corpo["produto_external_id"] == criados["produto"]["external_id"]
            assert corpo["unidade"] == "UN"
            criados["preco"] = corpo
            return Resposta(201, {"id": "10000000-0000-4000-8000-000000000013", "external_id": corpo["external_id"], "tabela_preco_id": uuid_tab})
        if metodo == "POST" and caminho == "/estoque":
            assert corpo["filial_external_id"] == criados["filial"]["external_id"]
            assert corpo["produto_external_id"] == criados["produto"]["external_id"]
            return Resposta(201, {"id": "10000000-0000-4000-8000-000000000014", "external_id": corpo["external_id"]})
        if metodo == "POST" and caminho == "/clientes":
            assert corpo["filial_external_id"] == criados["filial"]["external_id"]
            assert corpo["vendedor_external_id"] == criados["vendedor"]["external_id"]
            assert corpo["endereco_principal"]["codigo_uf"] == "13"
            assert corpo["endereco_principal"]["codigo_municipio"] == "1302603"
            assert corpo["endereco_cobranca"]["codigo_municipio"] == "1302603"
            assert corpo["endereco_entrega"]["codigo_municipio"] == "1302603"
            criados["cliente"] = corpo
            return Resposta(201, {"id": uuid_cli, "external_id": corpo["external_id"]})
        if metodo == "POST" and caminho == "/pedidos/simular-impostos":
            assert corpo["filial_id"] == uuid_fil
            assert corpo["cliente_id"] == uuid_cli
            assert corpo["itens"][0]["produto_id"] == uuid_pro
            assert corpo["itens"][0]["quantidade_escala4"] == 20000
            return Resposta(200, {"subtotal_cents": 9980, "icms_st_cents": 1681, "ipi_cents": 299, "desconto_suframa_cents": 699, "total_com_impostos_cents": 11261, "itens": []})
        if metodo == "POST" and caminho == "/pedidos":
            assert corpo["filial_id"] == uuid_fil
            assert corpo["cliente_id"] == uuid_cli
            assert corpo["condicao_pagamento_id"] == uuid_pra
            assert corpo["tabela_preco_id"] == uuid_tab
            assert corpo["itens"][0]["produto_id"] == uuid_pro
            assert corpo["itens"][0]["quantidade"] == 20000
            return Resposta(201, {"id": uuid_ped, "external_id": corpo["external_id"], "status": "em_analise"})
        if metodo == "POST" and caminho == f"/pedidos/{uuid_ped}/retorno":
            assert corpo["posicao_operacional"] == "em_separacao"
            assert corpo["itens_cortados"][0]["produto_external_id"] == criados["produto"]["external_id"]
            return Resposta(200, {"id": uuid_ped, "posicao_operacional": "em_separacao", "criticas": corpo["criticas"], "itens_cortados": corpo["itens_cortados"]})
        if metodo == "PATCH" and caminho == f"/pedidos/{uuid_ped}":
            assert corpo["status"] == "aprovado"
            return Resposta(200, {"id": uuid_ped, "status": "aprovado"})
        if metodo == "POST" and caminho == "/pre-cadastros":
            assert corpo["filial_external_id"] == criados["filial"]["external_id"]
            assert corpo["vendedor_external_id"] == criados["vendedor"]["external_id"]
            return Resposta(201, {"id": "10000000-0000-4000-8000-000000000016", "external_id": corpo["external_id"]})
        if metodo == "GET" and caminho.startswith("/notas-fiscais?"):
            return Resposta(200, {"itens": [
                {"id": "10000000-0000-4000-8000-000000000099", "status": "cancelada"},
                {"id": uuid_nf_aut, "status": "autorizada"},
            ]})
        if metodo == "GET" and caminho.startswith("/titulos?"):
            return Resposta(200, {"itens": [{"id": "10000000-0000-4000-8000-000000000098", "nota_id": uuid_nf_aut, "parcela": 1}]})
        if metodo == "POST" and caminho == "/titulos":
            assert corpo["nota_id"] == uuid_nf_aut
            assert corpo["parcela"] == 2 and corpo["total_parcelas"] == 2
            return Resposta(201, {"id": uuid_tit, "external_id": corpo["external_id"]})
        if metodo == "GET" and caminho.endswith("/xml"):
            return Resposta(200, None, {"Content-Type": "application/xml"}, texto="<nfeProc/>", content_type="application/xml")
        if metodo == "GET" and caminho.endswith("/danfe"):
            return Resposta(200, None, {"Content-Type": "application/pdf"}, conteudo_bytes=b"%PDF-1.4", content_type="application/pdf")
        if metodo == "GET" and "?" in caminho:
            return Resposta(200, {"itens": [{"id": "99999999-0000-4000-8000-000000000000", "external_id": "NAO-SOBRESCREVER"}]})
        return Resposta(200, {"id": "10000000-0000-4000-8000-000000000020", "ok": True})

    cli, _ = ClienteRestGravador.criar(monkeypatch, handler)
    res = SimuladorEndpoints(banco, cli).simular_todos(somente_leitura=False)
    assert res["total"] == 86
    assert res["sucesso_2xx"] == 85
    assert res["pre_condicao"] == 1
    assert res["erros"] == 0


def test_filtro_historico_por_data_local_e_fuso_manaus():
    from datetime import date, timedelta, timezone
    from simulador.banco import Banco, parsear_data_filtro

    tz_manaus = timezone(timedelta(hours=-4))
    assert parsear_data_filtro("") is None
    assert parsear_data_filtro("  ") is None
    assert parsear_data_filtro("05/12/2026") == date(2026, 12, 5)
    with pytest.raises(ValueError, match="DD/MM/AAAA"):
        parsear_data_filtro("2026-12-05")
    with pytest.raises(ValueError, match="DD/MM/AAAA"):
        parsear_data_filtro("31/02/2026")

    banco = Banco(":memory:")
    # Em Manaus (UTC-4):
    # - 2026-12-05T02:00:00.000Z == 04/12/2026 22:00:00 (dia 04)
    # - 2026-12-05T19:23:00.000Z == 05/12/2026 15:23:00 (dia 05)
    # - 2026-12-06T01:30:00.000Z == 05/12/2026 21:30:00 (ainda dia 05 em Manaus!)
    # - 2026-12-06T14:00:00.000Z == 06/12/2026 10:00:00 (dia 06)
    registros = [
        ("2026-12-05T02:00:00.000Z", "filiais", "lote-dia04", "ok", 200),
        ("2026-12-05T19:23:00.000Z", "prazos-pagamento", "lote-dia05-a", "rn-cad-15", 422),
        ("2026-12-06T01:30:00.000Z", "pedidos", "lote-dia05-b", "ok", 201),
        ("2026-12-06T14:00:00.000Z", "titulos", "lote-dia06", "ok", 200),
    ]
    with banco.con:
        for em, cad, lid, st, http_st in registros:
            banco.con.execute(
                """INSERT INTO historico
                   (em, cadastro, lote_id, status, recebidas, novas, atualizadas, inalteradas, obsoletas, com_erro, detalhe, operacao, recurso_rest, http_status)
                   VALUES (?, ?, ?, ?, 1, 0, 0, 0, 0, ?, '', 'simulacao_post', ?, ?)""",
                (em, cad, lid, st, 1 if http_st >= 400 else 0, f"POST /v1/{cad}", http_st),
            )

    dia05 = banco.historico(data_de="05/12/2026", data_ate="05/12/2026", tz=tz_manaus)
    assert [r["lote_id"] for r in dia05] == ["lote-dia05-b", "lote-dia05-a"]

    so_de = banco.historico(data_de="05/12/2026", tz=tz_manaus)
    assert [r["lote_id"] for r in so_de] == ["lote-dia06", "lote-dia05-b", "lote-dia05-a"]

    so_ate = banco.historico(data_ate="04/12/2026", tz=tz_manaus)
    assert [r["lote_id"] for r in so_ate] == ["lote-dia04"]

    invertido = banco.historico(data_de="06/12/2026", data_ate="05/12/2026", tz=tz_manaus)
    assert invertido == []


def test_formatar_historico_txt_e_seguranca_sem_segredos():
    from datetime import timedelta, timezone
    from simulador.api import VERSAO_SIMULADOR
    from simulador.banco import Banco, formatar_historico_txt

    assert VERSAO_SIMULADOR == "1.0.27"
    tz_manaus = timezone(timedelta(hours=-4))
    banco = Banco(":memory:")
    segredo_custom = "SEGREDO_EXTERNO_NAO_VAZAR_999"
    banco.registrar_operacao_rest(
        cadastro="prazos-pagamento",
        operacao="simulacao_post",
        recurso_rest="POST /v1/prazos-pagamento",
        status="rn-cad-15",
        http_status=422,
        lote_id="req-erro-1",
        recebidas=1,
        novas=0,
        atualizadas=0,
        com_erro=1,
        detalhe=(
            "Erro RN-CAD-15 com vazamento simulado mk_live_SEGREDO_TOTAL_123456 "
            "Bearer abcdef1234567890 Authorization: super_secret_header "
            f"X-Macuxi-Confirmar-Inativacao: tok_secret_888 {segredo_custom}"
        ),
        erros=[
            {
                "external_id": "SIM-PRA-01",
                "campo": "parcelas_dias",
                "codigo": "RN-CAD-15",
                "mensagem": "Forma à vista aceita somente 0 (mk_test_OUTRO_SEGREDO_98765)",
            }
        ],
    )
    banco.registrar_operacao_rest(
        cadastro="lotes",
        operacao="simulacao_post",
        recurso_rest="POST /v1/lotes/abc/confirmar-inativacao",
        status="pre_condicao (trava 30%)",
        http_status=412,
        lote_id="req-pre-1",
        recebidas=1,
        com_erro=0,
        detalhe="Pré-condição esperada (RN-INF-22).",
    )
    itens = banco.historico(limite=10)
    txt = formatar_historico_txt(
        itens,
        versao_simulador=VERSAO_SIMULADOR,
        filtro_operacao="Simulação endpoint",
        filtro_data_de="05/12/2026",
        filtro_data_ate="05/12/2026",
        filtro_busca="",
        obter_erros_linha=banco.erros,
        gerado_em="05/12/2026 15:30:00",
        chaves_sensiveis=[segredo_custom],
        tz=tz_manaus,
    )

    assert f"Versão do simulador : {VERSAO_SIMULADOR}" in txt
    assert "Filtro data         : De 05/12/2026 até 05/12/2026" in txt
    assert "Total de registros  : 2" in txt
    assert "Total com erro      : 1" in txt  # pre_condicao não conta como erro
    assert "POST /v1/prazos-pagamento" in txt
    assert "SIM-PRA-01 | parcelas_dias | RN-CAD-15" in txt
    # Regra 1: nenhum segredo pode aparecer no TXT exportado
    assert "SEGREDO_TOTAL_123456" not in txt
    assert "OUTRO_SEGREDO_98765" not in txt
    assert "abcdef1234567890" not in txt
    assert "super_secret_header" not in txt
    assert "tok_secret_888" not in txt
    assert segredo_custom not in txt
    assert "mk_live_••••••••" in txt


def test_v1_0_11_prazos_rn_cad_15_pedidos_filial_emissora_e_precondicoes(monkeypatch):
    from simulador import endpoints as ep
    from simulador.api import SimuladorEndpoints
    from simulador.banco import Banco

    banco = Banco(":memory:")
    # Semeia NF-e cancelada e NF-e autorizada no banco local: deve preferir a autorizada
    banco.gravar_recebidos("notas_fiscais_erp", [
        {"id": "20000000-0000-4000-8000-000000000001", "status": "cancelada", "updated_at": "2026-12-05T12:00:00.000Z"},
        {"id": "20000000-0000-4000-8000-000000000002", "status": "autorizada", "updated_at": "2026-12-05T11:00:00.000Z"},
    ])
    _, _, corpo_tit = ep.gerar_exemplo_endpoint(ep.buscar_endpoint("POST", "/v1/titulos"), banco=banco, sufixo_sim="AAA111")
    assert corpo_tit["nota_id"] == "20000000-0000-4000-8000-000000000002"

    # RN-CAD-15: prazo simulado usa parcelas_dias == "0" compatível com PIX à vista
    _, _, corpo_prazo = ep.gerar_exemplo_endpoint(
        ep.buscar_endpoint("POST", "/v1/prazos-pagamento"),
        banco=None,
        sufixo_sim="BBB222",
        contexto={"forma_pagamento_external_id": "SIM-FOR-BBB222"},
    )
    assert corpo_prazo["parcelas_dias"] == "0"

    # RN-PED-03: se pedido em análise tem pendência bloqueante, PATCH envia apenas observacao (não tenta aprovar)
    _, _, patch_bloq = ep.gerar_exemplo_endpoint(
        ep.buscar_endpoint("PATCH", "/v1/pedidos/{id}"),
        banco=None,
        sufixo_sim="CCC333",
        contexto={"pedido_id": "ped-1", "pedido_status": "em_analise", "pedido_tem_bloqueante": "1"},
    )
    assert "status" not in patch_bloq and "observacao" in patch_bloq

    # Bateria real simulada: filial simulada (emissora=False) + filial matriz (emissora=True),
    # sem NF-e acessível (notas-fiscais 403 e titulos vazio), lote delta devolvendo 412 em confirmar-inativacao.
    banco_bat = Banco(":memory:")
    uuid_fil_sim = "11000000-0000-4000-8000-000000000001"
    uuid_fil_emissora = "11000000-0000-4000-8000-000000000099"
    uuid_ped = "11000000-0000-4000-8000-000000000006"
    uuid_lote = "11000000-0000-4000-8000-000000000009"
    status_pedido = {"atual": "em_analise"}

    def handler(metodo, caminho, corpo, idem, extras):
        if metodo == "POST" and "/lotes" in caminho and not caminho.endswith("/confirmar-inativacao"):
            return Resposta(202, {"lote_id": uuid_lote, "status": "recebido"})
        if metodo == "POST" and caminho == f"/lotes/{uuid_lote}/confirmar-inativacao":
            return Resposta(412, {"codigo": "PRECONDICAO_FALHOU", "mensagem": "O lote não está aguardando confirmação de inativação."})
        if metodo == "POST" and caminho == "/filiais":
            return Resposta(201, {"id": uuid_fil_sim, "external_id": corpo["external_id"], "emissora": False, "ativo": True})
        if metodo == "GET" and caminho.startswith("/filiais?"):
            return Resposta(200, {"itens": [
                {"id": uuid_fil_emissora, "external_id": "FIL-MATRIZ", "emissora": True, "ativo": True, "deleted_at": None},
                {"id": uuid_fil_sim, "external_id": "SIM-FIL", "emissora": False, "ativo": True, "deleted_at": None},
            ]})
        if metodo == "POST" and caminho == "/prazos-pagamento":
            assert corpo["parcelas_dias"] == "0"
            return Resposta(201, {"id": "11000000-0000-4000-8000-000000000002", "external_id": corpo["external_id"]})
        if metodo == "POST" and caminho == "/pedidos/simular-impostos":
            return Resposta(200, {"subtotal_cents": 9980, "icms_st_cents": 1681, "ipi_cents": 299, "desconto_suframa_cents": 699, "total_com_impostos_cents": 11261, "itens": []})
        if metodo == "POST" and caminho == "/pedidos":
            # Deve usar a filial emissora ativa encontrada em GET /v1/filiais!
            assert corpo["filial_id"] == uuid_fil_emissora
            return Resposta(201, {
                "id": uuid_ped,
                "external_id": corpo["external_id"],
                "status": "em_analise",
                "pendencias": [{"codigo": "preco_sem_tabela", "bloqueante": False}],
            })
        if metodo == "POST" and caminho == f"/pedidos/{uuid_ped}/retorno":
            assert status_pedido["atual"] == "em_analise"
            return Resposta(200, {"id": uuid_ped, "posicao_operacional": corpo["posicao_operacional"]})
        if metodo == "PATCH" and caminho == f"/pedidos/{uuid_ped}":
            assert corpo["status"] == "aprovado" and corpo.get("justificativa")
            status_pedido["atual"] = "aprovado"
            return Resposta(200, {"id": uuid_ped, "status": "aprovado", "pendencias": []})
        if metodo == "POST" and caminho == f"/pedidos/{uuid_ped}/cancelar":
            assert status_pedido["atual"] == "aprovado"
            status_pedido["atual"] = "cancelado"
            return Resposta(200, {"id": uuid_ped, "status": "cancelado"})
        if metodo == "GET" and caminho.startswith("/notas-fiscais"):
            return Resposta(403, {"codigo": "ESCOPO_INSUFICIENTE", "detalhes": {"escopo_requerido": "notas-fiscais:ler"}})
        if metodo == "GET" and caminho.startswith("/titulos?"):
            return Resposta(200, {"itens": []})
        if caminho.startswith("/titulos"):
            return Resposta(404, {"codigo": "NAO_ENCONTRADO", "mensagem": "Nota fiscal não encontrada"})
        if metodo == "POST":
            return Resposta(201, {"id": "11000000-0000-4000-8000-000000000020", "external_id": (corpo or {}).get("external_id", "SIM")})
        if metodo == "GET" and "?" in caminho:
            return Resposta(200, {"itens": []})
        return Resposta(200, {"id": "11000000-0000-4000-8000-000000000020", "ok": True})

    cli, chamadas = ClienteRestGravador.criar(monkeypatch, handler)
    res = SimuladorEndpoints(banco_bat, cli).simular_todos(somente_leitura=False)
    assert res["total"] == 82 and res["esperado"] == 86
    assert res["nao_aplicavel"] == 4
    assert all(not c["caminho"].startswith("/titulos/") for c in chamadas)
    assert res["erros"] == 0
    assert res["bloqueado_403"] == 5  # 5 GETs de notas-fiscais
    assert res["pre_condicao"] == 2   # 1 confirmar-inativacao (412) + 1 criação sem NF-e (404)
    assert res["sucesso_2xx"] == 75

    # Confere que pré-condições esperadas gravaram com_erro=0 e status explicativo no Histórico
    hist = banco_bat.historico(limite=200)
    h_conf = next(h for h in hist if "confirmar-inativacao" in (h.get("recurso_rest") or ""))
    assert h_conf["status"] == "pre_condicao (trava 30%)" and h_conf["com_erro"] == 0
    h_tit = next(h for h in hist if h.get("recurso_rest") == "POST /v1/titulos")
    assert h_tit["status"] == "pre_condicao (sem NF-e)" and h_tit["com_erro"] == 0
    assert "RN-FAT-03" in h_tit["detalhe"]


def test_v1_0_12_tres_enderecos_ibge_caixa_master_e_precos_duas_unidades():
    """Frente B (PRs #1468, #1472, #1474): 3 endereços IBGE no cliente, Caixa Master no produto e preço por unidade (UN + CX)."""
    # 1. Cliente com 3 endereços IBGE (principal, cobrança, entrega) + validações de coerência IBGE
    cli_ok = {
        "external_id": "CLI-IBGE-1", "ativo": "1", "razao_social": "Autopeças IBGE Ltda",
        "filial_external_id": "F1", "limite_credito_cents": "100000", "documento": "19131243000197",
        "endereco_principal_codigo_uf": "13", "endereco_principal_uf": "AM",
        "endereco_principal_codigo_municipio": "1302603", "endereco_principal_municipio": "Manaus",
        "endereco_principal_bairro": "Flores", "endereco_principal_cep": "69058795",
        "endereco_principal_logradouro": "Av. Constantino Nery", "endereco_principal_numero": "500",
        "endereco_cobranca_codigo_uf": "13", "endereco_cobranca_uf": "AM",
        "endereco_cobranca_codigo_municipio": "1302603", "endereco_cobranca_municipio": "Manaus",
        "endereco_cobranca_bairro": "Centro", "endereco_cobranca_cep": "69010001",
        "endereco_cobranca_logradouro": "Av. Eduardo Ribeiro", "endereco_cobranca_numero": "120",
        "endereco_entrega_codigo_uf": "15", "endereco_entrega_uf": "PA",
        "endereco_entrega_codigo_municipio": "1501402", "endereco_entrega_municipio": "Belém",
        "endereco_entrega_bairro": "Nazaré", "endereco_entrega_cep": "66035145",
        "endereco_entrega_logradouro": "Av. Nazaré", "endereco_entrega_numero": "88",
        "endereco_entrega_complemento": "Galpão 2",
    }
    payload_cli, erros_cli = k.para_payload_unitario("cliente", cli_ok)
    assert erros_cli == []
    assert "endereco" not in payload_cli
    assert payload_cli["endereco_principal"]["codigo_uf"] == "13"
    assert payload_cli["endereco_principal"]["codigo_municipio"] == "1302603"
    assert payload_cli["endereco_cobranca"]["logradouro"] == "Av. Eduardo Ribeiro"
    assert payload_cli["endereco_entrega"]["codigo_uf"] == "15"
    assert payload_cli["endereco_entrega"]["codigo_municipio"] == "1501402"
    assert payload_cli["endereco_entrega"]["complemento"] == "Galpão 2"

    # PATCH removendo endereco_cobranca (limpo) envia null
    patch_rm, erros_rm = k.para_payload_unitario(
        "cliente",
        {**cli_ok, "endereco_cobranca_codigo_uf": "", "endereco_cobranca_uf": "", "endereco_cobranca_codigo_municipio": "",
         "endereco_cobranca_municipio": "", "endereco_cobranca_bairro": "", "endereco_cobranca_cep": "",
         "endereco_cobranca_logradouro": "", "endereco_cobranca_numero": ""},
        campos_alterados={"endereco_cobranca_logradouro"},
    )
    assert erros_rm == []
    assert patch_rm == {"endereco_cobranca": None}

    # Coerência IBGE: codigo_uf divergente da UF ou codigo_municipio fora do codigo_uf
    _, err_uf = k.para_registro("cliente", {**cli_ok, "endereco_principal_codigo_uf": "35"})
    assert any("endereco_principal_codigo_uf" in e for e in err_uf)
    _, err_mun = k.para_registro("cliente", {**cli_ok, "endereco_entrega_codigo_municipio": "1302603"})
    assert any("endereco_entrega_codigo_municipio" in e for e in err_mun)

    # 2. Produto: unidade base (BALDE, L, KG, PCT, UN) + Caixa Master (RN-CAD-24)
    for un_base in ("UN", "BALDE", "L", "KG", "PCT"):
        p_reg, p_err = k.para_payload_unitario("produto", {
            "external_id": f"P-{un_base}", "ativo": "1", "sku": f"SKU-{un_base}", "nome": f"Item {un_base}",
            "unidade": un_base, "caixa_master_unidade": "CX", "caixa_master_quantidade": "6", "caixa_master_ean": "SEM GTIN",
        })
        assert p_err == [], (un_base, p_err)
        assert p_reg["unidade"] == un_base and p_reg["caixa_master_unidade"] == "CX" and p_reg["caixa_master_quantidade"] == 6

    # Caixa Master igual à unidade base ou sem quantidade é recusada
    _, err_cm_igual = k.para_registro("produto", {
        "external_id": "P-ERR1", "sku": "S1", "nome": "N", "unidade": "CX",
        "caixa_master_unidade": "CX", "caixa_master_quantidade": "10",
    })
    assert any("caixa_master_unidade" in e for e in err_cm_igual)
    _, err_cm_qtd = k.para_registro("produto", {
        "external_id": "P-ERR2", "sku": "S2", "nome": "N", "unidade": "UN",
        "caixa_master_unidade": "CX",
    })
    assert any("caixa_master_quantidade" in e for e in err_cm_qtd)

    # 3. Preços: unidade obrigatória + 2 registros distintos (UN e CX) para o mesmo produto
    _, err_sem_un = k.para_registro("preco", {
        "external_id": "PRC-ERR", "tabela_external_id": "TAB-1", "tabela_nome": "Tabela 1",
        "vigencia_inicio": "2026-12-01", "produto_external_id": "P-UN", "preco_cents": "4990",
    })
    assert any(e.startswith("unidade:") for e in err_sem_un)

    prc_un, e_un = k.para_payload_unitario("preco", {
        "external_id": "PRC-P1-UN", "ativo": "1", "tabela_external_id": "TAB-1", "tabela_nome": "Tabela 1",
        "vigencia_inicio": "2026-12-01", "produto_external_id": "P-UN", "unidade": "UN", "preco_cents": "4990", "filial_external_id": "F1",
    })
    prc_cx, e_cx = k.para_payload_unitario("preco", {
        "external_id": "PRC-P1-CX", "ativo": "1", "tabela_external_id": "TAB-1", "tabela_nome": "Tabela 1",
        "vigencia_inicio": "2026-12-01", "produto_external_id": "P-UN", "unidade": "CX", "preco_cents": "56900", "filial_external_id": "F1",
    })
    assert e_un == [] and e_cx == []
    assert prc_un["unidade"] == "UN" and prc_cx["unidade"] == "CX"
    assert prc_un["produto_external_id"] == prc_cx["produto_external_id"]

    # Confere também que a mockup-data gerada tem preços UN e CX para o mesmo produto, Caixa Master e 3 endereços IBGE
    import csv
    pasta = RAIZ / "mockup-data"
    assert not (pasta / "produto_unidade.csv").exists()
    assert not (pasta / "cliente_endereco.csv").exists()
    with open(pasta / "preco.csv", encoding="utf-8-sig") as f:
        unidades_por_prod: dict[str, set[str]] = {}
        for r in csv.DictReader(f, delimiter=";"):
            unidades_por_prod.setdefault(r["produto_external_id"], set()).add(r["unidade"])
    assert any({"UN", "CX"} <= uns for uns in unidades_por_prod.values())
    with open(pasta / "cliente.csv", encoding="utf-8-sig") as f:
        clis = list(csv.DictReader(f, delimiter=";"))
    assert all(len(c["endereco_principal_codigo_uf"]) == 2 and len(c["endereco_principal_codigo_municipio"]) == 7 for c in clis)
    assert any(c["endereco_cobranca_codigo_municipio"] for c in clis)
    assert any(c["endereco_entrega_codigo_municipio"] for c in clis)


def test_v1_0_13_limites_ampliados_e_campos_aditivos_fases_1_a_3_mercos():
    """Alinhamento ao Macuxi ERP v0.3.58: novos limites (160/200/80) e campos aditivos opcionais."""
    # 1. Novos limites de tamanho (160 / 200 / 80)
    cli_base = {"external_id": "CLI-LIM", "ativo": "1", "filial_external_id": "F1", "limite_credito_cents": "50000"}
    _, err_cli_ok = k.para_registro("cliente", {**cli_base, "razao_social": "R" * 160, "nome_fantasia": "F" * 160})
    assert err_cli_ok == []
    _, err_cli_ext = k.para_registro("cliente", {**cli_base, "razao_social": "R" * 161, "nome_fantasia": "F" * 161})
    assert any("razao_social: acima de 160" in e for e in err_cli_ext)
    assert any("nome_fantasia: acima de 160" in e for e in err_cli_ext)

    prod_base = {"external_id": "PRO-LIM", "ativo": "1", "sku": "SKU-LIM", "unidade": "UN"}
    _, err_prod_ok = k.para_registro("produto", {**prod_base, "nome": "N" * 200, "marca": "M" * 80})
    assert err_prod_ok == []
    _, err_prod_ext = k.para_registro("produto", {**prod_base, "nome": "N" * 201, "marca": "M" * 81})
    assert any("nome: acima de 200" in e for e in err_prod_ext)
    assert any("marca: acima de 80" in e for e in err_prod_ext)

    # 2. prazo_pagamento: valor_minimo_cents
    pra, err_pra = k.para_payload_unitario("prazo_pagamento", {
        "external_id": "PRA-1", "ativo": "1", "forma_external_id": "FOR-1",
        "codigo": "30D", "parcelas_dias": "30", "valor_minimo_cents": "15000",
    })
    assert err_pra == [] and pra["valor_minimo_cents"] == 15000
    _, err_pra_neg = k.para_registro("prazo_pagamento", {
        "external_id": "PRA-2", "forma_external_id": "FOR-1",
        "codigo": "30D", "parcelas_dias": "30", "valor_minimo_cents": "-1",
    })
    assert any("valor_minimo_cents" in e for e in err_pra_neg)

    # 3. produto: desconto_maximo_pct, etiquetas, similares
    prod, err_p = k.para_payload_unitario("produto", {
        **prod_base, "nome": "Pastilha de Freio", "desconto_maximo_pct": "12.5",
        "etiquetas": "Lançamento|Curva A|Linha Pesada", "similares": "PRO-ALT-1|PRO-ALT-2",
    })
    assert err_p == []
    assert prod["desconto_maximo_pct"] == 12.5
    assert prod["etiquetas"] == ["Lançamento", "Curva A", "Linha Pesada"]
    assert prod["similares"] == ["PRO-ALT-1", "PRO-ALT-2"]

    _, err_desc = k.para_registro("produto", {**prod_base, "nome": "X", "desconto_maximo_pct": "101"})
    assert any("desconto_maximo_pct" in e for e in err_desc)
    _, err_etiq = k.para_registro("produto", {**prod_base, "nome": "X", "etiquetas": "|".join(f"E{i}" for i in range(11))})
    assert any("etiquetas: máximo de 10" in e for e in err_etiq)
    _, err_sim = k.para_registro("produto", {**prod_base, "nome": "X", "similares": "|".join(f"S{i}" for i in range(51))})
    assert any("similares: máximo de 50" in e for e in err_sim)

    # 4. estoque: previsao_chegada_em, oc_numero, oc_quantidade_escala4 (unitário e lote com espelho oc_quantidade)
    est_linha = {
        "external_id": "EST-OC-1", "ativo": "1", "deposito_external_id": "DEP-1",
        "produto_external_id": "PRO-1", "saldo": "10", "filial_external_id": "F1",
        "previsao_chegada_em": "2026-12-20", "oc_numero": "OC-2026-0091", "oc_quantidade_escala4": "4000000",
    }
    est_lote, err_el = k.para_registro("estoque", est_linha)
    assert err_el == []
    assert est_lote["previsao_chegada_em"] == "2026-12-20"
    assert est_lote["oc_numero"] == "OC-2026-0091"
    assert est_lote["oc_quantidade_escala4"] == 4000000
    assert est_lote["oc_quantidade"] == 400
    est_unit, err_eu = k.para_payload_unitario("estoque", est_linha)
    assert err_eu == []
    assert est_unit["oc_quantidade_escala4"] == 4000000
    assert "oc_quantidade" not in est_unit

    # 5. filial: minimo_cif_cents, minimo_faturamento_cents, modalidade_frete_padrao
    fil, err_fil = k.para_payload_unitario("filial", {
        "external_id": "FIL-FRETE", "ativo": "1", "codigo": "01", "nome": "Matriz",
        "minimo_cif_cents": "150000", "minimo_faturamento_cents": "50000", "modalidade_frete_padrao": "cif",
    })
    assert err_fil == []
    assert fil["minimo_cif_cents"] == 150000
    assert fil["minimo_faturamento_cents"] == 50000
    assert fil["modalidade_frete_padrao"] == "cif"
    _, err_frete = k.para_registro("filial", {
        "external_id": "FIL-ERR", "codigo": "01", "nome": "Matriz", "modalidade_frete_padrao": "expresso",
    })
    assert any("modalidade_frete_padrao" in e for e in err_frete)

    # 6. cliente: credito_disponivel_cents, credito_devolucao_cents, inscricao_suframa, restringir_categorias, categorias_liberadas
    cli, err_c = k.para_payload_unitario("cliente", {
        **cli_base, "razao_social": "Auto Peças ZFM Ltda",
        "credito_disponivel_cents": "35000", "credito_devolucao_cents": "4200",
        "inscricao_suframa": "200123456", "restringir_categorias": "1",
        "categorias_liberadas": "CAT-FREIOS|CAT-FILTROS",
    })
    assert err_c == []
    assert cli["credito_disponivel_cents"] == 35000
    assert cli["credito_devolucao_cents"] == 4200
    assert cli["inscricao_suframa"] == "200123456"
    assert cli["restringir_categorias"] is True
    assert cli["categorias_liberadas"] == ["CAT-FREIOS", "CAT-FILTROS"]

    _, err_suf = k.para_registro("cliente", {**cli_base, "razao_social": "X", "inscricao_suframa": "12345"})
    assert any("inscricao_suframa" in e for e in err_suf)


def test_v1_0_13_payloads_novos_endpoints_e_filtros_notas_fiscais(monkeypatch):
    """Valida payloads de POST /v1/pedidos/{id}/retorno, POST /v1/pedidos/simular-impostos e filtros de GET /v1/notas-fiscais."""
    from simulador import endpoints as ep
    from simulador.api import SincronizadorRecebimento

    # POST /v1/pedidos/{id}/retorno conforme RetornoOperacionalPedidoEntrada
    params_ret, qs_ret, corpo_ret = ep.gerar_exemplo_endpoint(
        ep.buscar_endpoint("POST", "/v1/pedidos/{id}/retorno"),
        sufixo_sim="V13A",
        contexto={"pedido_id": "10000000-0000-4000-8000-000000000006", "produto_external_id": "SIM-PRO-V13A"},
    )
    assert params_ret == {"id": "10000000-0000-4000-8000-000000000006"} and qs_ret == ""
    assert corpo_ret["posicao_operacional"] == "em_separacao"
    assert len(corpo_ret["criticas"]) == 1
    assert {"codigo", "severidade", "mensagem", "registrado_em"} <= set(corpo_ret["criticas"][0])
    assert corpo_ret["itens_cortados"][0]["produto_external_id"] == "SIM-PRO-V13A"
    assert corpo_ret["itens_cortados"][0]["quantidade_atendida"] + corpo_ret["itens_cortados"][0]["quantidade_cortada"] == corpo_ret["itens_cortados"][0]["quantidade_pedida"]

    # POST /v1/pedidos/simular-impostos conforme SimulacaoImpostosEntrada
    params_sim, qs_sim, corpo_sim = ep.gerar_exemplo_endpoint(
        ep.buscar_endpoint("POST", "/v1/pedidos/simular-impostos"),
        sufixo_sim="V13B",
        contexto={
            "filial_emissora_id": "10000000-0000-4000-8000-000000000001",
            "cliente_id": "10000000-0000-4000-8000-000000000005",
            "produto_id": "10000000-0000-4000-8000-000000000003",
        },
    )
    assert params_sim == {} and qs_sim == ""
    assert corpo_sim["uf_destino"] == "AM" and corpo_sim["suframa_ativo"] is True
    assert corpo_sim["filial_id"] == "10000000-0000-4000-8000-000000000001"
    assert corpo_sim["cliente_id"] == "10000000-0000-4000-8000-000000000005"
    assert len(corpo_sim["itens"]) == 1
    item = corpo_sim["itens"][0]
    assert item["produto_id"] == "10000000-0000-4000-8000-000000000003"
    assert item["quantidade_escala4"] == 20000 and item["valor_unitario_cents"] == 4990
    assert item["mva_bp"] == 4000 and item["desconto_suframa_bp"] == 700

    # GET /v1/notas-fiscais com incluir_itens, dias e emitida_desde + validação de intervalo dias
    caminhos_vistos: list[str] = []

    def handler(metodo, caminho, corpo, idem, extras):
        caminhos_vistos.append(caminho)
        return Resposta(200, {
            "itens": [{
                "id": "30000000-0000-4000-8000-000000000001", "pedido_id": "ped-1",
                "numero": "1050", "serie": "1", "status": "autorizada",
                "valor_total_cents": 9980, "emitida_em": "2026-12-05T10:00:00.000Z",
                "itens": [{"sequencia": 1, "codigo": "SKU-1", "quantidade_escala4": 20000, "valor_unitario_cents": 4990, "subtotal_cents": 9980}],
            }],
            "tem_mais": False,
            "servidor_em": "2026-12-06T12:00:00.000Z",
        })

    cli, _ = ClienteRestGravador.criar(monkeypatch, handler)
    banco = Banco(":memory:")
    rec = SincronizadorRecebimento(banco, cli, aviso=lambda _m: None)
    r_nf = rec.receber_recurso("notas-fiscais", incluir_itens=True, dias=90, emitida_desde="2026-09-07")
    assert r_nf["ok"] is True and r_nf["recebidos"] == 1
    assert any("incluir_itens=true" in c and "dias=90" in c and "emitida_desde=2026-09-07" in c for c in caminhos_vistos)
    salvas = banco.listar_recebidos("notas_fiscais_erp")
    assert len(salvas) == 1 and '"SKU-1"' in (salvas[0]["resumo_json"] or "")

    with pytest.raises(ValueError, match="1 e 3650"):
        cli.listar_notas_fiscais(dias=0)
    with pytest.raises(ValueError, match="1 e 3650"):
        cli.listar_notas_fiscais(dias=4000)


def test_v1_0_13_migracao_sqlite_antigo_e_retrocompatibilidade_csv(tmp_path):
    """Garante migração ALTER TABLE automática e preservação de dados ao reimportar CSVs antigos (sem colunas novas)."""
    import sqlite3

    db_path = tmp_path / "legado_v1012.sqlite3"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE filial (external_id TEXT PRIMARY KEY, ativo TEXT, alterado_em TEXT, codigo TEXT, nome TEXT)")
    con.execute("CREATE TABLE prazo_pagamento (external_id TEXT PRIMARY KEY, ativo TEXT, alterado_em TEXT, forma_external_id TEXT, codigo TEXT, parcelas_dias TEXT, descricao TEXT)")
    con.execute("CREATE TABLE produto (external_id TEXT PRIMARY KEY, ativo TEXT, alterado_em TEXT, sku TEXT, nome TEXT, unidade TEXT)")
    con.execute("CREATE TABLE estoque (external_id TEXT PRIMARY KEY, ativo TEXT, alterado_em TEXT, deposito_external_id TEXT, deposito_nome TEXT, produto_external_id TEXT, saldo TEXT, filial_external_id TEXT)")
    con.execute("CREATE TABLE cliente (external_id TEXT PRIMARY KEY, ativo TEXT, alterado_em TEXT, razao_social TEXT, filial_external_id TEXT, limite_credito_cents TEXT)")
    con.commit()
    con.close()

    banco = Banco(db_path)
    for cad, esperadas in [
        ("filial", {"minimo_cif_cents", "minimo_faturamento_cents", "modalidade_frete_padrao"}),
        ("prazo_pagamento", {"valor_minimo_cents"}),
        ("produto", {"desconto_maximo_pct", "etiquetas", "similares"}),
        ("estoque", {"previsao_chegada_em", "oc_numero", "oc_quantidade_escala4"}),
        ("cliente", {"credito_disponivel_cents", "credito_devolucao_cents", "inscricao_suframa", "restringir_categorias", "categorias_liberadas"}),
    ]:
        cols = {r["name"] for r in banco.con.execute(f"PRAGMA table_info({cad})")}
        assert esperadas <= cols, (cad, esperadas - cols)

    # Grava um registro com coluna nova preenchida e reimporta CSV antigo sem essa coluna: o valor gravado deve ser preservado
    banco.gravar("estoque", {
        "external_id": "EST-1", "ativo": "1", "deposito_external_id": "DEP-1",
        "deposito_nome": "Central", "produto_external_id": "PRO-1", "saldo": "10",
        "filial_external_id": "FIL-1", "oc_numero": "OC-777", "oc_quantidade_escala4": "50000",
    })
    csv_est = tmp_path / "estoque.csv"
    csv_est.write_text(
        "external_id;ativo;alterado_em;deposito_external_id;deposito_nome;produto_external_id;saldo;filial_external_id\n"
        "EST-1;1;;DEP-1;Central;PRO-1;15;FIL-1\n",
        encoding="utf-8-sig",
    )
    res = banco.importar_csv("estoque", csv_est)
    assert res["alteradas"] == 1
    [linha] = banco.linhas("estoque")
    assert linha["saldo"] == "15"
    assert linha["oc_numero"] == "OC-777"
    assert linha["oc_quantidade_escala4"] == "50000"
    banco.con.close()


def test_v1_0_18_subdominio_empresa_links_ambiente_e_retrocompatibilidade(tmp_path, monkeypatch):
    """Valida subdomínio normalizado (sem acento), domínio de login/e-mail, links da VM e carga retrocompatível."""
    from simulador import config
    from simulador.api import VERSAO_SIMULADOR

    assert VERSAO_SIMULADOR == "1.0.27"
    assert config.normalizar_subdominio("Thathyany Auto Peças!") == "thathyany-auto-pecas"
    assert config.normalizar_subdominio("   ") == "thathyany"
    assert config.dominio_base_ambiente("https://erp.macuxifdv.com.br") == "macuxifdv.com.br"
    assert config.dominio_base_ambiente("https://erp.homolog.exemplo.com.br/") == "homolog.exemplo.com.br"
    assert config.dominio_empresa("Thathyany", "https://erp.macuxifdv.com.br") == "thathyany.macuxifdv.com.br"

    links = config.links_ambiente("https://erp.macuxifdv.com.br")
    assert links == {
        "erp": "https://erp.macuxifdv.com.br",
        "fdv": "https://fdv.macuxifdv.com.br",
        "biblioteca": "https://biblioteca.macuxifdv.com.br",
        "mail": "https://mail.macuxifdv.com.br",
    }

    monkeypatch.setenv("APPDATA", str(tmp_path))
    pasta = config.pasta_dados()
    (pasta / "empresa.json").write_text(
        '{"razao_social":"Auto Peças Teste","nome_fantasia":"Minha Loja","codigo_empresa_erp":"AM2808","erp_url":"https://erp.macuxifdv.com.br"}',
        encoding="utf-8",
    )
    emp = config.carregar()
    assert emp.subdominio_empresa == "minha-loja"
    assert emp.codigo_empresa_erp == "AM2808"


def test_v1_0_18_reiniciar_sincronizacao_preserva_8_cadastros_locais():
    """Reiniciar sincronização limpa cursores, lotes e retornos do ERP preservando os 8 cadastros locais."""
    banco = Banco(":memory:")
    banco.gravar("produto", {"external_id": "P-LOCAL-1", "ativo": "1", "sku": "P-LOCAL-1", "nome": "Filtro", "unidade": "UN"})
    banco.gravar("cliente", {"external_id": "C-LOCAL-1", "ativo": "1", "razao_social": "Cliente Fictício"})
    assert banco.tem_estado_sincronizacao() is False

    banco.salvar_cursor_recebimento("dest-1", "pedidos", "2026-12-09T10:00:00.000Z", None, 1)
    banco.gravar_recebidos("pedidos_erp", [
        {"id": "ped-1", "external_id": "EXT-1", "numero_erp": "100", "status": "aprovado", "total_cents": 1000, "updated_at": "2026-12-09T10:00:00.000Z"},
    ])
    banco.gravar_recebidos("notas_fiscais_erp", [
        {"id": "nf-1", "pedido_id": "ped-1", "numero": "50", "serie": "1", "status": "autorizada", "valor_total_cents": 1000, "emitida_em": "2026-12-09T10:05:00.000Z"},
    ])
    banco.registrar_operacao_rest("produto", "lote", "POST /v1/produtos/lotes", "concluido", 200, "lote-antigo")
    assert banco.tem_estado_sincronizacao() is True

    removidos = banco.reiniciar_sincronizacao()
    assert removidos["cursores_recebimento"] == 1
    assert removidos["pedidos_erp"] == 1
    assert removidos["notas_fiscais_erp"] == 1
    assert banco.tem_estado_sincronizacao() is False
    assert banco.contar("produto") == 1
    assert banco.contar("cliente") == 1
    assert len(banco.historico()) == 1
    banco.con.close()


def test_v1_0_18_diagnostico_saude_servidor_e_banco(monkeypatch):
    """Valida diagnóstico de saúde enxuto sem jargão de bastidor para operação, configuração inicial, banco e 530."""
    import urllib.request
    from simulador import config
    from simulador.api import ClienteApi, resumir_saude

    assert config.host_erp("https://erp.macuxifdv.com.br") == "erp.macuxifdv.com.br"
    ok = resumir_saude(
        Resposta(200, {"ok": True, "versao": "v0.3.80", "modo": "operacao", "banco": "ok", "smtp": "ativo"}, latencia_ms=42),
        host="erp.macuxifdv.com.br",
    )
    assert ok["nivel"] == "ok"
    assert ok["resumo"] == "Servidor online (erp.macuxifdv.com.br) · v0.3.80 (42 ms)"
    assert "SMTP" not in ok["resumo"] and "Modo operação" not in ok["resumo"]

    prim = resumir_saude(Resposta(200, {"versao": "v0.3.80", "modo": "primeira_configuracao", "banco": "pendente"}))
    assert prim["nivel"] == "aviso" and "configuração inicial" in prim["resumo"] and "/primeira-configuracao" not in prim["resumo"]

    manut = resumir_saude(Resposta(503, {"versao": "v0.3.80", "modo": "manutencao_banco", "banco": "indisponivel"}))
    assert manut["nivel"] == "erro" and "Banco indisponível" in manut["resumo"] and "manutencao_banco" not in manut["resumo"]

    tunel = resumir_saude(Resposta(530, None, texto="error code: 1033"))
    assert tunel["nivel"] == "erro" and "530" in tunel["resumo"] and "VM" not in tunel["resumo"] and "/v1/saude" not in tunel["resumo"]

    requisicoes = []

    class _RespFake:
        status = 200
        headers = {"Content-Type": "application/json"}

        def read(self):
            return b'{"ok":true,"versao":"v0.3.80","modo":"operacao","banco":"ok","smtp":"ativo"}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None):
        requisicoes.append((req.get_method(), req.full_url, dict(req.header_items())))
        return _RespFake()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    cli = ClienteApi("https://erp.macuxifdv.com.br", "bancocliente", "mk_live_SEGREDO_NAO_VAZAR")
    r = cli.consultar_saude()
    assert r.status == 200 and r.json["versao"] == "v0.3.80"
    assert requisicoes[0][0] == "GET" and requisicoes[0][1] == "https://erp.macuxifdv.com.br/v1/saude"
    assert not any(k_h.lower() == "authorization" for k_h in requisicoes[0][2])


def test_v1_0_19_reiniciar_sincronizacao_limpar_historico_e_wal_close(tmp_path):
    """Regressão auditoria v1.0.19: limpar_historico=True limpa erros_linha/historico, ativa WAL e fecha via context manager."""
    arq = tmp_path / "simulador_wal.sqlite3"
    with Banco(arq) as b:
        assert b.con.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert int(b.con.execute("PRAGMA busy_timeout").fetchone()[0]) >= 15000
        b.gravar("produto", {"external_id": "P-WAL-1", "ativo": "1", "sku": "P-WAL-1", "nome": "Vela", "unidade": "UN"})
        b.registrar_operacao_rest(
            "produto", "lote", "POST /v1/produtos/lotes", "concluido_com_erros", 200, "lote-err-1",
            recebidas=1, com_erro=1,
            erros=[{"external_id": "P-WAL-1", "campo": "ncm", "codigo": "INVALIDO", "mensagem": "NCM inválido"}],
        )
        assert len(b.erros("lote-err-1")) == 1
        assert len(b.historico()) == 1

        removidos = b.reiniciar_sincronizacao(limpar_historico=True)
        assert removidos["erros_linha"] == 1
        assert removidos["historico"] == 1
        assert b.erros("lote-err-1") == []
        assert b.historico() == []
        assert b.contar("produto") == 1

    # Conexão secundária com inicializar=False lê a base sem recriar schema e fecha ao sair do bloco with
    with Banco(arq, inicializar=False) as b_leitura:
        assert b_leitura.contar("produto") == 1


def test_v1_0_19_script_vm_thathyany_conta_como_real_e_ordem_delete():
    """Regressão auditoria v1.0.19: INSERT em faturamento.titulo informa conta_como_real=false e ordemDelete inclui tabelas novas."""
    from pathlib import Path

    script = (Path(__file__).resolve().parent.parent / "ferramentas" / "implantar_vm_thathyany.mjs").read_text(encoding="utf-8")
    assert "conta_como_real, parcela, total_parcelas" in script
    assert "'homologacao', false, $5" in script
    assert "AM2808" not in script
    for tabela in (
        "faturamento.transmissao",
        "faturamento.inutilizacao",
        "faturamento.contingencia",
        "cadastros.bairro",
        "cadastros.carga_portal",
        "integracao_fdv.pedido_recebido",
        "integracao_fdv.cliente_recebido",
        "integracao_fdv.cliente_retorno",
        "integracao_fdv.retorno_enviado",
        "integracao_fdv.reconciliacao",
        "integracao_fdv.conflito_chave",
    ):
        assert f"'{tabela}'" in script


def test_v1_0_20_consultar_empresa_conectada_sinal_e_fallback_filiais(monkeypatch):
    """Puxa automaticamente razão social, fantasia, CNPJ, cidade/UF e filiais do ERP pela chave da API."""
    from simulador.api import ClienteApi

    cli = ClienteApi("https://erp.macuxifdv.com.br", "bancocliente", "mk_live_TESTE_EMP_123")

    # Cenário 1: /sinal sem objeto empresa -> fallback automático para GET /v1/filiais escolhendo filial padrão
    def fake_chamar_filiais(metodo, caminho, corpo=None, idem=None, cabecalhos_extras=None):
        if metodo == "POST" and caminho == "/sinal":
            return Resposta(200, {"conector_id": "bancocliente", "recebido_em": "2026-12-11T14:00:00Z"})
        if metodo == "GET" and caminho.startswith("/filiais"):
            return Resposta(200, {
                "itens": [
                    {"id": "f2", "nome": "Filial Porto Velho", "cnpj": "11222333000262", "cidade": "Porto Velho", "uf": "RO", "padrao": False, "ativo": True},
                    {"id": "f1", "razao_social": "Thathyany Autopeças Ltda", "nome_fantasia": "Thathyany Autopeças", "cnpj": "11222333000181", "cidade": "Manaus", "uf": "AM", "padrao": True, "ativo": True},
                ]
            })
        return Resposta(404, {})

    monkeypatch.setattr(cli, "_chamar", fake_chamar_filiais)
    res = cli.consultar_empresa_conectada()
    assert res["ok"] is True
    assert res["filiais_erp"] == 2
    emp = res["empresa"]
    assert emp["razao_social"] == "Thathyany Autopeças Ltda"
    assert emp["nome_fantasia"] == "Thathyany Autopeças"
    assert emp["cnpj"] == "11222333000181"
    assert emp["cidade"] == "Manaus" and emp["uf"] == "AM"
    assert emp["subdominio_empresa"] == "thathyany-autopecas"

    # Cenário 2: /sinal já devolve objeto empresa (prioridade sobre filial)
    def fake_chamar_sinal_emp(metodo, caminho, corpo=None, idem=None, cabecalhos_extras=None):
        if metodo == "POST" and caminho == "/sinal":
            return Resposta(200, {
                "conector_id": "bancocliente",
                "empresa": {"razao_social": "BAP Distribuidora S/A", "nome_fantasia": "BAP", "cnpj": "04123456000190", "cidade": "Manaus", "uf": "AM", "subdominio": "bap"},
            })
        return Resposta(200, {"itens": []})

    monkeypatch.setattr(cli, "_chamar", fake_chamar_sinal_emp)
    res2 = cli.consultar_empresa_conectada()
    assert res2["ok"] is True
    assert res2["empresa"]["razao_social"] == "BAP Distribuidora S/A"
    assert res2["empresa"]["subdominio_empresa"] == "bap"

    # Cenário 3: chave inválida (HTTP 401)
    monkeypatch.setattr(cli, "_chamar", lambda *_a, **_kw: Resposta(401, {"codigo": "NAO_AUTORIZADO", "mensagem": "Chave inválida"}))
    res3 = cli.consultar_empresa_conectada()
    assert res3["ok"] is False and res3["erro"].status == 401


def test_v1_0_20_validar_pasta_csv_8_arquivos_ok_ausente_cabecalho_e_erros(tmp_path):
    """Confere os 8 CSVs obrigatórios: pasta real OK, arquivo ausente, cabeçalho inválido e erro de formato."""
    from pathlib import Path
    from simulador.banco import validar_pasta_csv

    # Pasta oficial mockup-data do repositório: 8/8 OK, 0 erros
    pasta_oficial = Path(__file__).resolve().parent.parent / "mockup-data"
    rel_ok = validar_pasta_csv(pasta_oficial)
    assert rel_ok["ok"] is True
    assert rel_ok["presentes"] == 8 and rel_ok["total_arquivos"] == 8
    assert rel_ok["total_erros"] == 0
    assert rel_ok["total_validas"] == rel_ok["total_linhas"] > 0

    # Pasta com 1 arquivo ausente e 1 cabeçalho inválido + 1 erro de formato (amostra rápida)
    pasta_bad = tmp_path / "csv-incompleto"
    pasta_bad.mkdir()
    for arq in pasta_oficial.glob("*.csv"):
        if arq.name == "cliente.csv":
            continue  # ausente de propósito
        if arq.name == "filial.csv":
            (pasta_bad / arq.name).write_text("codigo;nome\n01;Sem external_id\n", encoding="utf-8")
        elif arq.name == "preco.csv":
            (pasta_bad / arq.name).write_text("external_id;ativo;alterado_em;tabela_external_id;produto_external_id;unidade;preco_cents\nPR-1;1;;T1;P1;;1500\n", encoding="utf-8")
        else:
            linhas_amostra = arq.read_text(encoding="utf-8-sig").splitlines()[:20]
            (pasta_bad / arq.name).write_text("\n".join(linhas_amostra) + "\n", encoding="utf-8")

    rel_bad = validar_pasta_csv(pasta_bad)
    assert rel_bad["ok"] is False
    assert rel_bad["presentes"] == 7
    por_cad = {a["cadastro"]: a for a in rel_bad["arquivos"]}
    assert por_cad["cliente"]["status"] == "ausente"
    assert por_cad["filial"]["status"] == "erro" and "external_id" in por_cad["filial"]["detalhe"]
    assert por_cad["preco"]["status"] == "erro" and por_cad["preco"]["erros"] == 1


def test_v1_0_20_detectar_base_legada():
    """Detecta base SQLite antiga com preços sem unidade ou clientes sem endereço principal."""
    banco = Banco(":memory:")
    assert banco.detectar_base_legada() == []
    banco.gravar("preco", {"external_id": "PR-OLD", "ativo": "1", "tabela_external_id": "T1", "produto_external_id": "P1", "unidade": "", "preco_cents": "1000"})
    banco.gravar("cliente", {"external_id": "CL-OLD", "ativo": "1", "razao_social": "Cliente Sem Endereco"})
    avisos = banco.detectar_base_legada()
    assert len(avisos) == 2
    assert any("preço(s) sem unidade" in a for a in avisos)
    assert any("cliente(s) sem endereço principal" in a for a in avisos)
    banco.close()


def test_v1_0_20_empresas_salvas_sanitiza_chaves_e_perfis_no_cofre(tmp_path, monkeypatch):
    """Lista local empresas_salvas guarda perfis no empresa.json sem jamais gravar chave ou token."""
    from simulador import config

    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(config, "keyring", None)

    e = config.Empresa(
        razao_social="Thathyany Autopeças Ltda",
        nome_fantasia="Thathyany",
        cnpj="11222333000181",
        cidade="Manaus",
        uf="AM",
        filiais_erp=2,
        empresa_conectada=True,
        erp_url="https://erp.macuxifdv.com.br",
        conector_id="bancocliente",
    )
    pid = config.registrar_empresa_salva(e)
    assert pid == config.chave_banco_perfil(e)
    assert config.formatar_cnpj(e.cnpj) == "11.222.333/0001-81"
    assert "11.222.333/0001-81" in config.rotulo_empresa_salva(e.empresas_salvas[0])

    # Injeta tentativa indevida de chave no perfil e garante que salvar() sanitiza
    e.empresas_salvas[0]["chave_api"] = "mk_live_NAO_GRAVAR_NO_JSON"
    config.gravar_chave(e.conector_id, "mk_live_CHAVE_PERFIL_1", perfil_id=pid)
    config.salvar(e)

    bruto = (config.pasta_dados() / "empresa.json").read_text(encoding="utf-8")
    assert "mk_live_" not in bruto and "chave_api" not in bruto
    assert config.ler_chave(e.conector_id, perfil_id=pid) == "mk_live_CHAVE_PERFIL_1"
    config.remover_chave(e.conector_id, perfil_id=pid)
    assert config.ler_chave(e.conector_id, perfil_id=pid) == ""


def test_v1_0_20_progresso_tempo_real_sincronizador_e_recebimento(monkeypatch):
    """Callbacks ao_progresso emitem etapas ao vivo durante envio de cadastros e recebimento delta."""
    from simulador.api import ClienteApi, Sincronizador, SincronizadorRecebimento

    banco = Banco(":memory:")
    banco.gravar("filial", {"external_id": "F1", "ativo": "1", "codigo": "01", "nome": "Matriz", "crt": "3"})
    cli = ClienteApi("https://erp.macuxifdv.com.br", "bancocliente", "mk_live_TESTE_PROG")

    cursor_estado: list[dict | None] = [None]

    def fake_chamar(metodo, caminho, corpo=None, idem=None, cabecalhos_extras=None):
        if metodo == "GET" and caminho.startswith("/cursores/"):
            return Resposta(200, {"cursor": cursor_estado[0]})
        if metodo == "POST" and caminho.endswith("/lotes"):
            reg = corpo["registros"][-1]
            cursor_estado[0] = {"alterado_em": reg["alterado_em"], "external_id": reg["external_id"]}
            return Resposta(202, {"lote_id": "lote-prog-1"})
        if metodo == "GET" and caminho.startswith("/lotes/"):
            return Resposta(200, {
                "lote_id": "lote-prog-1",
                "status": "concluido",
                "cursor": cursor_estado[0],
                "contagens": {"recebidas": 1, "novas": 1, "atualizadas": 0, "inalteradas": 0, "obsoletas": 0, "com_erro": 0},
                "erros": [],
            })
        if metodo == "GET" and caminho.startswith("/pedidos"):
            return Resposta(200, {"itens": [], "tem_mais": False, "servidor_em": "2026-12-11T15:00:00Z"})
        return Resposta(200, {})

    monkeypatch.setattr(cli, "_chamar", fake_chamar)
    eventos_env: list[dict] = []
    sinc = Sincronizador(banco, cli, aviso=lambda _m: None, ao_progresso=eventos_env.append)
    sinc.rodada(cadastros=["filial"])
    assert any(ev["status"] == "enviando" and ev["endpoint"] == "POST /v1/filiais/lotes" for ev in eventos_env)
    assert any(ev["status"] == "concluido" and ev["enviados_cad"] == 1 for ev in eventos_env)

    eventos_rec: list[dict] = []
    rec = SincronizadorRecebimento(banco, cli, aviso=lambda _m: None, ao_progresso=eventos_rec.append)
    rec.rodada(recursos=["pedidos"])
    assert any(ev["fase"] == "recebimento" and ev["status"] == "enviando" for ev in eventos_rec)
    assert any(ev["fase"] == "recebimento" and ev["status"] == "concluido" for ev in eventos_rec)
    banco.close()


def test_v1_0_21_workflow_gera_pacote_unico_exe_e_python():
    """Workflow gerar-exe.yml gera um único MacuxiSimulador.zip contendo o .exe e o pacote Python juntos."""
    from pathlib import Path

    yml = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "gerar-exe.yml").read_text(encoding="utf-8")
    assert "MacuxiSimulador.zip" in yml
    assert "MacuxiSimulador-python.zip" not in yml
    assert "MacuxiSimulador-windows.zip" not in yml
    assert "Copy-Item dist/MacuxiSimulador.exe pacote/" in yml
    assert "Iniciar Simulador.bat" in yml
    assert "pacote/bibliotecas" in yml
    assert "pacote/simulador" in yml
    assert "pacote/mockup-data" in yml

def test_leia_me_citando_versao_bate_com_versao_simulador():
    """Achado 1A-02: LEIA-ME.md não pode exibir versão defasada frente a VERSAO_SIMULADOR."""
    import re
    from pathlib import Path
    from simulador.api import VERSAO_SIMULADOR

    leia = (Path(__file__).resolve().parent.parent / "LEIA-ME.md").read_text(encoding="utf-8")
    m = re.search(r"v(\d+\.\d+\.\d+)", leia.splitlines()[0])
    assert m is not None
    assert m.group(1) == VERSAO_SIMULADOR


def test_mockup_produto_sem_referencia_compacta_vazia():
    """Achado A-2C-08: toda referencia_1..3 preenchida na massa precisa ter caractere alfanumérico."""
    import csv, re, unicodedata
    from pathlib import Path

    arq = Path(__file__).resolve().parent.parent / "mockup-data" / "produto.csv"
    with arq.open("r", encoding="utf-8-sig", newline="") as f:
        for idx, row in enumerate(csv.DictReader(f, delimiter=";"), start=2):
            for col in ("referencia_1", "referencia_2", "referencia_3"):
                val = (row.get(col) or "").strip()
                if not val:
                    continue
                compacto = re.sub(r"[^A-Z0-9]+", "", unicodedata.normalize("NFKD", val).encode("ascii", "ignore").decode().upper())
                assert compacto, f"linha {idx} {row.get('external_id')} {col}={val!r} gera codigo_compacto vazio"


def test_v6_mrk_3c_01_e_rd_3c_04_assinatura_erp_rotulos_amigaveis_e_moeda():
    """Onda 2 (V6): assinatura Macuxi ERP, ativo PNG oficial, zero nome SQL cru em rótulos/TXT e moeda formatada."""
    import base64
    import struct
    from pathlib import Path
    import simulador
    from simulador import contrato as k
    from simulador.api import VERSAO_SIMULADOR
    from simulador.banco import Banco, formatar_historico_txt
    from simulador.marca import MACUXI_ERP_LOGO_NEGATIVO_PNG_B64

    # Regra 6: VERSAO_SIMULADOR preservada
    assert VERSAO_SIMULADOR == "1.0.27"

    # MRK-3C-01: assinatura Macuxi ERP no pacote, LEIA-ME e exportação TXT
    assert "Macuxi ERP · Simulador" in (simulador.__doc__ or "")
    assert "Macuxi FDV" not in (simulador.__doc__ or "")
    leia_titulo = (Path(__file__).resolve().parent.parent / "LEIA-ME.md").read_text(encoding="utf-8").splitlines()[0]
    assert leia_titulo.startswith("# Macuxi ERP · Simulador")
    assert "Macuxi FDV" not in leia_titulo

    # Ativo rasterizado oficial Macuxi ERP (PNG 130x28 válido)
    png_bytes = base64.b64decode(MACUXI_ERP_LOGO_NEGATIVO_PNG_B64)
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", png_bytes[16:24])
    assert (w, h) == (130, 28)

    # RD-3C-04: rótulos amigáveis sem "_" em todas as colunas locais e de retorno
    for cad in k.ORDEM:
        for col in k.colunas(cad):
            rot = k.rotulo_coluna(col)
            assert rot and "_" not in rot, f"Rótulo SQL cru em {cad}.{col}: {rot!r}"
    for tab, cols in k.COLUNAS_RETORNO.items():
        assert tab in k.ROTULOS_TABELAS_RETORNO
        assert "_" not in k.ROTULOS_TABELAS_RETORNO[tab]
        for col in cols:
            rot = k.rotulo_coluna(col)
            assert rot and "_" not in rot, f"Rótulo SQL cru em {tab}.{col}: {rot!r}"

    assert k.valor_exibido("total_cents", 248000) == "R$ 2.480,00"
    assert k.valor_exibido("total_cents", 92169) == "R$ 921,69"
    assert k.valor_exibido("preco_cents", "2899") == "R$ 28,99"

    # Exportação TXT usa assinatura Macuxi ERP e nunca vaza nomes de tabelas SQLite crus
    banco = Banco(":memory:")
    banco.registrar_operacao_rest(
        cadastro="pedidos_erp",
        operacao="recebimento_get",
        recurso_rest="GET /v1/pedidos",
        status="recebido",
        http_status=200,
        lote_id="rec-v6-1",
        recebidas=2,
    )
    txt = formatar_historico_txt(banco.historico(limite=5), versao_simulador=VERSAO_SIMULADOR)
    banco.close()
    assert "Macuxi ERP · Simulador do banco do cliente — Exportação do Histórico" in txt
    assert "Macuxi FDV" not in txt
    assert "Pedidos (ERP)" in txt
    assert "pedidos_erp" not in txt



@pytest.mark.parametrize(("cad", "local", "remoto"), [
    ("filial", _filial_fiscal(external_id="9101", cnpj="11222333000181"), {"cnpj": "11.222.333/0001-81"}),
    ("forma_pagamento", {"external_id": "PIX", "codigo": "PIX", "nome": "Pix"}, {"codigo": "PIX"}),
    ("produto", _produto_fiscal(external_id="P1"), {"codigo": "P1"}),
    ("produto", _produto_fiscal(external_id="P1"), {"sku": "P1"}),
])
def test_carga_completa_destino_ocupado_bloqueia_antes_do_primeiro_envio(monkeypatch, cad, local, remoto):
    banco = Banco(":memory:")
    banco.gravar(cad, local)
    _salvar_vendedor(banco, "Vendedor de exemplo")

    def responder(metodo, caminho, *_):
        assert metodo == "GET"
        if "cursor=dois" not in caminho:
            return Resposta(200, {"itens": [], "tem_mais": True, "proximo_cursor": "dois"})
        return Resposta(200, {"itens": [{**remoto, "external_id": "OUTRO", "ativo": True}], "tem_mais": False})

    cli, chamadas = ClienteRestGravador.criar(monkeypatch, responder)
    mensagens = []
    resultado = Sincronizador(banco, cli, aviso=mensagens.append).rodada(modo="completo")
    assert len(chamadas) == 2
    assert resultado["resumo"] == {} and set(resultado["parados"]) == set(k.ORDEM)
    assert k.ROTULOS[cad] in resultado["motivo"] and "empresa de simulação vazia" in resultado["motivo"]
    assert not any("OUTRO" in m or "11222333" in m for m in mensagens)
    assert banco.obter(cad, local["external_id"]) and not banco.obter(cad, "OUTRO")
    assert not banco.historico() and not banco.ler_envio(cli.destino, cad)


@pytest.mark.parametrize("pagina", [
    Resposta(200, {"itens": [], "tem_mais": True, "proximo_cursor": "repetido"}),
    Resposta(200, {"itens": [], "tem_mais": True}),
    Resposta(200, {"itens": [None], "tem_mais": False}),
    Resposta(200, {"itens": [{}], "tem_mais": False}),
    Resposta(200, {}),
    Resposta(403, {"codigo": "ESCOPO_INSUFICIENTE"}),
])
def test_carga_completa_sem_conferencia_valida_nao_escreve(monkeypatch, pagina):
    banco = Banco(":memory:")
    banco.gravar("produto", _produto_fiscal(external_id="P1"))
    def responder(metodo, *_):
        assert metodo == "GET" and len(chamadas) <= 2
        return pagina
    cli, chamadas = ClienteRestGravador.criar(monkeypatch, responder)
    r = Sincronizador(banco, cli).rodada(["produto"], modo="completo")
    assert r["parados"] == ["produto"] and r["motivo"].startswith("Carga não enviada.")


def test_conferencia_da_carga_permite_empresa_nova_e_reenvio_com_os_mesmos_codigos(monkeypatch):
    banco = Banco(":memory:")
    banco.gravar("forma_pagamento", {"external_id": "PIX", "nome": "Pix", "codigo": "PIX"})
    registros = []
    def responder(metodo, caminho, corpo, *_):
        if caminho.startswith("/formas-pagamento?"):
            return Resposta(200, {"itens": registros, "tem_mais": False})
        if metodo == "POST":
            assert caminho == "/formas-pagamento/lotes" and corpo["modo"] == "completo"
            assert [r["external_id"] for r in corpo["registros"]] == ["PIX"]
            registros[:] = corpo["registros"]
            return Resposta(202, {"lote_id": "carga"})
        assert caminho.startswith("/lotes/carga")
        return Resposta(200, {"lote_id": "carga", "status": "concluido", "erros": [],
                              "contagens": {"recebidas": 1, "com_erro": 0}})

    cli, chamadas = ClienteRestGravador.criar(monkeypatch, responder)
    for _ in range(2):
        r = Sincronizador(banco, cli).rodada(["forma_pagamento"], modo="completo")
        assert r == {"resumo": {"forma_pagamento": {"enviados": 1}}, "parados": []}
    assert sum(c["metodo"] == "POST" for c in chamadas) == 2


def test_recusas_bloqueiam_confirmacao_de_inativacao_mesmo_com_http_200(monkeypatch):
    banco = Banco(":memory:")
    _salvar_vendedor(banco, "Vendedor de exemplo")
    def responder(metodo, caminho, *_):
        if metodo == "POST":
            assert caminho == "/vendedores/lotes"
            return Resposta(202, {"lote_id": "recusado"})
        return Resposta(200, {
            "lote_id": "recusado", "status": "aguardando_confirmacao", "contagens": {"recebidas": 1, "com_erro": 1},
            "erros": [{"indice": 0, "campo": "codigo", "codigo": "regra_invalida"}],
            "inativacao": {"candidatos": 1, "percentual": 1},
        })
    avisos, progresso = [], []
    cli, chamadas = ClienteRestGravador.criar(monkeypatch, responder)
    sinc = Sincronizador(banco, cli, aviso=avisos.append, ao_progresso=progresso.append)
    assert sinc.rodada(["vendedor"], modo="completo")["parados"] == ["vendedor"]
    assert progresso[-1]["status"] == "erro" and progresso[-1]["com_erro"] == 1
    assert not any("Confirme" in s for s in avisos)
    assert banco.historico()[0]["com_erro"] == 1 and len(banco.erros("recusado")) == 1
    assert not sinc.confirmar_inativacao_lote("recusado", "vendedor", "exemplo")[0]
    assert len(chamadas) == 2


def test_duplicidade_local_nao_sobrescreve_identificadores(monkeypatch):
    banco = Banco(":memory:")
    for ext in ("A", "B"):
        banco.gravar("produto", _produto_fiscal(external_id=ext))
    cli, chamadas = ClienteRestGravador.criar(monkeypatch, lambda *_: pytest.fail("não deveria consultar o ERP"))
    res = Sincronizador(banco, cli).rodada(["produto"], modo="completo")
    assert not chamadas and "código repetido" in res["motivo"] and banco.contar("produto") == 2


@pytest.mark.parametrize("modo", ["delta", "completo"])
def test_simulacao_anterior_nunca_e_enviada_nem_copiada_para_perfil_novo(tmp_path, monkeypatch, modo):
    with Banco.abrir_perfil(tmp_path, "rascunho") as banco:
        banco.gravar("forma_pagamento", {"external_id": "THA-FOR-PIX", "codigo": "PIX", "nome": "Pix"})
        cli, chamadas = ClienteRestGravador.criar(monkeypatch, lambda *_: pytest.fail("uso de rede"))
        res = Sincronizador(banco, cli).rodada(modo=modo)
        assert not res["resumo"] and "pacote atual" in res["motivo"] and not chamadas
        with Banco.abrir_perfil(tmp_path, "simulacao", rascunho=Path(banco.caminho)) as destino:
            assert not destino.contar("forma_pagamento")
        assert banco.obter("forma_pagamento", "THA-FOR-PIX")


def test_sem_vinculo_mesmo_se_identificador_do_erp_for_nulo(monkeypatch):
    banco = Banco(":memory:")
    banco.gravar("forma_pagamento", {"external_id": "PIX", "codigo": "PIX", "nome": "Pix"})
    cli, chamadas = ClienteRestGravador.criar(monkeypatch, lambda *_: Resposta(200, {
        "itens": [{"codigo": "PIX", "external_id": None}], "tem_mais": False,
    }))
    res = Sincronizador(banco, cli).rodada(["forma_pagamento"], modo="completo")
    assert "empresa de simulação vazia" in res["motivo"]
    assert [r["metodo"] for r in chamadas] == ["GET"]


def test_codigo_de_produto_que_inicia_com_prefixo_continua_valido():
    banco = Banco(":memory:")
    banco.gravar("produto", _produto_fiscal(external_id="THA-PRO-NATURAL", sku="THA-PRO-NATURAL"))
    assert not banco.simulacao_anterior()


@pytest.mark.parametrize(("cad", "campo", "valor"), [
    ("filial", "external_id", "THA-FIL-0101001"),
    ("vendedor", "external_id", "THA-VEN-001"),
    ("forma_pagamento", "external_id", "THA-FOR-CREDITO"),
    ("prazo_pagamento", "forma_external_id", "THA-FOR-PIX"),
    ("produto", "similares", "A| THA-PRO-123"),
    ("produto", "oferece_junto", "BAP-PRO-ABC|XYZ"),
    ("preco", "produto_external_id", "THA-PRO-123"),
    ("estoque", "deposito_external_id", "THA-DEP-0101001-01"),
    ("cliente", "external_id", "THA-CLI-001"),
    ("cliente", "tabela_preco_external_id", "BAP-TAB-AM1"),
])
def test_identificador_anterior_nao_se_mistura_em_nenhum_cadastro(cad, campo, valor, monkeypatch):
    from simulador.api import OperadorUnitario

    with Banco(":memory:") as banco:
        linha = {"external_id": "ATUAL", "nome": "Exemplo", campo: valor}
        banco.gravar(cad, linha)
        assert banco.simulacao_anterior()
        cli, chamadas = ClienteRestGravador.criar(monkeypatch, lambda *_: pytest.fail("envio de dado antigo"))
        op = OperadorUnitario(banco, cli)
        for operar in (lambda: op.criar(cad, linha), lambda: op.atualizar_parcial(cad, "ATUAL", linha, {"nome"}),
                       lambda: op.upsert(cad, linha), lambda: op.inativar(cad, "ATUAL")):
            with pytest.raises(ValueError, match="pacote atual"):
                operar()
        assert not chamadas


def test_primeiro_delta_dos_oito_cadastros_confere_erp_antes_de_usar_cursor(monkeypatch):
    with Banco(":memory:") as banco:
        banco.importar_pasta(RAIZ / "mockup-data")
        def handler(metodo, caminho, *_):
            assert metodo == "GET" and caminho.startswith("/filiais?")
            return Resposta(200, {"itens": [{"external_id": "0101001", "cnpj": "99999999000199"}],
                                  "tem_mais": False})
        cli, chamadas = ClienteRestGravador.criar(monkeypatch, handler)
        resultado = Sincronizador(banco, cli).rodada()
        assert not resultado["resumo"] and "empresa de simulação vazia" in resultado["motivo"]
        assert len(chamadas) == 1 and not banco.historico()


def test_recusas_no_get_de_lote_tambem_bloqueiam_confirmacao_pelo_editor_json(monkeypatch):
    from simulador import endpoints as ep
    from simulador.api import SimuladorEndpoints

    cli, chamadas = ClienteRestGravador.criar(monkeypatch, lambda *_: Resposta(200, {
        "lote_id": "recusado", "status": "aguardando_confirmacao", "contagens": {"recebidas": 7, "com_erro": 7},
    }))
    with Banco(":memory:") as banco:
        endpoints = SimuladorEndpoints(banco, cli)
        res = endpoints.executar(ep.buscar_endpoint("GET", "/v1/lotes/{id}"), params={"id": "recusado"})
        assert not res.ok and res.erro.codigo == "linhas_recusadas" and res.resposta.status == 200
        h = banco.historico()[0]
        assert h["status"] == "aguardando_confirmacao" and h["recebidas"] == 7 and h["com_erro"] == 7
        with pytest.raises(ValueError, match="recusadas"):
            endpoints.executar(ep.buscar_endpoint("POST", "/v1/lotes/{id}/confirmar-inativacao"),
                               params={"id": "recusado"}, corpo={"token_confirmacao": "exemplo"})
        assert [r["metodo"] for r in chamadas] == ["GET"]


def test_delta_de_perfil_com_produtos_recusados_ainda_confere_destino(monkeypatch):
    from simulador.banco import EnvioLote

    with Banco(":memory:") as banco:
        for cad in k.ORDEM:
            banco.gravar(cad, {"external_id": "ITEM"})
        def responder(metodo, caminho, *_):
            assert metodo == "GET" and caminho.startswith("/filiais?")
            return Resposta(200, {"itens": [{"external_id": "outro", "cnpj": "11222333000181"}],
                                  "tem_mais": False})
        cli, chamadas = ClienteRestGravador.criar(monkeypatch, responder)
        banco.gravar("filial", {"external_id": "0101001", "cnpj": "11222333000181"})
        reg = {"external_id": "ITEM", "alterado_em": k.agora_utc()}
        envio = EnvioLote("chave-1", "envio-1", {"registros": [reg]})
        assert banco.preparar_envio(cli.destino, "produto", envio, None)
        banco.confirmar_envio(cli.destino, "produto", envio.chave, "lote-A")
        banco.encerrar_envio(cli.destino, "produto", envio, recusado=False, resultado={
            "lote_id": "lote-A", "status": "aguardando_confirmacao",
            "contagens": {"recebidas": 1, "com_erro": 1}, "erros": [{"indice": 0}],
        })
        assert banco.primeira_carga(cli.destino)
        saida = Sincronizador(banco, cli).rodada()
        assert not saida["resumo"] and "empresa de simulação vazia" in saida["motivo"]
        assert [c["metodo"] for c in chamadas] == ["GET"]
        banco.registrar_lote("produto", {"lote_id": "outro", "status": "concluido", "contagens": {"com_erro": 0}})
        assert banco.primeira_carga(cli.destino)


@pytest.mark.parametrize("situacao,contagens,erros,esperado", [
    ("concluido", {"com_erro": 7, "recebidas": 7}, [], 7),
    ("falhou", {}, [], 0),
    ("falhou", {}, [{"indice": 0}, {"indice": 1}], 2),
    ("concluido_com_erros", {}, [], 0),
])
def test_editor_nao_confunde_sucesso_http_com_lote_valido(monkeypatch, situacao, contagens, erros, esperado):
    from simulador import endpoints as ep
    from simulador.api import SimuladorEndpoints

    cli, chamadas = ClienteRestGravador.criar(monkeypatch, lambda *_: Resposta(200, {
        "status": situacao, "contagens": contagens, "erros": erros,
    }))
    with Banco(":memory:") as banco:
        endpoints = SimuladorEndpoints(banco, cli)
        res = endpoints.executar(ep.buscar_endpoint("GET", "/v1/lotes/{id}"), params={"id": "lote-teste"})
        assert not res.ok and res.resposta.status == 200
        h = banco.historico()[0]
        assert h["status"] in ("falhou", "concluido_com_erros") and h["com_erro"] == esperado
        assert banco.lote_com_recusas("lote-teste")
        assert len(chamadas) == 1


def test_falha_de_rede_na_conferencia_para_a_carga_sem_exibir_a_excecao(monkeypatch):
    def responder(metodo, *_):
        assert metodo == "GET"
        raise ErroRede("detalhe interno")

    with Banco(":memory:") as banco:
        banco.gravar("filial", {"external_id": "0101001", "cnpj": "11222333000181"})
        cli, chamadas = ClienteRestGravador.criar(monkeypatch, responder)
        erro = Sincronizador(banco, cli).rodada(["filial"], modo="completo")
        assert len(chamadas) == 1 and not erro["resumo"]
        assert "Falha de conexão" in erro["motivo"] and "detalhe interno" not in erro["motivo"]
