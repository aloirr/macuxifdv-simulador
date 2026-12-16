"""A mesma foto do estoque no imediato e no lote. Rejeições sobrevivem aos cursores."""
from collections import Counter
from uuid import uuid4

import pytest

from simulador import contrato as k
from simulador.api import OperadorUnitario, Resposta, Sincronizador
from simulador.banco import Banco
from simulador.saldos import identificador, marco


class Receptor:
    destino = "laboratorio"

    def __init__(self):
        self.corte = None
        self.rejeitar = set()
        self.envios = []
        self.consultas = []
        self.itens = []
        self.omitir = False
        self.obsoletas = 0
        self.lidos = 0

    def cursor(self, cad):
        return Resposta(200, {"cursor": self.corte})

    def listar_delta(self, cad, **params):
        assert cad == "estoque" and params["incluir_inativos"]
        self.consultas.append(params)
        return Resposta(200, {"itens": self.itens, "tem_mais": False})

    def enviar(self, corpo, idem):
        self.envios.append(corpo)
        return Resposta(202, {"lote_id": str(len(self.envios))})

    def lote(self, lid, limite_erros=100):
        self.lidos += 1
        corpo = self.envios[int(lid)-1]
        regs = corpo["registros"]
        falhas = [{"indice": i, "external_id": r["external_id"], "reprocessavel": True}
                  for i, r in enumerate(regs) if r["external_id"] in self.rejeitar]
        if not self.obsoletas:
            for reg in regs:
                if reg["external_id"] not in self.rejeitar and (not self.corte or marco(reg) > marco(self.corte)):
                    self.corte = {c: reg[c] for c in ("alterado_em", "external_id")}
        return Resposta(200, {
            "lote_id": lid, "status": "concluido_com_erros" if falhas else "concluido",
            "contagens": {"recebidas": len(regs), "com_erro": len(falhas), "obsoletas": self.obsoletas},
            "cursor": self.corte, "erros": [] if self.omitir else falhas[:limite_erros],
            "erros_omitidos": max(0, len(falhas) - limite_erros),
        })

    def ids(self):
        return [r["external_id"] for e in self.envios for r in e["registros"]]


def deposito(ext, produto="P1", filial="F1", saldo="4"):
    return dict(external_id=ext, produto_external_id=produto, filial_external_id=filial,
                deposito_external_id="D"+ext, saldo=saldo)


def preparar(b, cad, n):
    linhas = []
    for i in range(1, n+1):
        ext = f"L{i:04d}"
        reg = deposito(ext, produto=ext) if cad == "estoque" else dict(external_id=ext, nome=ext)
        linhas.append(dict(reg, alterado_em="2026-01-01T00:00:00.000Z"))
    b.importar_linhas(cad, linhas)
    return linhas


def sincronizar(banco, receptor, cad, modo="delta", espera=10):
    sinc = Sincronizador(banco, receptor, aviso=lambda _: None, espera_lote_s=0, tempo_max_lote_s=espera)
    return sinc.rodada([cad], modo=modo)


@pytest.mark.parametrize("cad", ["vendedor", "estoque"])
@pytest.mark.parametrize("posicao", [1, 11])
def test_uma_recusa_persiste_sem_repetir_no_lote_seguinte(monkeypatch, tmp_path, cad, posicao):
    monkeypatch.setattr(k, "LIMITE_REGISTROS_LOTE", 11)
    erp = Receptor()
    erp.rejeitar = {f"L{posicao:04d}"}
    with Banco(tmp_path / "pendencias.db") as b:
        linhas = preparar(b, cad, 12)
        res = sincronizar(b, erp, cad)
        assert res["parados"] == [cad] and res["resumo"][cad]["enviados"] == 12
        assert erp.ids() == [r["external_id"] for r in linhas]
        assert erp.envios[-1]["cursor"]["external_id"] == ("L0010" if posicao == 11 else "L0011")
    with Banco(tmp_path / "pendencias.db") as b:
        assert b.pendentes(cad, erp.corte, destino=erp.destino) == 1
        assert b.pendentes(cad, erp.corte, destino="outra") == 0
        erp.obsoletas = 1
        assert sincronizar(b, erp, cad)["parados"] == [cad]
        erp.rejeitar.clear()
        assert sincronizar(b, erp, cad)["parados"] == [cad]
        assert b.pendentes(cad, erp.corte, destino=erp.destino) == 1
        erp.obsoletas = 0
        b.gravar(cad, dict(linhas[posicao-1], **({"saldo": "7"} if cad == "estoque" else {"nome": "Corrigido"})))
        assert sincronizar(b, erp, cad)["parados"] == []
        assert erp.ids()[-1] == f"L{posicao:04d}"
        assert b.pendentes(cad, erp.corte, destino=erp.destino) == 0


