"""Testes do novo campo tabela_preco_external_id e do motor 1-clique BAP Central (100% dados fictícios)."""
from __future__ import annotations

import gzip
import json
import sqlite3
from pathlib import Path

import pytest

from simulador import contrato as k
from simulador.api import ClienteApi, Resposta
from simulador.banco import Banco
from simulador.bapcentral import SincronizadorBapCentral, extrair_bap_central, gravar_pacote_vm


def _gravar_gz(arquivo: Path, linhas: list[str]) -> None:
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(arquivo, "wt", encoding="utf-8", newline="") as f:
        f.write("\n".join(linhas) + "\n")


def _criar_pasta_bap_ficticia(raiz: Path) -> Path:
    dados = raiz / "RELATORIOS" / "DADOS"
    dados.mkdir(parents=True, exist_ok=True)

    _gravar_gz(dados / "ftTabelaPreco.csv.gz", [
        "DA1_FILIAL;DA1_FILIAL;DA1_CODTAB;DA1_CODPRO;B1_DESC;DA1_PRCVEN",
        "s;s;s;s;s;f",
        "40101002;0101002;AM1;SKU001;FILTRO FICTICIO 01;~i:49.90",
        "40101005;0101005;PA1;SKU001;FILTRO FICTICIO 01;52.50",
    ])
    _gravar_gz(dados / "ftEstoqueBap.csv.gz", [
        "B2_FILIAL;ID_PRODUTO;CONCAT;B2_FILIAL_ORIGINAL;B2_LOCAL;B2_COD;B1_DESC;B2_QATU;B2_RESERVA;B2_QPEDVEN;B2_CM1;B2_VATU1",
        "s;s;s;s;s;s;s;f;f;f;f;f",
        "40101002;1;x;0101002;01;SKU001;FILTRO FICTICIO 01;~i:35;0;0;10;350",
    ])
    _gravar_gz(dados / "ftNCC.csv.gz", [
        "E1_FILIAL;E1_PREFIXO;E1_NUM;E1_PARCELA;E1_TIPO;E1_CLIENTE;E1_LOJA;E1_NOMCLI;E1_EMISSAO;E1_VENCTO;E1_VENCREA;E1_VALOR;E1_SALDO",
        "s;s;s;s;s;s;s;s;s;s;s;f;f",
        "0101002;1;9001;1;NCC;000001;01;OFICINA FICTICIA 1;01/11/2026;01/12/2026;01/12/2026;150.00;150.00",
    ])
    _gravar_gz(dados / "dClientesBap.csv.gz", [
        "Limite;Saldo Disponivel;Valores em aberto;Valor  em atraso;A1_FILIAL;A1_COD;A1_LOJA;A1_NOME;A1_NREDUZ;A1_CGC;A1_INSCR;A1_SUFRAMA;A1_VEND;A1_TABELA;A1_COND;A1_EST;A1_COD_MUN;A1_MUN;A1_CEP;A1_END;A1_BAIRRO;A1_COMPLEM;A1_DDD;A1_TEL;A1_EMAIL;A1_MSBLQL;STATUS",
        "f;f;f;f;s;s;s;s;s;s;s;s;s;s;s;s;s;s;s;s;s;s;s;s;s;s;s",
        "5000.00;3500.00;1500.00;0;0101;000001;01;OFICINA FICTICIA 1 LTDA;OFICINA 1;11222333000181;ISENTO;123456789;000101;AM1;016;AM;02603;MANAUS;69000000;AV FICTICIA, 100;CENTRO;SALA 1;92;999990001;cli1@exemplo.invalid;2;ATIVO",
        "2000.00;2000.00;0;0;0101;000002;01;AUTO CENTER FICTICIO 2 LTDA;AUTO 2;70000001000111;; ;000101;MAN;001;AM;02603;MANAUS;69010000;RUA FICTICIA 50;FLORES;;92;999990002;cli2@exemplo.invalid;2;ATIVO",
    ])
    _gravar_gz(dados / "ftPedidos.csv.gz", [
        "D2FILIAL;D2_FILIAL;D2_CLIENTE;C5_VEND1;D2_EMISSAO;C5_CONDPAG;D2_DOC;D2_COD;D2_PEDIDO;D2_SERIE;PRECO_TABELA;PRECO_VENDA;D2_QUANT;VALOR TOTAL;TIPO;STATUS VENDA",
        "s;s;s;s;s;s;s;s;s;s;f;f;f;f;s;s",
        "0101002;0101002;000001;000101;15-11-2026;016;000001234;SKU001;000501;1;49.90;45.00;2;90.00;VND;CONCLUIDO",
    ])
    _gravar_gz(dados / "ftTitulos.csv.gz", [
        "E1_FILIAL;E1_CLIENTE;E1_LOJA;E1_EMISSAO;E1_VENCREA;E1_PREFIXO;E1_NUM;E1_PARCELA;E1_TIPO;E1_VALOR;E1_SALDO;ATRASO",
        "s;s;s;s;s;s;s;s;s;f;f;i",
        "0101002;000001;01;15/11/2026;15/12/2026;1;000001234;1;NF;90.00;90.00;5",
    ])

    (raiz / "RELATORIOS" / "COORDENADAS_CLIENTES.json").write_text(
        json.dumps({"000001-01": {"LATITUDE": -3.119028, "LONGITUDE": -60.021731}}),
        encoding="utf-8",
    )
    (raiz / "planner_config.json").write_text(
        json.dumps({
            "pessoas": [
                {"cod_protheus": "000001", "nome": "Gerente Ficticio", "cargo": "GERENTE", "uf_base": "AM", "responde_a": "", "ativo": True},
                {"cod_protheus": "", "nome": "Supervisor Sem Codigo", "cargo": "SUPERVISOR", "uf_base": "AM", "responde_a": "Gerente Ficticio", "ativo": True},
                {"cod_protheus": "000101", "nome": "Vendedor Ficticio 101", "cargo": "VENDEDOR", "uf_base": "AM", "responde_a": "Supervisor Sem Codigo", "ativo": True},
            ]
        }),
        encoding="utf-8",
    )
    return raiz


