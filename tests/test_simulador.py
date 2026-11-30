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
    reg, erros = k.para_registro("cliente", {"external_id": "C1", "ativo": "1", "razao_social": "X", "filial_external_id": "F1",
                                             "limite_credito_cents": "1500", "formas_pagamento": "BOLETO|PIX", "endereco_cidade": "Manaus", "documento": "529.982.247-25"})
    assert erros == []
    assert reg["formas_pagamento"] == ["BOLETO", "PIX"] and reg["endereco"] == {"cidade": "Manaus"} and reg["documento"] == "52998224725"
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
    """Dublê da /v1/entrada: guarda o cursor por cadastro e conclui todo lote."""
    destino = "erp-falso"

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


def test_catalogo_no_entra_antes_do_produto_na_ordem():
    assert k.ORDEM.index("catalogo_no") < k.ORDEM.index("produto")
    assert k.colunas("catalogo_no") == ["external_id", "ativo", "alterado_em", "codigo", "nome", "pai_external_id", "nivel", "ordem"]


def test_catalogo_no_converte_e_confere():
    reg, erros = k.para_registro("catalogo_no", {"external_id": "THA-CAT-A", "ativo": "1", "alterado_em": "2026-11-30T12:00:00.000Z", "codigo": "A", "nome": "Freios",
                                                "pai_external_id": "", "nivel": "1", "ordem": "0"})
    assert erros == []
    assert reg == {"external_id": "THA-CAT-A", "ativo": True, "alterado_em": "2026-11-30T12:00:00.000Z", "codigo": "A", "nome": "Freios", "nivel": 1, "ordem": 0}
    reg, erros = k.para_registro("catalogo_no", {"external_id": "THA-CAT-A/B", "codigo": "B", "nome": "Pastilhas", "pai_external_id": "THA-CAT-A", "nivel": "2", "ordem": "3"})
    assert erros == [] and reg["pai_external_id"] == "THA-CAT-A" and reg["nivel"] == 2 and reg["ordem"] == 3


@pytest.mark.parametrize("campo, valor", [("nivel", "0"), ("nivel", "9"), ("ordem", "-1"), ("codigo", "X" * 61), ("nome", "X" * 121), ("pai_external_id", "X" * 201), ("nivel", "")])
def test_catalogo_no_recusa_fora_dos_tetos(campo, valor):
    linha = {"external_id": "N1", "codigo": "C", "nome": "N", "nivel": "1", "ordem": "0", campo: valor}
    _, erros = k.para_registro("catalogo_no", linha)
    assert any(e.startswith(campo) for e in erros), erros
    assert valor not in "".join(erros) or valor == ""  # o erro não ecoa o valor


def test_produto_monta_referencias_e_oferece_junto():
    reg, erros = k.para_registro("produto", {
        "external_id": "P1", "sku": "S1", "nome": "N", "unidade": "UN", "catalogo_no_external_id": "THA-CAT-A/B", "categoria": "Freios", "marca_codigo": "BAP01",
        "aplicacao": "Gol 1.0 2010 a 2014", "referencia_1": "123", "marca_referencia_1": "Bosch", "referencia_3": "789", "marca_referencia_3": "Cobreq",
        "oferece_junto": "THA-PRO-A|THA-PRO-B"})
    assert erros == []
    assert reg["catalogo_no_external_id"] == "THA-CAT-A/B" and reg["categoria"] == "Freios" and reg["marca_codigo"] == "BAP01" and reg["aplicacao"] == "Gol 1.0 2010 a 2014"
    assert reg["referencias"] == [{"marca_nome": "Bosch", "codigo": "123"}, {"marca_nome": "Cobreq", "codigo": "789"}]
    assert reg["oferece_junto"] == ["THA-PRO-A", "THA-PRO-B"]
    assert not any(c.startswith(("referencia_", "marca_referencia_")) for c in reg)


def test_produto_sem_catalogo_continua_valido_e_sem_arrays():
    reg, erros = k.para_registro("produto", {"external_id": "P2", "sku": "S2", "nome": "N", "unidade": "UN"})
    assert erros == [] and "referencias" not in reg and "oferece_junto" not in reg and "catalogo_no_external_id" not in reg