@pytest.mark.parametrize("cad", ["vendedor", "estoque"])
@pytest.mark.parametrize("modo", ["delta", "completo"])
def test_retomada_de_parte_nao_muda_modo_nao_pula_linha(monkeypatch, tmp_path, cad, modo):
    monkeypatch.setattr(k, "LIMITE_REGISTROS_LOTE", 11)
    erp = Receptor()
    caminho = tmp_path / "retomar.db"
    with Banco(caminho) as b:
        linhas = preparar(b, cad, 23)
        with b.con:
            b.con.execute("INSERT INTO pendencias_envio VALUES (?,?,?,?)",
                          (erp.destino, cad, identificador(cad, linhas[11]), "2026-02-02T00:00:00.000Z"))
        assert sincronizar(b, erp, cad, modo, espera=0)["parados"] == [cad]
        assert len(erp.envios) == 1
    with Banco(caminho) as b:
        outro = "completo" if modo == "delta" else "delta"
        assert sincronizar(b, erp, cad, outro)["parados"] == [cad]
        assert erp.lidos == 0 and len(erp.envios) == 1
        assert sincronizar(b, erp, cad, modo)["parados"] == []
        assert erp.ids() == [r["external_id"] for r in linhas]
        if modo == "completo":
            sessoes = [e["sessao"] for e in erp.envios]
            assert len({s["id"] for s in sessoes}) == 1
            assert [(s["parte"], s["ultimo"]) for s in sessoes] == [(1, False), (2, False), (3, True)]


def test_retomada_em_pagina_com_mais_de_cem_erros(tmp_path):
    erp = Receptor()
    with Banco(tmp_path / "erros.db") as b:
        erp.rejeitar = {r["external_id"] for r in preparar(b, "vendedor", 115)}
        erp.omitir = True
        assert sincronizar(b, erp, "vendedor")["parados"] == ["vendedor"]
        assert b.ler_envio(erp.destino, "vendedor").corpo is not None
        erp.omitir = False
        assert sincronizar(b, erp, "vendedor")["parados"] == ["vendedor"]
        assert erp.lidos == 4 and len(erp.envios) == 1
        assert len(b._pendencias(erp.destino, "vendedor")) == 115


def test_conferencia_unica_mesmo_com_varias_partes_e_vinculo_sobrevive_reabertura(monkeypatch, tmp_path):
    monkeypatch.setattr(k, "LIMITE_REGISTROS_LOTE", 1)
    erp = Receptor()
    caminho = tmp_path / "grupos.db"
    with Banco(caminho) as b:
        for prod in ("P1", "P2", "P3"):
            for letra in ("A", "Z"):
                b.gravar("estoque", deposito(letra+prod, produto=prod))
        erp.itens = [deposito("ZP1")]
        assert not sincronizar(b, erp, "estoque")["parados"]
        assert len(erp.consultas) == 1 and erp.ids() == ["ZP1", "AP2", "AP3"]
        assert [reg["saldo"] for e in erp.envios for reg in e["registros"]] == [8, 8, 8]
        with b.con:
            b.con.execute("DELETE FROM saldo_vinculo WHERE produto='P1'")
        assert not sincronizar(b, erp, "estoque")["parados"]
        assert len(erp.consultas) == 2 and len(erp.envios) == 3
    with Banco(caminho) as b:
        assert b.vinculos_estoque(erp.destino)[("F1", "P1")] == "ZP1"
        assert not sincronizar(b, erp, "estoque")["parados"]
        assert len(erp.consultas) == 2 and len(erp.envios) == 3
        b.excluir("estoque", "ZP1")
        with pytest.raises(ValueError):
            b.gravar_manual("estoque", deposito("ZP1", "P2"), None)
        with pytest.raises(ValueError):
            b.importar_linhas("estoque", [deposito("AP1", "P2")])
        assert not sincronizar(b, erp, "estoque")["parados"] and len(erp.envios) == 3
        b.inativar("estoque", "AP1")
        assert not sincronizar(b, erp, "estoque")["parados"]
        assert erp.ids()[-1] == "ZP1" and erp.envios[-1]["registros"][0]["saldo"] == 0


def test_relogio_igual_protege_edicao_apos_cursor(monkeypatch):
    monkeypatch.setattr(k, "agora_utc", lambda: "2026-12-01T00:00:00.000Z")
    erp = Receptor()
    with Banco(":memory:") as b:
        b.importar_linhas("estoque", [deposito("Z"), deposito("A")])
        assert not sincronizar(b, erp, "estoque")["parados"]
        b.gravar("estoque", deposito("Z", saldo="6"))
        assert not sincronizar(b, erp, "estoque")["parados"]
        b.inativar("estoque", "A")
        assert not sincronizar(b, erp, "estoque")["parados"]
        assert erp.ids() == ["A", "A", "A"]
        assert [e["registros"][0]["saldo"] for e in erp.envios] == [8, 10, 6]


