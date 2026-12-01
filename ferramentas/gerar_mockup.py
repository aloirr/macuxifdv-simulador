"""Gera a massa de demonstração da autopeças simulada em mockup-data/ (tudo fictício e determinístico).

Uso: python ferramentas/gerar_mockup.py [--catalogo <extrato.csv | BASE_BAP_UNIFICADA_PRODUTOS_BAP.xlsx>] [--sem-catalogo] [--seco]
  --catalogo  refaz o catalogo_no.csv e o produto.csv a partir do extrato CSV (padrão: ferramentas/dados/base_bap_catalogo.csv)
              ou da aba PRODUTOS da base unificada (.xlsx, precisa do openpyxl);
              nunca lê as colunas de preço nem de estoque da base
  --seco      só confere e conta, sem gravar
Gera filial, vendedor, forma_pagamento e prazo_pagamento; com --catalogo, catalogo_no e produto; e, a partir do produto.csv,
preco, estoque, produto_unidade, cliente e cliente_endereco.
"""
from __future__ import annotations

import csv
import random
import re
import sys
import unicodedata
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
from simulador import contrato as k  # noqa: E402

PASTA = RAIZ / "mockup-data"
SEMENTE = 2808
TOTAL_CLIENTES = 4466

# região → (filial, tabela, cidades com faixa de CEP)
REGIOES = {
    "AM": ("THA-FIL-0101001", "AM1", [("Manaus", 69000, 69099), ("Itacoatiara", 69100, 69109), ("Parintins", 69150, 69159), ("Manacapuru", 69400, 69409)]),
    "RR": ("THA-FIL-0101002", "RR1", [("Boa Vista", 69300, 69339), ("Rorainopolis", 69375, 69375)]),
    "AP": ("THA-FIL-0101003", "AP1", [("Macapa", 68900, 68914), ("Santana", 68925, 68929)]),
    "PA": ("THA-FIL-0101004", "PA1", [("Belem", 66000, 66999), ("Santarem", 68005, 68099), ("Maraba", 68500, 68509)]),
    "MA": ("THA-FIL-0101005", "MA1", [("Sao Luis", 65000, 65109), ("Imperatriz", 65900, 65919)]),
    "MT": ("THA-FIL-0101006", "MT1", [("Cuiaba", 78000, 78109), ("Sinop", 78550, 78559)]),
    "RO": ("THA-FIL-0101007", "RO1", [("Porto Velho", 76800, 76834)]),
}
PESOS_UF = {"AM": 52, "RR": 13, "AP": 11, "PA": 11, "MA": 9, "MT": 3, "RO": 1}
BAIRROS = ["Centro", "Distrito Industrial", "Cidade Nova", "Aleixo", "Flores", "Sao Jose", "Jardim Primavera", "Vila Nova", "Santa Luzia", "Alvorada"]
RUAS = ["Rua Ficticia", "Avenida Ficticia", "Travessa Ficticia", "Alameda Ficticia", "Estrada Ficticia"]
LIMITES = [300000, 500000, 800000, 1000000, 1500000, 2000000]

from simulador.catalogo import (  # noqa: E402,F401  (o catálogo mora no pacote; o .exe também usa)
    CEST_POR_NCM, COLUNAS_CATALOGO, FORMAS, LIMITE_APLICACAO, NCM_CATEGORIA, NIVEIS_CATALOGO, PRAZOS, PREFIXO_REFERENCIAS,
    _slug, caminho_do_produto, id_no, ler_catalogo, montar_nos, montar_produtos_e_nos, parse_oferece_junto, parse_referencias,
)


