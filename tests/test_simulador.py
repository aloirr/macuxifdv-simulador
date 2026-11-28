import json
from pathlib import Path

from simulador import contrato as k
from simulador.api import Resposta, Sincronizador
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