def test_cliente_aceita_tabela_preco_e_migracao_aditiva(tmp_path: Path):
    arq = tmp_path / "antigo.sqlite3"
    # Cria banco antigo sem tabela_preco_external_id
    con = sqlite3.connect(arq)
    con.execute("CREATE TABLE cliente (external_id TEXT PRIMARY KEY, ativo TEXT, alterado_em TEXT, razao_social TEXT, filial_external_id TEXT, limite_credito_cents TEXT)")
    con.execute("INSERT INTO cliente VALUES ('000001-01', '1', '2026-11-01T00:00:00.000Z', 'Cliente Antigo', '0101001', '10000')")
    con.commit()
    con.close()

    banco = Banco(arq)
    cols = {r["name"] for r in banco.con.execute("PRAGMA table_info(cliente)")}
    assert {"tabela_preco_external_id", "telefone", "email", "latitude", "longitude", "observacao"} <= cols

    reg, erros = k.para_registro("cliente", {
        "external_id": "000002-01", "ativo": "1", "razao_social": "Oficina Teste Ltda",
        "filial_external_id": "0101001", "tabela_preco_external_id": "AM1",
        "limite_credito_cents": "50000", "telefone": "92999990001", "email": "teste@exemplo.invalid",
        "latitude": "-3.119", "longitude": "-60.021", "observacao": "Cliente com tabela",
    })
    assert erros == []
    assert reg["tabela_preco_external_id"] == "AM1"
    assert reg["telefone"] == "92999990001"


