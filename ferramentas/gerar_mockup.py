"""Gera a massa de demonstração da autopeças simulada em mockup-data/ (tudo fictício e determinístico).

Uso: python ferramentas/gerar_mockup.py [--catalogo <extrato.csv | BASE_BAP_UNIFICADA_PRODUTOS_BAP.xlsx>] [--sem-catalogo] [--seco]
  --catalogo  refaz o catalogo_no.csv e o produto.csv a partir do extrato CSV (padrão: ferramentas/dados/base_bap_catalogo.csv)
              ou da aba PRODUTOS da base unificada (.xlsx, precisa do openpyxl);
              nunca lê as colunas de preço nem de estoque da base
  --seco      só confere e conta, sem gravar
Gera filial, vendedor, forma_pagamento e prazo_pagamento; com --catalogo, catalogo_no e produto (com Caixa Master); e, a partir
do produto.csv, preco (com unidade UN e CX), estoque e cliente (com 3 endereços IBGE embutidos: principal, cobrança e entrega).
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

# região → (filial, tabela, cidades com código IBGE 7 dígitos e faixa de CEP)
REGIOES = {
    "AM": ("THA-FIL-0101001", "AM1", [("Manaus", "1302603", 69000, 69099), ("Itacoatiara", "1301902", 69100, 69109), ("Parintins", "1303403", 69150, 69159), ("Manacapuru", "1302504", 69400, 69409)]),
    "RR": ("THA-FIL-0101002", "RR1", [("Boa Vista", "1400100", 69300, 69339), ("Rorainópolis", "1400472", 69375, 69375)]),
    "AP": ("THA-FIL-0101003", "AP1", [("Macapá", "1600303", 68900, 68914), ("Santana", "1600600", 68925, 68929)]),
    "PA": ("THA-FIL-0101004", "PA1", [("Belém", "1501402", 66000, 66999), ("Santarém", "1506807", 68005, 68099), ("Marabá", "1504208", 68500, 68509)]),
    "MA": ("THA-FIL-0101005", "MA1", [("São Luís", "2111300", 65000, 65109), ("Imperatriz", "2105302", 65900, 65919)]),
    "MT": ("THA-FIL-0101006", "MT1", [("Cuiabá", "5103403", 78000, 78109), ("Sinop", "5107909", 78550, 78559)]),
    "RO": ("THA-FIL-0101007", "RO1", [("Porto Velho", "1100205", 76800, 76834)]),
}
PESOS_UF = {"AM": 52, "RR": 13, "AP": 11, "PA": 11, "MA": 9, "MT": 3, "RO": 1}
BAIRROS = ["Centro", "Distrito Industrial", "Cidade Nova", "Aleixo", "Flores", "Sao Jose", "Jardim Primavera", "Vila Nova", "Santa Luzia", "Alvorada"]
RUAS = ["Rua Ficticia", "Avenida Ficticia", "Travessa Ficticia", "Alameda Ficticia", "Estrada Ficticia"]
LIMITES = [300000, 500000, 800000, 1000000, 1500000, 2000000]

# Condições de pagamento da autopeças (código | forma | parcelas em dias | descrição)
PRAZOS = """001|DINHEIRO|0|P/ A Vista;002|PIX|0|Deposito;003|BOLETO|2|P/ 02 Dias;004|BOLETO|4|P/ 04 Dias;005|BOLETO|7|P/ 07 Dias;006|BOLETO|7/15|P/ 07/15 Dias;
007|BOLETO|5/10/15|P/ 5/10/15;008|BOLETO|14|P/ 14 Dias;009|BOLETO|7/14/21|P/ 7/14/21;010|BOLETO|15|P/ 15 Dias;011|BOLETO|7/14/21/28|P/ 7/14/21/28 Dias;
012|BOLETO|21|P/ 21 Dias;013|BOLETO|7/14/21/28/35/42/49|P/ 7/14/21/28/35/42/49;014|BOLETO|10/20/30/40|P/ 10/20/30/40 Dias;015|BOLETO|10/20/30/40/50|P/ 10/20/30/40/50 Dias;
016|BOLETO|30|P/ 30 Dias;017|BOLETO|20/40|P/ 20/40 Dias;018|BOLETO|30/45|P/ 30/45 Dias;019|BOLETO|20/30/40/50/60/70|P/ 20/30/40/50/60/70;020|BOLETO|45|P/ 45 Dias;
021|BOLETO|15/30/45/60/75|P/ 15/30/45/60/75;022|BOLETO|30/60|P/ 30/60 Dias;023|BOLETO|30/45/60|P/ 30/45/60 Dias;024|BOLETO|60|P/ 60 Dias;025|BOLETO|30/45/60/75|P/ 30/45/60/75;
026|BOLETO|30/45/60/75/90|P/ 30/45/60/75/90;027|BOLETO|30/60/90|P/ 30/60/90 Dias;028|BOLETO|30/60/90/120|P/ 30/60/90/120;029|BOLETO|30/60/90/120/150|P/ 30/60/90/120/150;
032|BOLETO|120|P/ 120 Dias;033|DEBITO|0|Link P/ Cartao Debito;034|CREDITO|30|Link P/ Cartao Credito 1x;035|CREDITO|30/60|Link P/ Cartao Credito 2x;
036|CREDITO|30/60/90|Link P/ Cartao Credito 3x;037|CREDITO|30/60/90/120|Link P/ Cartao Credito 4x;038|CREDITO|30/60/90/120/150|Link P/ Cartao Credito 5x;
039|CREDITO|30/60/90/120/150/180|Link P/ Cartao Credito 6x;040|CREDITO|30/60/90/120/150/180/210|Link P/ Cartao Credito 7x;041|CREDITO|30/60/90/120/150/180/210/240|Link P/ Cartao Credito 8x;
042|CREDITO|30/60/90/120/150/180/210/240/270|Link P/ Cartao Credito 9x;043|CREDITO|30/60/90/120/150/180/210/240/270/300|Link P/ Cartao Credito 10x;
044|CREDITO|30/60/90/120/150/180/210/240/270/300/330|Link P/ Cartao Credito 11x;045|BOLETO|90|P/ 90;047|BOLETO|0/30/60/90|Faturamento C/ Entrada 30/60/90;
048|BOLETO|0/30/60/90/120|Faturamento C/ Entrada 30/60/90/120;049|CREDITO|30/60/90/120/150/180/210/240/270/300/330/360|Link P/ Cartao De Credito 12x;
051|BOLETO|0/14/21/28|Faturamento C/ Entrada 14/21/28;052|BOLETO|15/30/45|P/ 15/30/45 Dias;053|BOLETO|180|P/ 180;054|BOLETO|20/30/40|P/ 20/30/40;
055|BOLETO|15/30/45/60/75/90|P/ 15/30/45/60/75/90 Dias;057|BOLETO|20/40/60/80/100|P/ 20,40,60,80,100 Dias;059|CREDITO|0/30|Entrada P/ Cartao Credito 1x;061|BOLETO|60/90|P/ 60/90;
064|BOLETO|15/30|P/ 15/30 Dias;065|BOLETO|15/30/45|P/ 15/30/45 Dias;101|BOLETO|20/40/60|P/ 20/40/60;102|BOLETO|20/40/60/80|P/ 20/40/60/80;103|BOLETO|10/20/30|P/ 10/20/30 Dias;
104|BOLETO|20/40/50/70|P / 20/40/50/70;105|BOLETO|15/30/45/60|P/ 15/30/45/60;110|BOLETO|20/30/40/50|P/ 20/30/40/50 Dias;111|BOLETO|40/50/60|P/ 40/50/60 Dias;
Z21|BOLETO|21|P/ 21 Dias;Z60|BOLETO|60|P/ 60 Dias"""
FORMAS = [("BOLETO", "BOLETO", "Boleto"), ("CREDITO", "CARTAO_CREDITO", "Cartão de crédito"), ("DEBITO", "CARTAO_DEBITO", "Cartão de débito"),
          ("DINHEIRO", "DINHEIRO", "Dinheiro"), ("PIX", "PIX", "PIX")]
NCM_CATEGORIA = {"BATERIAS": "85071090", "LUBRIFICANTES": "27101932", "PNEUS": "40111000", "QUÍMICOS": "38190000"}
# CEST de cada NCM, pela tabela oficial do ERP (db/tabelas-fiscais/cest_ncm): o ERP recusa NCM de ST sem CEST (RN-CAD-04).
# 38190000 (fluido de freio) não está em segmento de ST e vai sem CEST.
CEST_POR_NCM = {"87089990": "0107500", "85071090": "0105300", "27101932": "0600700", "40111000": "1600100"}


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


# ------------------------------------------------------------------------------------------------------------ catálogo
LIMITE_APLICACAO = 2000  # o ERP corta a aplicação aqui, com aviso; a massa já vai no limite
NIVEIS_CATALOGO = ["CATEGORIA", "SISTEMA", "FAMILIA", "LINHA"]  # colunas da base, da raiz à folha


def _slug(texto: str) -> str:
    """Normaliza um trecho do caminho: sem acento, maiúsculo, só A-Z, 0-9 e hífen (a barra é o separador do caminho)."""
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9]+", "-", t).strip("-")


def id_no(caminho: list[str]) -> str:
    """external_id determinístico do nó: THA-CAT-<CAT>/<SIS>/<FAM>/<LIN>, normalizado e com até 200 caracteres."""
    return ("THA-CAT-" + "/".join(_slug(c) for c in caminho))[:200]


def caminho_do_produto(d: dict) -> list[str]:
    """Caminho do produto na árvore: pára no primeiro nível vazio (um nível vazio no meio não cria nó)."""
    caminho: list[str] = []
    for col in NIVEIS_CATALOGO:
        v = " ".join(str(d.get(col) or "").split())
        if not _slug(v):
            break
        caminho.append(v)
    return caminho


def montar_nos(caminhos: list[list[str]]) -> list[dict]:
    """Árvore a partir dos caminhos dos produtos: um nó por prefixo, o pai sempre antes do filho, irmãos em ordem alfabética (ordem 0, 1, 2...)."""
    nos: dict[str, dict] = {}
    for caminho in caminhos:
        for n in range(1, len(caminho) + 1):
            ext = id_no(caminho[:n])
            if ext not in nos:
                nos[ext] = {"external_id": ext, "ativo": "1", "codigo": _slug(caminho[n - 1])[:60], "nome": caminho[n - 1][:120],
                            "pai_external_id": id_no(caminho[:n - 1]) if n > 1 else "", "nivel": str(n), "ordem": ""}
    irmaos: dict[str, list[dict]] = {}
    for no in nos.values():
        irmaos.setdefault(no["pai_external_id"], []).append(no)
    for lista in irmaos.values():
        for i, no in enumerate(sorted(lista, key=lambda x: (x["nome"], x["external_id"]))):
            no["ordem"] = str(i)
    return sorted(nos.values(), key=lambda no: no["external_id"])  # o pai é prefixo do filho, então vem antes


PREFIXO_REFERENCIAS = "REFERENCIAS CRUZADAS -"


def parse_referencias(texto) -> list[tuple[str, str]]:
    """REFERENCIAS_CRUZADAS ('REFERENCIAS CRUZADAS - AMPRI: 24125, TRW: 16900255S; INDISA: CX450255') → até 3 pares (marca, código).

    Tira o prefixo, separa por ',' e ';' em 'MARCA: CÓDIGO'; no 'CÓD. ORIGINAL' com vários códigos separados por ' / ' fica o 1º.
    Pula par sem marca ou sem código e código acima de 30 caracteres.
    """
    t = " ".join(str(texto or "").split())
    if t.upper().startswith(PREFIXO_REFERENCIAS):
        t = t[len(PREFIXO_REFERENCIAS):]
    pares: list[tuple[str, str]] = []
    for item in re.split(r"[,;]", t):
        marca, sep, codigo = item.partition(":")
        marca, codigo = marca.strip(), codigo.split(" / ")[0].strip()
        if sep and marca and codigo and len(codigo) <= 30 and len(marca) <= 60 and (marca, codigo) not in pares:
            pares.append((marca, codigo))
    return pares[:k.MAX_REFERENCIAS]


def parse_oferece_junto(texto, existentes: set[str], proprio: str) -> list[str]:
    """OFERECA_JUNTO (códigos BAP separados por ',', '/', ';' ou espaço) → até 3 external_id THA-PRO-<código> de produtos que existem na massa (nunca o próprio)."""
    ids: list[str] = []
    for cod in re.split(r"[,/;\s]+", str(texto or "")):
        ext = f"THA-PRO-{cod}"
        if cod and ext in existentes and ext != proprio and ext not in ids:
            ids.append(ext)
    return ids[:k.MAX_OFERECE_JUNTO]


CATALOGO_PADRAO = RAIZ / "ferramentas" / "dados" / "base_bap_catalogo.csv"
COLUNAS_CATALOGO = {"CODIGO_BAP", "DESCRICAO", "STATUS_CADASTRO", "CATEGORIA", "SISTEMA", "FAMILIA", "LINHA", "APLICACAO", "REFERENCIAS_CRUZADAS", "OFERECA_JUNTO"}


def ler_catalogo(catalogo: Path) -> list[dict]:
    """Lê o extrato CSV (`;`) da base BAP ou, se for .xlsx, a aba PRODUTOS da base unificada. Só as colunas do cadastro (nunca preço ou estoque) são mantidas."""
    if Path(catalogo).suffix.lower() != ".xlsx":
        with open(catalogo, encoding="utf-8-sig", newline="") as f:
            return [{c: v for c, v in d.items() if c in COLUNAS_CATALOGO} for d in csv.DictReader(f, delimiter=";")]
    import openpyxl  # só para gerar a massa; o programa não depende dele
    wb = openpyxl.load_workbook(catalogo, read_only=True)
    linhas = wb["PRODUTOS"].iter_rows(values_only=True)
    cab = [str(c) for c in next(linhas)]
    return [{c: v for c, v in zip(cab, ln) if c in COLUNAS_CATALOGO} for ln in linhas]


def montar_produtos_e_nos(base: list[dict]) -> tuple[list[dict], list[dict]]:
    """Produtos (com o nó folha, a categoria, a aplicação, as referências e o oferece junto) e nós do catálogo."""
    base = [d for d in base if str(d.get("CODIGO_BAP") or "").strip()]
    caminhos = {cod: caminho_do_produto(d) for d in base for cod in [str(d["CODIGO_BAP"]).strip()]}
    nos = montar_nos([c for c in caminhos.values() if c])
    existentes = {f"THA-PRO-{str(d['CODIGO_BAP']).strip()}" for d in base}
    produtos = []
    for d in base:
        cod = str(d["CODIGO_BAP"]).strip()
        caminho = caminhos[cod]
        ncm = NCM_CATEGORIA.get(str(d.get("CATEGORIA")), "87089990")
        p = {"external_id": f"THA-PRO-{cod}", "ativo": "0" if str(d.get("STATUS_CADASTRO")) == "INATIVO" else "1", "sku": cod,
             "nome": str(d.get("DESCRICAO") or cod)[:120], "unidade": "UN", "marca": "BAP", "ncm": ncm, "cest": CEST_POR_NCM.get(ncm, ""),
             "catalogo_no_external_id": id_no(caminho) if caminho else "", "categoria": (caminho[0] if caminho else "")[:80],
             "aplicacao": " ".join(str(d.get("APLICACAO") or "").split())[:LIMITE_APLICACAO],
             "oferece_junto": "|".join(parse_oferece_junto(d.get("OFERECA_JUNTO"), existentes, f"THA-PRO-{cod}"))}
        for i, (marca, codigo) in enumerate(parse_referencias(d.get("REFERENCIAS_CRUZADAS")), start=1):
            p[f"referencia_{i}"], p[f"marca_referencia_{i}"] = codigo, marca
        produtos.append(p)
    return produtos, nos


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
        cidade, _ibge, cep_ini, _ = cidades[0]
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
        # Caixa Master embutida nos primeiros 200 produtos ativos (substitui produto_unidade.csv, RN-CAD-24)
        ativos_cm = 0
        for p in produtos:
            if p["ativo"] == "1" and ativos_cm < 200:
                p["caixa_master_unidade"] = "CX"
                p["caixa_master_quantidade"] = "10"
                p["caixa_master_ean"] = ""
                ativos_cm += 1
        gravar("catalogo_no", nos, seco)
        gravar("produto", produtos, seco)


def main(seco: bool) -> None:
    r = random.Random(SEMENTE)
    produtos = ler("produto")
    ativos = [p for p in produtos if p["ativo"] == "1"]
    vendedores = [v["external_id"] for v in ler("vendedor")]
    prazos = ler("prazo_pagamento")
    formas = {f["external_id"]: f["codigo"] for f in ler("forma_pagamento")}

    # preços: cada produto ativo na tabela de cada região com unidade base (UN) + preço próprio de Caixa Master (CX) quando houver (RN-CAD-24)
    precos = []
    for p in ativos:
        base = r.randint(990, 49990)
        un_base = (p.get("unidade") or "UN").strip().upper()
        cm_un = (p.get("caixa_master_unidade") or "").strip().upper()
        cm_qtd = float(p["caixa_master_quantidade"]) if (p.get("caixa_master_quantidade") or "").strip() else 0.0
        for uf, (fil, tab, _) in REGIOES.items():
            preco_un = int(base * r.uniform(0.92, 1.08))
            precos.append({
                "external_id": f"THA-PRE-{tab}-{p['sku']}", "ativo": "1",
                "tabela_external_id": f"THA-TAB-{tab}", "tabela_nome": f"Tabela {tab}",
                "vigencia_inicio": "2026-11-01", "produto_external_id": p["external_id"],
                "unidade": un_base, "preco_cents": str(preco_un), "filial_external_id": fil,
            })
            if cm_un and cm_qtd > 0:
                preco_cm = int(round(preco_un * cm_qtd * 0.95))
                precos.append({
                    "external_id": f"THA-PRE-{tab}-{p['sku']}-{cm_un}", "ativo": "1",
                    "tabela_external_id": f"THA-TAB-{tab}", "tabela_nome": f"Tabela {tab}",
                    "vigencia_inicio": "2026-11-01", "produto_external_id": p["external_id"],
                    "unidade": cm_un, "preco_cents": str(preco_cm), "filial_external_id": fil,
                })
    gravar("preco", precos, seco)

    # estoque: depósito 01 de cada filial; a matriz tem todos os ativos, as outras ~30%
    estoque = []
    for p in ativos:
        for uf, (fil, _, _) in REGIOES.items():
            if fil.endswith("001") or r.random() < 0.30:
                estoque.append({"external_id": f"THA-EST-{fil[-7:]}-01-{p['sku']}", "ativo": "1", "deposito_external_id": f"THA-DEP-{fil[-7:]}-01",
                                "deposito_nome": "Depósito 01", "produto_external_id": p["external_id"], "saldo": str(r.randint(0, 80)), "filial_external_id": fil})
    gravar("estoque", estoque, seco)

    # clientes: 89% PJ; 87% sem limite; 3 endereços IBGE embutidos (principal sempre; cobrança e entrega opcionais)
    ufs = list(PESOS_UF)
    clientes = []
    for i in range(1, TOTAL_CLIENTES + 1):
        uf = r.choices(ufs, weights=[PESOS_UF[u] for u in ufs])[0]
        cod_uf = k.CODIGO_UF[uf]
        fil, _, cidades = REGIOES[uf]
        cidade, cod_mun, cep_ini, cep_fim = r.choice(cidades)
        pj = r.random() < 0.89
        prazo = r.choice(prazos)
        dias = [int(d) for d in prazo["parcelas_dias"].split("/")]
        cli = {
            "external_id": f"THA-CLI-{i:06d}", "ativo": "0" if r.random() < 0.013 else "1",
            "razao_social": f"Autopecas Ficticia {i:04d} Ltda" if pj else f"Cliente Ficticio {i:04d}",
            "nome_fantasia": f"Autopecas {i:04d}" if pj else "", "documento": cnpj(i) if pj else cpf(i),
            "vendedor_external_id": r.choice(vendedores), "filial_external_id": fil,
            "limite_credito_cents": "0" if r.random() < 0.87 else str(r.choice(LIMITES)),
            "formas_pagamento": formas[prazo["forma_external_id"]], "prazo_medio_max_dias": str(round(sum(dias) / len(dias))),
            "endereco_principal_codigo_uf": cod_uf, "endereco_principal_uf": uf,
            "endereco_principal_codigo_municipio": cod_mun, "endereco_principal_municipio": cidade,
            "endereco_principal_bairro": r.choice(BAIRROS),
            "endereco_principal_cep": f"{r.randint(cep_ini, cep_fim):05d}{r.randint(0, 999):03d}",
            "endereco_principal_logradouro": f"{r.choice(RUAS)} {r.randint(1, 300)}",
            "endereco_principal_numero": str(r.randint(1, 2000)),
            "endereco_principal_complemento": "",
        }
        if r.random() < 0.05:
            cli.update({
                "endereco_cobranca_codigo_uf": cod_uf, "endereco_cobranca_uf": uf,
                "endereco_cobranca_codigo_municipio": cod_mun, "endereco_cobranca_municipio": cidade,
                "endereco_cobranca_bairro": r.choice(BAIRROS),
                "endereco_cobranca_cep": f"{r.randint(cep_ini, cep_fim):05d}{r.randint(0, 999):03d}",
                "endereco_cobranca_logradouro": f"Avenida Ficticia de Cobranca {r.randint(1, 99)}",
                "endereco_cobranca_numero": str(r.randint(1, 999)),
                "endereco_cobranca_complemento": "Sala 2",
            })
        if r.random() < 0.05:
            cli.update({
                "endereco_entrega_codigo_uf": cod_uf, "endereco_entrega_uf": uf,
                "endereco_entrega_codigo_municipio": cod_mun, "endereco_entrega_municipio": cidade,
                "endereco_entrega_bairro": r.choice(BAIRROS),
                "endereco_entrega_cep": f"{r.randint(cep_ini, cep_fim):05d}{r.randint(0, 999):03d}",
                "endereco_entrega_logradouro": f"Travessa Ficticia de Entrega {r.randint(1, 99)}",
                "endereco_entrega_numero": str(r.randint(1, 999)),
                "endereco_entrega_complemento": "",
            })
        clientes.append(cli)
    gravar("cliente", clientes, seco)


if __name__ == "__main__":
    seco = "--seco" in sys.argv
    cat = Path(sys.argv[sys.argv.index("--catalogo") + 1]) if "--catalogo" in sys.argv else None
    if cat is None and "--sem-catalogo" not in sys.argv and CATALOGO_PADRAO.exists():
        cat = CATALOGO_PADRAO
    cadastros_base(seco, cat)
    main(seco)