def test_estoque_unitario_reserva_o_codigo_estavel_mesmo_se_abriu_por_outro_deposito():
    class Api:
        destino = "erp-teste"

        def obter_unitario(self, cad, chave):
            return Resposta(200, {"id": str(uuid4())})

        def consultar_saldo(self, **ids):
            return Resposta(200, {"itens": []})

        def criar_unitario(self, cad, payload):
            assert payload["external_id"] == "A"
            assert payload["saldo"] == 8
            return Resposta(201, payload)

    with Banco(":memory:") as b:
        b.importar_linhas("estoque", [deposito("Z"), deposito("A")])
        assert OperadorUnitario(b, Api()).criar("estoque", deposito("Z"))[0]
        assert b.vinculos_estoque(Api.destino)[("F1", "P1")] == "A"


def test_pendencias_em_varias_partes_nao_ficam_para_tras(monkeypatch):
    monkeypatch.setattr(k, "LIMITE_REGISTROS_LOTE", 11)
    erp = Receptor()
    with Banco(":memory:") as b:
        linhas = preparar(b, "vendedor", 29)
        erp.corte = dict(alterado_em="2026-01-02T00:00:00.000Z", external_id="Z")
        with b.con:
            b.con.executemany("INSERT INTO pendencias_envio VALUES (?,?,?,?)",
                              ((erp.destino, "vendedor", r["external_id"], r["alterado_em"]) for r in linhas))
        erp.rejeitar = {"L0011"}
        res = sincronizar(b, erp, "vendedor")
        assert res["parados"] == ["vendedor"]
        assert Counter(erp.ids()) == Counter(r["external_id"] for r in linhas)
        assert b.pendentes("vendedor", erp.corte, destino=erp.destino) == 1


@pytest.mark.parametrize("cad", ["vendedor", "estoque"])
@pytest.mark.parametrize("em_voo", [True, False])
def test_edicao_depois_de_reenvio_supera_versao_transmitida(tmp_path, monkeypatch, cad, em_voo):
    monkeypatch.setattr(k, "agora_utc", lambda: "2026-01-01T00:00:00.000Z")
    erp = Receptor()
    erp.rejeitar = {"L0002"}
    caminho = tmp_path / "relogio.db"
    with Banco(caminho) as b:
        linhas = preparar(b, cad, 12)
        assert sincronizar(b, erp, cad)["parados"] == [cad]
        erp.rejeitar.clear()
        assert sincronizar(b, erp, cad, espera=0 if em_voo else 10)["parados"] == ([cad] if em_voo else [])
    with Banco(caminho) as b:
        b.gravar(cad, dict(linhas[0], **({"nome": "Outra versão"} if cad == "vendedor" else {"saldo": "9"})))
        assert sincronizar(b, erp, cad)["parados"] == []
        assert erp.ids()[-2:] == ["L0002", "L0001"]
        assert erp.corte["alterado_em"] == "2026-01-01T00:00:00.002Z"
        assert b.pendentes(cad, erp.corte, destino=erp.destino) == 0


@pytest.mark.parametrize("mudanca", [
    {"erros": [None]}, {"erros": {"indice": 0}}, {"contagens": ["1"]},
    {"contagens": {"recebidas": 2}}, {"contagens": {"com_erro": False}},
    {"erros": [{"indice": True}]}, {"lote_id": "outro"},
    {"erros": [{"indice": 0, "external_id": "L0002"}]},
])
def test_resultado_incoerente_preserva_o_lote_e_retoma_so_por_consulta(tmp_path, monkeypatch, mudanca):
    erp = Receptor()
    with Banco(tmp_path / "conferencia.db") as b:
        preparar(b, "vendedor", 3)
        original = erp.lote

        def retorno(lid):
            resposta = original(lid)
            return Resposta(200, {**resposta.json, **mudanca})

        with monkeypatch.context() as ajuste:
            ajuste.setattr(erp, "lote", retorno)
            assert sincronizar(b, erp, "vendedor")["parados"] == ["vendedor"]
            assert b.ler_envio(erp.destino, "vendedor").corpo is not None
        assert sincronizar(b, erp, "vendedor")["parados"] == []
        assert len(erp.envios) == 1 and erp.lidos == 2



def test_recusa_na_primeira_parte_nao_conclui_carga_completa(monkeypatch):
    monkeypatch.setattr(k, "LIMITE_REGISTROS_LOTE", 20)
    with Banco(":memory:") as banco:
        erp = Receptor()
        linhas = preparar(banco, "vendedor", 21)
        erp.rejeitar = {linhas[0]["external_id"]}
        res = sincronizar(banco, erp, "vendedor", modo="completo")
        assert res["parados"] == ["vendedor"]
        assert len(erp.envios) == 1 and not erp.envios[0]["sessao"]["ultimo"]
        assert len(erp.ids()) == 20
        assert banco.historico()[0]["com_erro"] == 1