def test_extrair_bap_central_e_pacote_vm_fora_do_repo(tmp_path: Path):
    import re
    pasta = _criar_pasta_bap_ficticia(tmp_path / "bapcentral_fake")
    ext = extrair_bap_central(pasta)
    assert ext.avisos == []
    assert len(ext.cadastros["filial"]) == 7
    assert len(ext.cadastros["preco"]) == 2
    assert len(ext.cadastros["estoque"]) == 1
    assert len(ext.cadastros["cliente"]) == 2

    # 100% dos clientes com chave natural limpa e tabela_preco_external_id válido (incluindo apelido legado MAN -> AM1)
    clis = {c["external_id"]: c for c in ext.cadastros["cliente"]}
    assert clis["000001-01"]["tabela_preco_external_id"] == "AM1"
    assert clis["000002-01"]["tabela_preco_external_id"] == "AM1"
    assert clis["000001-01"]["filial_external_id"] == "0101002"
    assert clis["000001-01"]["vendedor_external_id"] == "000101"
    assert clis["000001-01"]["credito_devolucao_cents"] == "15000"
    assert clis["000001-01"]["endereco_principal_codigo_municipio"] == "1302603"
    assert clis["000001-01"]["latitude"].startswith("-3.119")

    # Chaves naturais limpas em preços, estoque, pedidos, notas, títulos e hierarquia
    assert ext.cadastros["preco"][0]["external_id"] == "0101002-AM1-SKU001-UN"
    assert ext.cadastros["preco"][0]["tabela_external_id"] == "AM1"
    assert ext.cadastros["estoque"][0]["deposito_external_id"] == "0101002-01"
    assert ext.cadastros["estoque"][0]["external_id"] == "0101002-01-SKU001"

    assert len(ext.hierarquia) == 3
    hier_por_nome = {h["nome"]: h for h in ext.hierarquia}
    assert hier_por_nome["Gerente Ficticio"]["external_id"] == "000001"
    assert hier_por_nome["Supervisor Sem Codigo"]["external_id"] == "SUP-SUPERVISOR-SEM-CODIGO"
    assert hier_por_nome["Vendedor Ficticio 101"]["external_id"] == "000101"

    assert len(ext.pedidos_historicos) == 1
    assert ext.pedidos_historicos[0]["external_id"] == "0101002-000501"
    assert len(ext.notas_historicas) == 1
    assert ext.notas_historicas[0]["external_id"] == "0101002-1-1234"
    assert len(ext.titulos_historicos) == 1
    assert ext.titulos_historicos[0]["external_id"] == "0101002-1-1234-1"
    assert ext.titulos_historicos[0]["status"] == "aberto"

    # Zero prefixos legados de empresa ou tabela em qualquer external_id extraído
    prefixo_proibido = re.compile(r"^(THA-|BAP-|FIL-|CLI-|PRO-|VEN-|FOR-|PRZ-|TAB-|PRE-|EST-|PED-|NF-|TIT-|DEP-|BAP-USR-)")
    for cad, regs in ext.cadastros.items():
        for r in regs:
            for col, val in r.items():
                if col == "external_id" or col.endswith("_external_id"):
                    assert not prefixo_proibido.match(str(val or "")), f"{cad}.{col}={val}"
    for h in ext.hierarquia:
        assert not prefixo_proibido.match(h["external_id"]), f"hierarquia={h['external_id']}"

    # Gravar pacote fora do repo funciona
    salvo = gravar_pacote_vm(ext, tmp_path / "saida_privada" / "pacote.json", codigo_empresa="AM2808")
    assert salvo.exists()
    dados = json.loads(salvo.read_text(encoding="utf-8"))
    assert dados["codigo_empresa"] == "AM2808"
    assert len(dados["pedidos_historicos"]) == 1

    # Tentativa de gravar dentro do repositório é bloqueada (proteção LGPD)
    repo_root = Path(__file__).resolve().parent.parent
    with pytest.raises(ValueError, match="não pode ser gravado"):
        gravar_pacote_vm(ext, repo_root / "mockup-data" / "vazamento.json")