@pytest.mark.parametrize("campo, valor", [("categoria", "X" * 81), ("marca_codigo", "X" * 31), ("referencia_2", "X" * 31), ("catalogo_no_external_id", "X" * 201)])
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
    assert {"catalogo_no_external_id", "categoria", "marca_codigo", "aplicacao", "oferece_junto", "referencia_1", "marca_referencia_3"} <= cols
    b.con.execute("UPDATE produto SET categoria='Freios', catalogo_no_external_id='THA-CAT-FREIOS' WHERE external_id='P1'")
    b.con.commit()
    csv_antigo = tmp_path / "produto.csv"
    csv_antigo.write_text("external_id;ativo;alterado_em;sku;nome;unidade;ean;marca;ncm;cest\nP1;1;;S1;Nome;UN;;BAP;87089990;0107500\n", encoding="utf-8-sig")
    assert b.importar_csv("produto", csv_antigo)["iguais"] == 1
    p1 = b.linhas("produto")[0]
    assert p1["categoria"] == "Freios" and p1["catalogo_no_external_id"] == "THA-CAT-FREIOS"


def test_gerador_monta_a_arvore_do_catalogo():
    g = _carregar_gerador()
    assert g.id_no(["Freios e Suspensão", "Sistema/Hidráulico"]) == "THA-CAT-FREIOS-E-SUSPENSAO/SISTEMA-HIDRAULICO"
    assert len(g.id_no(["X" * 150, "Y" * 150])) == 200
    base = [
        {"CODIGO_BAP": "A1", "CATEGORIA": "Freios", "SISTEMA": "Disco", "FAMILIA": "Pastilha", "LINHA": "Linha Leve", "DESCRICAO": "Pastilha A1"},
        {"CODIGO_BAP": "A2", "CATEGORIA": "Freios", "SISTEMA": "Disco", "FAMILIA": "Disco", "LINHA": "Linha Leve", "DESCRICAO": "Disco A2"},
        {"CODIGO_BAP": "B1", "CATEGORIA": "Motor", "SISTEMA": "", "FAMILIA": "Ignorada", "DESCRICAO": "Sem sistema"},
        {"CODIGO_BAP": "C1", "DESCRICAO": "Sem catálogo"},
    ]
    produtos, nos = g.montar_produtos_e_nos(base)
    ids = [n["external_id"] for n in nos]
    assert ids == sorted(ids) and len(ids) == len(set(ids)) == 7  # Freios, Disco, 2 famílias, 2 linhas e Motor
    por_id = {n["external_id"]: n for n in nos}
    for n in nos:
        assert not n["pai_external_id"] or ids.index(n["pai_external_id"]) < ids.index(n["external_id"])
        assert int(n["nivel"]) == (1 if not n["pai_external_id"] else int(por_id[n["pai_external_id"]]["nivel"]) + 1)
    assert por_id["THA-CAT-MOTOR"]["nivel"] == "1" and por_id["THA-CAT-MOTOR"]["pai_external_id"] == ""
    assert {n["ordem"] for n in nos if n["pai_external_id"] == "THA-CAT-FREIOS/DISCO"} == {"0", "1"}
    p = {x["sku"]: x for x in produtos}
    assert p["A1"]["catalogo_no_external_id"] == "THA-CAT-FREIOS/DISCO/PASTILHA/LINHA-LEVE" and p["A1"]["categoria"] == "Freios"
    assert p["B1"]["catalogo_no_external_id"] == "THA-CAT-MOTOR" and p["C1"]["catalogo_no_external_id"] == ""
    for ln in nos:
        assert k.para_registro("catalogo_no", ln)[1] == []


