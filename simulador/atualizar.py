"""Botão "Atualizar banco de dados": baixa as bases públicas da BAP, converte para o contrato e grava só o que mudou.

Fontes (raw do GitHub, sem token):
- catálogo: aloirr/bapajudacatalogo, dados/BASE_BAP_UNIFICADA_PRODUTOS_BAP.xlsx (aba PRODUTOS) → catalogo_no e produto;
- BAP Central: aloirr/bapcentral, RELATORIOS/DADOS/
  dClientesBap.csv.gz → cliente e cliente_endereco; ftTabelaPreco.csv.gz → preco; ftEstoqueBap.csv.gz → estoque;
  ftPedidos.csv.gz → só os vendedores, as filiais e as condições de pagamento usados (o pedido em si fica para a fase 2).

Nenhum dado pessoal real entra no banco: nome, razão social, fantasia, CPF/CNPJ, inscrição estadual, telefone, e-mail,
logradouro, número e bairro do cliente e o nome do vendedor viram fictícios ESTÁVEIS, derivados do código (o mesmo cliente
recebe sempre o mesmo nome falso). Ficam reais: produtos, preços, saldos, cidade, UF, o CEP geral da cidade (5 primeiros
dígitos + 000), a filial e o vínculo cliente → vendedor. O preço e o estoque vêm da BAP Central, nunca da base do catálogo.

Falha sem quebrar: se faltar internet ou um arquivo, nada é gravado e a mensagem diz o que faltou.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import re
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

from . import catalogo as cat
from . import contrato as k
from .banco import Banco, _q

URL_RAW = "https://raw.githubusercontent.com/aloirr/{repo}/main/{caminho}"
FONTES: dict[str, tuple[str, str]] = {
    "catalogo": ("bapajudacatalogo", "dados/BASE_BAP_UNIFICADA_PRODUTOS_BAP.xlsx"),
    "clientes": ("bapcentral", "RELATORIOS/DADOS/dClientesBap.csv.gz"),
    "precos": ("bapcentral", "RELATORIOS/DADOS/ftTabelaPreco.csv.gz"),
    "estoque": ("bapcentral", "RELATORIOS/DADOS/ftEstoqueBap.csv.gz"),
    "pedidos": ("bapcentral", "RELATORIOS/DADOS/ftPedidos.csv.gz"),
}
# Cadastros que a atualização substitui (o que some da fonte é inativado). As unidades extras ficam como estão (sem fonte).
CADASTROS = [c for c in k.ORDEM if c != "produto_unidade"]
AVISO_ACIMA_DE = 10_000
VIGENCIA_PRECO = "2026-01-01"  # fixa: a vigência não muda a cada atualização (senão tudo viraria "alterado")

COD_FILIAL = re.compile(r"^\d{7}$")
COD_VENDEDOR = re.compile(r"^\d{6}$")
COD_TABELA = re.compile(r"^[A-Z0-9]{2,4}$")
COD_LOCAL = re.compile(r"^[A-Za-z0-9]{1,4}$")


class FonteIndisponivel(Exception):
    """Faltou internet ou algum arquivo: nada foi gravado."""


# ------------------------------------------------------------------------------------------------------------ download
def baixar(url: str, tempo_limite: int = 120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "macuxifdv-simulador"})
    with urllib.request.urlopen(req, timeout=tempo_limite) as r:
        return r.read()


def baixar_fontes(baixador: Callable[[str], bytes] = baixar, aviso: Callable[[str], None] = lambda _m: None) -> dict[str, bytes]:
    """Baixa todas as fontes; se alguma faltar, levanta FonteIndisponivel com a lista do que faltou (e nada é gravado)."""
    conteudos: dict[str, bytes] = {}
    faltou: list[str] = []
    for nome, (repo, caminho) in FONTES.items():
        arquivo = caminho.rsplit("/", 1)[-1]
        aviso(f"Baixando {arquivo}…")
        try:
            dados = baixador(URL_RAW.format(repo=repo, caminho=caminho))
            if not dados:
                raise ValueError("arquivo vazio")
            conteudos[nome] = dados
        except urllib.error.HTTPError as e:
            faltou.append(f"{arquivo} (o GitHub respondeu {e.code})")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            faltou.append(f"{arquivo} (sem conexão: {type(e).__name__})")
        except ValueError as e:
            faltou.append(f"{arquivo} ({e})")
    if faltou:
        raise FonteIndisponivel("Não deu para baixar: " + "; ".join(faltou) + ". O banco ficou como estava.")
    return conteudos


# ------------------------------------------------------------------------------------------------------------ leitura
def ler_csv(conteudo: bytes) -> list[dict]:
    """CSV `;` (gzip ou não) → linhas. Cabeçalho repetido ganha sufixo (_2, _3); linha de tipos (s;s;f) e linha vazia saem."""
    if conteudo[:2] == b"\x1f\x8b":
        conteudo = gzip.decompress(conteudo)
    try:
        texto = conteudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = conteudo.decode("latin-1")
    leitor = csv.reader(io.StringIO(texto), delimiter=";")
    cab: list[str] = []
    vistos: Counter = Counter()
    for c in next(leitor, []):
        c = c.strip()
        vistos[c] += 1
        cab.append(c if vistos[c] == 1 else f"{c}_{vistos[c]}")
    linhas = []
    for ln in leitor:
        valores = [v.strip() for v in ln]
        if all(len(v) <= 1 and not v.isdigit() for v in valores):  # linha vazia ou a de tipos (s;s;f;-)
            continue
        linhas.append(dict(zip(cab, valores)))
    return linhas


def _exige(linhas: list[dict], arquivo: str, colunas: list[str]) -> None:
    faltam = [c for c in colunas if not linhas or c not in linhas[0]]
    if faltam:
        raise ValueError(f"{arquivo}: sem as colunas {', '.join(faltam)}")


def _num(v: str) -> float | None:
    try:
        return k._numero(v) if v and v.strip() else None
    except ValueError:
        return None


def _moda(c: Counter) -> str:
    return sorted(c.items(), key=lambda x: (-x[1], x[0]))[0][0] if c else ""


# ------------------------------------------------------------------------------------------------------- pseudonimização
def _dv(base: str, pesos: list[int]) -> str:
    s = sum(int(a) * b for a, b in zip(base, pesos)) % 11
    return "0" if s < 2 else str(11 - s)


def _digitos(codigo: str, n: int) -> str:
    """O código só com dígitos, com n casas; código com letra vira um número estável (hash)."""
    d = re.sub(r"\D", "", codigo)
    if d != codigo or not d:
        d = str(int(hashlib.sha256(codigo.encode()).hexdigest(), 16))
    return d[-n:].zfill(n)


def cnpj_ficticio(codigo: str, loja: str = "01") -> str:
    """CNPJ fictício estável: raiz 99 + código (6), ordem 00 + loja (2) e os dois dígitos verificadores válidos.

    Na fonte, "1" é outra loja que "01" e "123" é outro código que "000123": a loja curta vai na ordem 01NN e o código curto
    na raiz 98, para nunca repetir o CNPJ."""
    b = ("99" if len(codigo) == 6 else "98") + _digitos(codigo, 6) + ("01" if len(loja) == 1 else "00") + _digitos(loja, 2)
    p1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    b += _dv(b, p1)
    return b + _dv(b, [6] + p1)


def cpf_ficticio(codigo: str, loja: str = "01") -> str:
    """CPF fictício estável: 9 + código (6) + loja (2) e os dois dígitos verificadores válidos (loja curta começa com 8, código curto com 6 ou 5)."""
    b = ("8" if len(loja) == 1 else "9") if len(codigo) == 6 else ("5" if len(loja) == 1 else "6")
    b += _digitos(codigo, 6) + _digitos(loja, 2)
    if len(set(b)) == 1:
        b = "7" + b[1:]
    for t in (10, 11):
        s = sum(int(b[i]) * (t - i) for i in range(t - 1)) * 10 % 11
        b += str(0 if s == 10 else s)
    return b


def _sorteio(chave: str, n: int) -> int:
    """Número estável de 1 a n a partir da chave (não é aleatório: a mesma chave dá sempre o mesmo número)."""
    return int(hashlib.sha256(chave.encode()).hexdigest()[:8], 16) % n + 1


def endereco_ficticio(chave: str) -> dict:
    return {"logradouro": f"Rua Ficticia {_sorteio(chave + ':rua', 300)}", "numero": str(_sorteio(chave + ':num', 2000)),
            "bairro": f"Bairro Ficticio {_sorteio(chave + ':bai', 30):02d}"}


def cep_da_cidade(cep: str) -> str:
    """Só o CEP geral (5 primeiros dígitos + 000): o CEP de rua identifica o endereço."""
    d = re.sub(r"\D", "", cep or "")
    return d[:5] + "000" if len(d) == 8 else ""


def rotulo_cliente(codigo: str, loja: str) -> str:
    """Código do cliente no nome fictício: 004512 (loja 01) ou 004512-02; código e loja seguem como na fonte ("1" ≠ "01")."""
    return codigo if loja == "01" else f"{codigo}-{loja}"


# ------------------------------------------------------------------------------------------------------------ conversão
@dataclass
class Convertido:
    linhas: dict[str, list[dict]] = field(default_factory=dict)
    descartadas: Counter = field(default_factory=Counter)  # cadastro → linhas fora do contrato ou sem referência
    avisos: list[str] = field(default_factory=list)


def _prazos_usados(codigos: set[str]) -> tuple[list[dict], dict[str, tuple[str, list[int]]], list[str]]:
    """Condições de pagamento usadas: a tabela da autopeças diz forma e parcelas; ZNN (sem cadastro) vale boleto em NN dias."""
    tabela = {}
    for item in cat.PRAZOS.replace("\n", "").split(";"):
        cod, forma, parc, desc = item.split("|")
        tabela[cod] = (forma, parc, desc)
    prazos, mapa, sem = [], {}, []
    for cod in sorted(codigos):
        if cod in tabela:
            forma, parc, desc = tabela[cod]
        elif re.fullmatch(r"Z\d{2}", cod):
            forma, parc, desc = "BOLETO", str(int(cod[1:])), f"P/ {int(cod[1:])} Dias"
        else:
            sem.append(cod)
            continue
        prazos.append({"external_id": f"THA-PRZ-{cod}", "ativo": "1", "forma_external_id": f"THA-FOR-{forma}", "codigo": cod,
                       "parcelas_dias": parc, "descricao": desc})
        mapa[cod] = (forma, [int(d) for d in parc.split("/")])
    return prazos, mapa, sem


def converter(conteudos: dict[str, bytes]) -> Convertido:
    """As cinco fontes → linhas de cada cadastro do contrato (texto, como no CSV), já conferidas pelo contrato.py."""
    out = Convertido()
    clientes = ler_csv(conteudos["clientes"])
    precos = ler_csv(conteudos["precos"])
    estoque = ler_csv(conteudos["estoque"])
    pedidos = ler_csv(conteudos["pedidos"])
    _exige(clientes, "dClientesBap", ["A1_COD", "A1_LOJA", "A1_PESSOA", "A1_EST", "A1_MUN", "A1_CEP", "A1_VEND", "A1_COND", "A1_TABELA", "A1_LC"])
    _exige(precos, "ftTabelaPreco", ["DA1_FILIAL_2", "DA1_CODTAB", "DA1_CODPRO", "DA1_PRCVEN"])
    _exige(estoque, "ftEstoqueBap", ["B2_FILIAL_ORIGINAL", "B2_LOCAL", "B2_COD", "B2_QATU"])
    _exige(pedidos, "ftPedidos", ["D2_FILIAL", "C5_VEND1", "C5_VEND2", "C5_CONDPAG"])

    # catálogo: árvore e produtos (sem preço nem estoque da base)
    produtos, nos = cat.montar_produtos_e_nos(cat.ler_xlsx(conteudos["catalogo"]))
    skus = {p["sku"] for p in produtos}

    # filiais: as que aparecem em preço, estoque e pedidos
    filiais = {p["DA1_FILIAL_2"] for p in precos} | {e["B2_FILIAL_ORIGINAL"] for e in estoque} | {p["D2_FILIAL"] for p in pedidos}
    filiais = sorted(f for f in filiais if COD_FILIAL.match(f))
    # filial de cada tabela (pela tabela de preço) → filial do cliente pela tabela dele; sem tabela, pela UF
    por_prefixo: dict[str, Counter] = {}
    for p in precos:
        if COD_FILIAL.match(p["DA1_FILIAL_2"]) and COD_TABELA.match(p["DA1_CODTAB"]):
            por_prefixo.setdefault(p["DA1_CODTAB"][:2], Counter())[p["DA1_FILIAL_2"]] += 1
    fil_prefixo = {pre: _moda(c) for pre, c in por_prefixo.items()}

    # clientes válidos (código numérico) e a filial pela tabela
    cli = []
    for c in clientes:
        cod, loja = c.get("A1_COD", ""), c.get("A1_LOJA", "")
        if not re.fullmatch(r"\d{1,6}", cod) or not re.fullmatch(r"\d{1,2}", loja):
            out.descartadas["cliente"] += 1
            continue
        c = dict(c, _cod=cod, _loja=loja, _fil=fil_prefixo.get(c.get("A1_TABELA", "")[:2], ""))
        cli.append(c)
    por_uf: dict[str, Counter] = {}
    for c in cli:
        if c["_fil"]:
            por_uf.setdefault(c.get("A1_EST", ""), Counter())[c["_fil"]] += 1
    geral = Counter(c["_fil"] for c in cli if c["_fil"])
    for c in cli:
        c["_fil"] = c["_fil"] or _moda(por_uf.get(c.get("A1_EST", ""), Counter())) or _moda(geral) or (filiais[0] if filiais else "")
    filiais = sorted(set(filiais) | {c["_fil"] for c in cli if c["_fil"]})
    out.linhas["filial"] = [{"external_id": f"THA-FIL-{f}", "ativo": "1", "codigo": f, "nome": f"Filial {f}"} for f in filiais]

    # vendedores: os dos pedidos e os da carteira; filial = onde mais vendeu (ou onde está a carteira)
    fil_vend: dict[str, Counter] = {}
    for p in pedidos:
        for col in ("C5_VEND1", "C5_VEND2"):
            v = p.get(col, "")
            if COD_VENDEDOR.match(v) and v != "000000":
                fil_vend.setdefault(v, Counter())
                if COD_FILIAL.match(p["D2_FILIAL"]):
                    fil_vend[v][p["D2_FILIAL"]] += 1
    carteira: dict[str, Counter] = {}
    for c in cli:
        v = c.get("A1_VEND", "")
        if COD_VENDEDOR.match(v) and v != "000000":
            carteira.setdefault(v, Counter())[c["_fil"]] += 1
    vendedores = sorted(set(fil_vend) | set(carteira))
    out.linhas["vendedor"] = [{"external_id": f"THA-VEN-{v}", "ativo": "1", "nome": f"Vendedor {v}",
                               "filial_external_id": (f"THA-FIL-{f}" if (f := _moda(fil_vend.get(v, Counter())) or _moda(carteira.get(v, Counter()))) else "")}
                              for v in vendedores]

    # formas e condições de pagamento usadas
    out.linhas["forma_pagamento"] = [{"external_id": f"THA-FOR-{a}", "ativo": "1", "codigo": b, "nome": n} for a, b, n in cat.FORMAS]
    usados = {p.get("C5_CONDPAG", "") for p in pedidos} | {c.get("A1_COND", "") for c in cli}
    prazos, mapa_prazo, sem = _prazos_usados({u for u in usados if re.fullmatch(r"[A-Z0-9]{3}", u)})
    out.linhas["prazo_pagamento"] = prazos
    if sem:
        out.avisos.append(f"{len(sem)} condição(ões) de pagamento sem cadastro de parcelas ficaram de fora")
    forma_codigo = {a: b for a, b, _ in cat.FORMAS}

    out.linhas["catalogo_no"] = nos
    out.linhas["produto"] = produtos

    # preços (BAP Central): só de produto do catálogo; o par tabela+produto repetido fica com a última linha
    pre: dict[str, dict] = {}
    for p in precos:
        cod, tab, fil, valor = p["DA1_CODPRO"], p["DA1_CODTAB"], p["DA1_FILIAL_2"], _num(p["DA1_PRCVEN"])
        if cod not in skus or not COD_TABELA.match(tab) or not COD_FILIAL.match(fil) or valor is None or valor < 0:
            out.descartadas["preco"] += 1
            continue
        ext = f"THA-PRE-{tab}-{cod}"
        pre[ext] = {"external_id": ext, "ativo": "1", "tabela_external_id": f"THA-TAB-{tab}", "tabela_nome": f"Tabela {tab}",
                    "vigencia_inicio": VIGENCIA_PRECO, "produto_external_id": f"THA-PRO-{cod}", "preco_cents": str(round(valor * 100)),
                    "filial_external_id": f"THA-FIL-{fil}"}
    out.linhas["preco"] = list(pre.values())

    # estoque (BAP Central): depósito = filial + local
    est = []
    for e in estoque:
        cod, fil, loc, saldo = e["B2_COD"], e["B2_FILIAL_ORIGINAL"], e["B2_LOCAL"], _num(e["B2_QATU"])
        if cod not in skus or not COD_FILIAL.match(fil) or not COD_LOCAL.match(loc) or saldo is None:
            out.descartadas["estoque"] += 1
            continue
        saldo_txt = str(int(saldo)) if saldo == int(saldo) else str(saldo)
        est.append({"external_id": f"THA-EST-{fil}-{loc}-{cod}", "ativo": "1", "deposito_external_id": f"THA-DEP-{fil}-{loc}",
                    "deposito_nome": f"Depósito {loc}", "produto_external_id": f"THA-PRO-{cod}", "saldo": saldo_txt, "filial_external_id": f"THA-FIL-{fil}"})
    out.linhas["estoque"] = est

    # clientes e endereços de entrega, pseudonimizados
    clientes_out, enderecos = [], []
    vistos: set[str] = set()
    for c in cli:
        cod, loja = c["_cod"], c["_loja"]
        ext = f"THA-CLI-{cod}-{loja}"
        if ext in vistos:
            out.descartadas["cliente"] += 1
            continue
        vistos.add(ext)
        pessoa = c.get("A1_PESSOA", "")
        pj = pessoa == "J" or (pessoa != "F" and len(re.sub(r"\D", "", c.get("A1_CGC", ""))) != 11)
        rot = rotulo_cliente(cod, loja)
        vend = c.get("A1_VEND", "")
        uf = c.get("A1_EST", "")
        cidade = " ".join(c.get("A1_MUN", "").split())[:60]
        ativo = c.get("STATUS", "ATIVO") != "INATIVO" and c.get("A1_MSBLQL", "") != "1"
        linha = {"external_id": ext, "ativo": "1" if ativo else "0",
                 "razao_social": f"Cliente {rot} Ltda" if pj else f"Cliente {rot}", "nome_fantasia": f"Autopecas {rot}" if pj else "",
                 "documento": cnpj_ficticio(cod, loja) if pj else cpf_ficticio(cod, loja),
                 "vendedor_external_id": f"THA-VEN-{vend}" if vend in vendedores else "",
                 "filial_external_id": f"THA-FIL-{c['_fil']}", "limite_credito_cents": str(max(0, round((_num(c.get("A1_LC", "")) or 0) * 100)))}
        prazo = mapa_prazo.get(c.get("A1_COND", ""))
        if prazo:
            linha["formas_pagamento"] = forma_codigo[prazo[0]]
            linha["prazo_medio_max_dias"] = str(round(sum(prazo[1]) / len(prazo[1])))
        if re.fullmatch(k.UF, uf) and cidade:
            end = endereco_ficticio(ext)
            linha.update({"endereco_logradouro": end["logradouro"], "endereco_numero": end["numero"], "endereco_bairro": end["bairro"],
                          "endereco_cidade": cidade, "endereco_uf": uf, "endereco_cep": cep_da_cidade(c.get("A1_CEP", ""))})
            if c.get("A1_ENDENT", ""):
                ent = endereco_ficticio(ext + ":entrega")
                enderecos.append({"external_id": f"THA-END-{cod}-{loja}-E", "ativo": "1", "cliente_external_id": ext,
                                  "logradouro": "Travessa Ficticia de Entrega " + ent["logradouro"].rsplit(" ", 1)[-1], "numero": ent["numero"],
                                  "bairro": ent["bairro"], "cidade": cidade, "uf": uf, "cep": cep_da_cidade(c.get("A1_CEP", "")),
                                  "tipo": "entrega", "principal": "0"})
        clientes_out.append(linha)
    out.linhas["cliente"] = clientes_out
    out.linhas["cliente_endereco"] = enderecos

    # confere tudo pelo contrato: linha fora do formato não entra (e não ecoa valor)
    for cad in CADASTROS:
        boas = []
        for ln in out.linhas.get(cad, []):
            _, erros = k.para_registro(cad, ln)
            if erros:
                out.descartadas[cad] += 1
            else:
                boas.append(ln)
        out.linhas[cad] = boas
    return out


# ------------------------------------------------------------------------------------------------------------ só o que mudou
@dataclass
class Plano:
    cadastro: str
    novos: list[dict] = field(default_factory=list)
    alterados: list[dict] = field(default_factory=list)
    inativar: list[str] = field(default_factory=list)
    iguais: int = 0
    descartadas: int = 0

    @property
    def mudancas(self) -> int:
        return len(self.novos) + len(self.alterados) + len(self.inativar)


def planejar(banco: Banco, conv: Convertido) -> dict[str, Plano]:
    """Compara o convertido com o banco: novos, alterados (algum campo diferente), inativados (sumiram da fonte) e iguais."""
    planos: dict[str, Plano] = {}
    for cad in CADASTROS:
        cols = [c for c in k.colunas(cad) if c != "alterado_em"]
        atuais = {r["external_id"]: dict(r) for r in banco.con.execute(f"SELECT * FROM {cad}")}
        plano = Plano(cad, descartadas=conv.descartadas.get(cad, 0))
        vindos = set()
        for ln in conv.linhas.get(cad, []):
            novo = {c: str(ln.get(c, "") or "") for c in k.colunas(cad)}
            vindos.add(novo["external_id"])
            velho = atuais.get(novo["external_id"])
            if velho is None:
                plano.novos.append(novo)
            elif any((velho.get(c) or "") != novo[c] for c in cols):
                plano.alterados.append(novo)
            else:
                plano.iguais += 1
        plano.inativar = sorted(e for e, r in atuais.items() if e not in vindos and (r.get("ativo") or "1") != "0")
        planos[cad] = plano
    return planos


def aplicar(banco: Banco, planos: dict[str, Plano]) -> int:
    """Grava tudo numa transação só: o que mudou ganha alterado_em de agora (entra no próximo "Enviar agora")."""
    agora = k.agora_utc()
    total = 0
    with banco.con:
        for cad, plano in planos.items():
            cols = k.colunas(cad)
            marcas = ", ".join("?" for _ in cols)
            upd = ", ".join(f"{_q(c)}=excluded.{_q(c)}" for c in cols if c != "external_id")
            linhas = [[agora if c == "alterado_em" else ln[c] for c in cols] for ln in plano.novos + plano.alterados]
            banco.con.executemany(f"INSERT INTO {cad} ({', '.join(map(_q, cols))}) VALUES ({marcas}) ON CONFLICT(external_id) DO UPDATE SET {upd}", linhas)
            banco.con.executemany(f"UPDATE {cad} SET ativo='0', alterado_em=? WHERE external_id=?", [(agora, e) for e in plano.inativar])
            total += plano.mudancas
    return total


def resumo(planos: dict[str, Plano], avisos: list[str] | None = None) -> str:
    """Texto da confirmação: por cadastro, novos, alterados e inativados (só números, nenhum dado)."""
    linhas = []
    for cad, p in planos.items():
        extra = f"; {p.descartadas} linha(s) da fonte ignorada(s): fora do formato, repetida(s) ou sem produto no catálogo" if p.descartadas else ""
        linhas.append(f"{k.ROTULOS[cad]}: {len(p.novos)} novos, {len(p.alterados)} alterados, {len(p.inativar)} inativados ({p.iguais} iguais{extra})")
    total = sum(p.mudancas for p in planos.values())
    linhas.append("")
    linhas.append(f"Total a gravar: {total} registro(s).")
    if total > AVISO_ACIMA_DE:
        linhas.append(f"Atenção: passa de {AVISO_ACIMA_DE:,} registros (".replace(",", ".") + "o próximo envio ao ERP vai em vários lotes de até 5.000).")
    for a in avisos or []:
        linhas.append(a + ".")
    return "\n".join(linhas)


def preparar(banco: Banco, baixador: Callable[[str], bytes] = baixar, aviso: Callable[[str], None] = lambda _m: None) -> tuple[dict[str, Plano], Convertido]:
    """Baixa, converte e compara (sem gravar nada). Levanta FonteIndisponivel se faltar arquivo ou o arquivo vier fora do esperado."""
    conteudos = baixar_fontes(baixador, aviso)
    aviso("Convertendo para os cadastros do contrato…")
    try:
        conv = converter(conteudos)
    except (ValueError, KeyError, OSError, EOFError, gzip.BadGzipFile) as e:
        raise FonteIndisponivel(f"Um arquivo veio fora do formato esperado ({type(e).__name__}: {e}). O banco ficou como estava.") from None
    except Exception as e:  # noqa: BLE001 - ex.: xlsx corrompido (zipfile.BadZipFile)
        raise FonteIndisponivel(f"Um arquivo veio fora do formato esperado ({type(e).__name__}). O banco ficou como estava.") from None
    return planejar(banco, conv), conv