def test_sincronizador_bap_central_um_clique(tmp_path: Path):
    pasta = _criar_pasta_bap_ficticia(tmp_path / "bapcentral_fake")
    banco = Banco(tmp_path / "sim.sqlite3")
    enviados: list[str] = []

    class ClienteFake(ClienteApi):
        def __init__(self) -> None:
            super().__init__("https://erp.exemplo.invalid", "sim", "mk_test_12345678")
            self._cursores: dict[str, dict | None] = {}

        def listar_delta(self, recurso: str, **kwargs) -> Resposta:
            assert recurso in ("filiais", "formas-pagamento", "produtos", "estoque")
            return Resposta(200, {"itens": [], "tem_mais": False})

        def cursor(self, cad: str) -> Resposta:
            return Resposta(200, {"cursor": self._cursores.get(cad)}, "")

        def enviar(self, corpo: dict, chave: str) -> Resposta:
            cad = corpo["entidade"]
            regs = corpo["registros"]
            enviados.append(f"{cad}:{len(regs)}")
            if regs:
                ultimo = regs[-1]
                self._cursores[cad] = {"alterado_em": ultimo["alterado_em"], "external_id": ultimo["external_id"]}
            return Resposta(202, {"lote_id": f"lote-{cad}"}, "")

        def lote(self, lote_id: str, limite_erros: int = 100) -> Resposta:
            cad = lote_id.replace("lote-", "", 1)
            return Resposta(200, {"lote_id": lote_id, "status": "concluido", "cursor": self._cursores.get(cad), "contagens": {"novas": 1}, "erros": []}, "")

    sinc = SincronizadorBapCentral(banco, ClienteFake(), pasta, aviso=lambda _m: None)
    res = sinc.executar(
        zerar_local=True,
        enviar_erp=True,
        salvar_pacote_vm=True,
        arquivo_pacote_vm=tmp_path / "carga_vm" / "pacote.json",
    )
    assert res["cancelado"] is False
    assert res["envio"]["parados"] == []
    assert any(x.startswith("cliente:2") for x in enviados)
    assert Path(res["pacote_vm"]).exists()
    assert banco.contar("cliente") == 2


def test_garantir_repo_bap_central_clone_e_pull_automatico(tmp_path: Path):
    import subprocess
    from simulador.bapcentral import garantir_repo_bap_central

    def _git(cmd: list[str], cwd: Path) -> None:
        subprocess.run(["git", *cmd], cwd=cwd, check=True, capture_output=True, text=True)

    # Cria repositório remoto local (bare) e uma origem para gerar commits fictícios
    remoto = tmp_path / "remoto.git"
    origem = tmp_path / "origem"
    remoto.mkdir()
    origem.mkdir()
    _git(["init", "--bare", "-b", "main"], remoto)
    _git(["init", "-b", "main"], origem)
    _git(["config", "user.email", "teste@exemplo.invalid"], origem)
    _git(["config", "user.name", "Teste Simulador"], origem)
    (origem / "versao.txt").write_text("v1\n", encoding="utf-8")
    _git(["add", "versao.txt"], origem)
    _git(["commit", "-m", "commit 1"], origem)
    _git(["remote", "add", "origin", str(remoto)], origem)
    _git(["push", "-u", "origin", "main"], origem)

    # 1. Clone automático quando a pasta de destino ainda não existe
    destino = tmp_path / "repositorios" / "bapcentral"
    r_clone = garantir_repo_bap_central(destino, url_repo=str(remoto), aviso=lambda _m: None)
    assert r_clone["ok"] is True
    assert r_clone["acao"] == "clonado"
    assert (destino / "versao.txt").read_text(encoding="utf-8").strip() == "v1"

    # 2. Novo commit no remoto -> pull automático traz a versão nova
    (origem / "versao.txt").write_text("v2-atualizada\n", encoding="utf-8")
    _git(["add", "versao.txt"], origem)
    _git(["commit", "-m", "commit 2"], origem)
    _git(["push", "origin", "main"], origem)

    r_pull = garantir_repo_bap_central(destino, url_repo=str(remoto), aviso=lambda _m: None)
    assert r_pull["ok"] is True
    assert r_pull["acao"] == "atualizado"
    assert (destino / "versao.txt").read_text(encoding="utf-8").strip() == "v2-atualizada"

    # 3. Pasta local com arquivos sem .git é preservada sem erro
    pasta_local = tmp_path / "pasta_sem_git"
    pasta_local.mkdir()
    (pasta_local / "arquivo.txt").write_text("local", encoding="utf-8")
    r_local = garantir_repo_bap_central(pasta_local, url_repo=str(remoto), aviso=lambda _m: None)
    assert r_local["ok"] is True
    assert r_local["acao"] == "local"

    # 4. Falha em URL inválida não quebra o Simulador
    r_err = garantir_repo_bap_central(tmp_path / "destino_falha", url_repo=str(tmp_path / "nao_existe.git"), aviso=lambda _m: None)
    assert r_err["ok"] is False
    assert r_err["acao"] == "clone_erro"