def ler(nome: str) -> list[dict]:
    with open(PASTA / f"{nome}.csv", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


def gravar(nome: str, linhas: list[dict], seco: bool) -> None:
    for ln in linhas:
        _, erros = k.para_registro(nome, ln)
        if erros:
            raise SystemExit(f"{nome} {ln['external_id']}: {erros}")
    print(f"{nome}: {len(linhas)}")
    if seco:
        return
    PASTA.mkdir(exist_ok=True)
    with open(PASTA / f"{nome}.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=k.colunas(nome), delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows({c: ln.get(c, "") for c in k.colunas(nome)} for ln in linhas)


CATALOGO_PADRAO = RAIZ / "ferramentas" / "dados" / "base_bap_catalogo.csv"


def dv(base: str, pesos: list[int]) -> str:
    s = sum(int(a) * b for a, b in zip(base, pesos)) % 11
    return "0" if s < 2 else str(11 - s)


def cnpj(n: int) -> str:
    b = f"7{n:07d}0001"
    p1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    b += dv(b, p1)
    return b + dv(b, [6] + p1)


def cpf(n: int) -> str:
    b = f"7{n:08d}"
    for t in (10, 11):
        s = sum(int(b[i]) * (t - i) for i in range(t - 1)) * 10 % 11
        b += str(0 if s == 10 else s)
    return b


def cadastros_base(seco: bool, catalogo: Path | None) -> None:
    """Filiais, vendedores, formas, prazos e (com --catalogo) os produtos a partir da base unificada do catálogo (aba PRODUTOS)."""
    filiais = []
    for i, (uf, (fil, _, cidades)) in enumerate(REGIOES.items(), start=1):
        cidade, cep_ini, _ = cidades[0]
        b = "11222333" + f"{i:04d}"  # CNPJ fictício: mesma raiz, ordem = número da filial, com DV
        p1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
        b += dv(b, p1)
        filiais.append({"external_id": fil, "ativo": "1", "codigo": fil[-7:], "nome": f"Thathyany Autopecas {i:03d}", "cnpj": b + dv(b, [6] + p1),
                        "crt": "3", "regime_pis_cofins": "nao_cumulativo", "logradouro": "Avenida Ficticia das Autopecas", "numero": str(i * 100), "bairro": "Distrito Industrial",
                        "cep": f"{cep_ini:05d}000", "cidade": cidade, "uf": uf})
    gravar("filial", filiais, seco)
    gravar("vendedor", [{"external_id": f"THA-VEN-{i:03d}", "ativo": "1", "nome": f"Vendedor Ficticio {i:02d}", "filial_external_id": filiais[(i - 1) % len(filiais)]["external_id"]}
                        for i in range(1, 39)], seco)
    gravar("forma_pagamento", [{"external_id": f"THA-FOR-{a}", "ativo": "1", "codigo": b, "nome": c} for a, b, c in FORMAS], seco)
    prazos = []
    for item in PRAZOS.replace("\n", "").split(";"):
        cod, forma, parc, desc = item.split("|")
        prazos.append({"external_id": f"THA-PRZ-{cod}", "ativo": "1", "forma_external_id": f"THA-FOR-{forma}", "codigo": cod, "parcelas_dias": parc, "descricao": desc})
    gravar("prazo_pagamento", prazos, seco)
    if catalogo:
        produtos, nos = montar_produtos_e_nos(ler_catalogo(catalogo))
        gravar("catalogo_no", nos, seco)
        gravar("produto", produtos, seco)


def main(seco: bool) -> None:
    r = random.Random(SEMENTE)
    produtos = ler("produto")
    ativos = [p for p in produtos if p["ativo"] == "1"]
    vendedores = [v["external_id"] for v in ler("vendedor")]
    prazos = ler("prazo_pagamento")
    formas = {f["external_id"]: f["codigo"] for f in ler("forma_pagamento")}

    # preços: cada produto ativo na tabela de cada região (preço fictício, com variação de até 8% entre regiões)
    precos = []
    for p in ativos:
        base = r.randint(990, 49990)
        for uf, (fil, tab, _) in REGIOES.items():
            precos.append({"external_id": f"THA-PRE-{tab}-{p['sku']}", "ativo": "1", "tabela_external_id": f"THA-TAB-{tab}", "tabela_nome": f"Tabela {tab}",
                           "vigencia_inicio": "2026-11-01", "produto_external_id": p["external_id"], "preco_cents": str(int(base * r.uniform(0.92, 1.08))),
                           "filial_external_id": fil})
    gravar("preco", precos, seco)

    # estoque: depósito 01 de cada filial; a matriz tem todos os ativos, as outras ~30%
    estoque = []
    for p in ativos:
        for uf, (fil, _, _) in REGIOES.items():
            if fil.endswith("001") or r.random() < 0.30:
                estoque.append({"external_id": f"THA-EST-{fil[-7:]}-01-{p['sku']}", "ativo": "1", "deposito_external_id": f"THA-DEP-{fil[-7:]}-01",
                                "deposito_nome": "Depósito 01", "produto_external_id": p["external_id"], "saldo": str(r.randint(0, 80)), "filial_external_id": fil})
    gravar("estoque", estoque, seco)

    # embalagem: caixa com 10 para 200 produtos
    gravar("produto_unidade", [{"external_id": p["external_id"].replace("-PRO-", "-PUN-") + "-CX", "ativo": "1", "produto_external_id": p["external_id"],
                                "unidade": "CX", "fator": "10", "padrao": "0"} for p in ativos[:200]], seco)

    # clientes: 89% PJ; 87% sem limite; condição sorteada entre os prazos (o prazo médio sai das parcelas)
    ufs = list(PESOS_UF)
    clientes, enderecos = [], []
    for i in range(1, TOTAL_CLIENTES + 1):
        uf = r.choices(ufs, weights=[PESOS_UF[u] for u in ufs])[0]
        fil, _, cidades = REGIOES[uf]
        cidade, cep_ini, cep_fim = r.choice(cidades)
        pj = r.random() < 0.89
        prazo = r.choice(prazos)
        dias = [int(d) for d in prazo["parcelas_dias"].split("/")]
        clientes.append({
            "external_id": f"THA-CLI-{i:06d}", "ativo": "0" if r.random() < 0.013 else "1",
            "razao_social": f"Autopecas Ficticia {i:04d} Ltda" if pj else f"Cliente Ficticio {i:04d}",
            "nome_fantasia": f"Autopecas {i:04d}" if pj else "", "documento": cnpj(i) if pj else cpf(i),
            "vendedor_external_id": r.choice(vendedores), "filial_external_id": fil,
            "limite_credito_cents": "0" if r.random() < 0.87 else str(r.choice(LIMITES)),
            "formas_pagamento": formas[prazo["forma_external_id"]], "prazo_medio_max_dias": str(round(sum(dias) / len(dias))),
            "endereco_logradouro": f"{r.choice(RUAS)} {r.randint(1, 300)}", "endereco_numero": str(r.randint(1, 2000)),
            "endereco_bairro": r.choice(BAIRROS), "endereco_cidade": cidade, "endereco_uf": uf, "endereco_cep": f"{r.randint(cep_ini, cep_fim):05d}{r.randint(0, 999):03d}",
        })
        if r.random() < 0.05:
            enderecos.append({"external_id": f"THA-END-{i:06d}-E", "ativo": "1", "cliente_external_id": f"THA-CLI-{i:06d}",
                              "logradouro": f"Travessa Ficticia de Entrega {r.randint(1, 99)}", "cidade": cidade, "uf": uf, "numero": str(r.randint(1, 999)),
                              "bairro": r.choice(BAIRROS), "cep": f"{r.randint(cep_ini, cep_fim):05d}{r.randint(0, 999):03d}", "tipo": "entrega", "principal": "0"})
    gravar("cliente", clientes, seco)
    gravar("cliente_endereco", enderecos, seco)


if __name__ == "__main__":
    seco = "--seco" in sys.argv
    cat = Path(sys.argv[sys.argv.index("--catalogo") + 1]) if "--catalogo" in sys.argv else None
    if cat is None and "--sem-catalogo" not in sys.argv and CATALOGO_PADRAO.exists():
        cat = CATALOGO_PADRAO
    cadastros_base(seco, cat)
    main(seco)