def test_gerador_separa_referencias_e_oferece_junto():
    g = _carregar_gerador()
    real = "REFERENCIAS CRUZADAS - AMPRI: 24125, TRW: 16900255S, NAKATA: NCDH50002, CÓD. ORIGINAL: 16151141S; INDISA: CX450255"
    assert g.parse_referencias(real) == [("AMPRI", "24125"), ("TRW", "16900255S"), ("NAKATA", "NCDH50002")]
    assert g.parse_referencias("REFERENCIAS CRUZADAS - CÓD. ORIGINAL: 46450678 / 46540679 / 51787666; INDISA: CX350162") == [("CÓD. ORIGINAL", "46450678"), ("INDISA", "CX350162")]
    assert g.parse_referencias("REFERENCIAS CRUZADAS - NAKATA: NCDH 10002, SEM CODIGO:, : 55, LONGA: " + "9" * 31) == [("NAKATA", "NCDH 10002")]
    assert g.parse_referencias(None) == [] and g.parse_referencias("") == []
    existentes = {"THA-PRO-A", "THA-PRO-B", "THA-PRO-C", "THA-PRO-D", "THA-PRO-E"}
    assert g.parse_oferece_junto("A, B / Z; C D E", existentes, "THA-PRO-E") == ["THA-PRO-A", "THA-PRO-B", "THA-PRO-C"]
    assert g.parse_oferece_junto("E;A;A", existentes, "THA-PRO-E") == ["THA-PRO-A"]
    produtos, _ = g.montar_produtos_e_nos([
        {"CODIGO_BAP": "A", "CATEGORIA": "Freios", "REFERENCIAS_CRUZADAS": "REFERENCIAS CRUZADAS - BOSCH: 1; TRW: 2", "OFERECA_JUNTO": "B,Z", "APLICACAO": "  Gol   1.0 " + "x" * 3000},
        {"CODIGO_BAP": "B", "CATEGORIA": "Freios"}])
    a = produtos[0]
    assert (a["referencia_1"], a["marca_referencia_1"], a["referencia_2"], a["marca_referencia_2"]) == ("1", "BOSCH", "2", "TRW") and "referencia_3" not in a
    assert a["oferece_junto"] == "THA-PRO-B" and a["aplicacao"].startswith("Gol 1.0 x") and len(a["aplicacao"]) == 2000
    assert k.para_registro("produto", a)[1] == []


def test_massa_do_catalogo_respeita_o_contrato_e_os_tetos():
    import csv
    pasta = RAIZ / "mockup-data"
    ler = lambda n: list(csv.DictReader(open(pasta / f"{n}.csv", encoding="utf-8-sig"), delimiter=";"))
    nos, produtos = ler("catalogo_no"), ler("produto")
    assert nos and produtos
    ids_nos = [n["external_id"] for n in nos]
    assert len(ids_nos) == len(set(ids_nos))
    posicao = {e: i for i, e in enumerate(ids_nos)}
    assert ids_nos == sorted(ids_nos)  # a ordem do envio (alterado_em igual, depois external_id) põe o pai antes do filho
    for n in nos:
        assert k.para_registro("catalogo_no", n)[1] == [], n["external_id"]
        assert 1 <= len(n["external_id"]) <= 200 and 1 <= int(n["nivel"]) <= k.NIVEL_MAXIMO_CATALOGO and int(n["ordem"]) >= 0
        if n["pai_external_id"]:
            assert n["pai_external_id"] in posicao and posicao[n["pai_external_id"]] < posicao[n["external_id"]], n["external_id"]
            assert int(n["nivel"]) == int(nos[posicao[n["pai_external_id"]]]["nivel"]) + 1
        else:
            assert n["nivel"] == "1"
    existentes = {p["external_id"] for p in produtos}
    com_no = 0
    for p in produtos:
        reg, erros = k.para_registro("produto", p)
        assert erros == [], p["external_id"]
        if p["catalogo_no_external_id"]:
            com_no += 1
            assert p["catalogo_no_external_id"] in posicao, p["external_id"]
        juntos = [x for x in p["oferece_junto"].split("|") if x]
        assert len(juntos) <= k.MAX_OFERECE_JUNTO and set(juntos) <= existentes and p["external_id"] not in juntos
        assert len(reg.get("referencias", [])) <= k.MAX_REFERENCIAS and len(p["aplicacao"]) <= 2000
    assert com_no == len(produtos)  # todo produto da massa tem nó


def test_aba_dados_mostra_alterado_em_na_hora_local():
    from simulador import contrato as k
    exibido = k.valor_exibido("alterado_em", "2026-11-30T13:54:01.473Z")
    assert "T" not in exibido and "Z" not in exibido
    assert exibido.startswith(("30/11/2026", "29/11/2026", "01/12/2026"))
    assert k.valor_exibido("codigo", "0101001") == "0101001"
    assert k.valor_exibido("alterado_em", None) == ""