def test_sincronizador_bap_central_carga_completa(tmp_path: Path):
    pasta = _criar_pasta_bap_ficticia(tmp_path / "bapcentral_fake")
    banco = Banco(tmp_path / "sim_completo.sqlite3")
    # Grava registro fictício antigo que deve ser zerado automaticamente na carga completa
    banco.gravar("filial", {"external_id": "THA-FIL-ANTIGA", "ativo": "1", "codigo": "999", "nome": "Antiga"})
    modos_enviados: list[tuple[str, str, dict | None]] = []

    class ClienteFakeCompleto(ClienteApi):
        def __init__(self) -> None:
            super().__init__("https://erp.exemplo.invalid", "sim", "mk_test_12345678")
            self._cursores: dict[str, dict | None] = {}

        def listar_delta(self, recurso: str, **kwargs) -> Resposta:
            assert recurso in ("filiais", "formas-pagamento", "produtos", "estoque")
            return Resposta(200, {"itens": [], "tem_mais": False})

        def cursor(self, cad: str) -> Resposta:
            return Resposta(200, {"cursor": self._cursores.get(cad)}, "")

        def enviar(self, corpo: dict, chave: str) -> Resposta:
            cad = corpo["entidade"]
            regs = corpo["registros"]
            modos_enviados.append((cad, corpo["modo"], corpo.get("sessao")))
            if regs:
                ultimo = regs[-1]
                self._cursores[cad] = {"alterado_em": ultimo["alterado_em"], "external_id": ultimo["external_id"]}
            return Resposta(202, {"lote_id": f"lote-{cad}"}, "")

        def lote(self, lote_id: str, limite_erros: int = 100) -> Resposta:
            cad = lote_id.replace("lote-", "", 1)
            return Resposta(200, {"lote_id": lote_id, "status": "concluido", "cursor": self._cursores.get(cad), "contagens": {"novas": 1}, "erros": []}, "")

    sinc = SincronizadorBapCentral(banco, ClienteFakeCompleto(), pasta, aviso=lambda _m: None)
    res = sinc.executar(enviar_erp=True, modo_envio="completo", atualizar_git=False)
    assert res["modo_envio"] == "completo"
    assert res["envio"]["parados"] == []
    assert all(modo == "completo" and sessao is not None and sessao["ultimo"] is True for _, modo, sessao in modos_enviados)
    # Registro antigo THA-FIL-ANTIGA foi limpo automaticamente do banco local
    ids_filiais = [r["external_id"] for r in banco.linhas("filial", "", 50)]
    assert "THA-FIL-ANTIGA" not in ids_filiais
    assert "0101002" in ids_filiais




@pytest.mark.parametrize("apos", (1, len(k.ORDEM)))
def test_cancelamento_durante_carga_restaura_base(tmp_path, monkeypatch, apos):
    pasta = _criar_pasta_bap_ficticia(tmp_path / "bapcentral_fake")
    with Banco(tmp_path / "sim.sqlite3") as banco:
        banco.gravar("filial", {"external_id": "ANTIGA", "ativo": "1"})
        antes = {cad: banco.linhas(cad) for cad in k.ORDEM}
        api = ClienteApi("https://erp.exemplo.invalid", "sim", "simulada-local")
        sinc = SincronizadorBapCentral(banco, api, pasta, aviso=lambda _m: None)
        original = banco._importar_linhas
        importados = []

        def importar(cad, linhas, cabecalho):
            ret = original(cad, linhas, cabecalho)
            importados.append(cad)
            if len(importados) == apos:
                sinc.cancelar()
            return ret

        monkeypatch.setattr(banco, "_importar_linhas", importar)
        res = sinc.executar(modo_envio="completo", enviar_erp=False, atualizar_git=False)
        assert res["cancelado"] and res["importado"] == {}
        assert len(importados) == apos
        assert {cad: banco.linhas(cad) for cad in k.ORDEM} == antes
