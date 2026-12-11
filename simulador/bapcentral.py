"""Importador e sincronizador 1-clique da BAP Central para o Macuxi ERP (via Simulador e pacote da VM).

Lê exclusivamente a pasta local da BAP Central configurada pelo usuário (fora do Git):
- `RELATORIOS/DADOS/dClientesBap.csv.gz`
- `RELATORIOS/DADOS/ftTabelaPreco.csv.gz`
- `RELATORIOS/DADOS/ftEstoqueBap.csv.gz`
- `RELATORIOS/DADOS/ftNCC.csv.gz`
- `RELATORIOS/DADOS/ftPedidos.csv.gz`
- `RELATORIOS/DADOS/ftTitulos.csv.gz`
- `RELATORIOS/COORDENADAS_CLIENTES.json` (opcional)
- `planner_config.json` (hierarquia: gerente, supervisores e vendedores)
- `BAP Ajuda 2.0/BASE_BAP_UNIFICADA_PRODUTOS_BAP.xlsx` ou extrato `ferramentas/dados/base_bap_catalogo.csv`

Nenhum dado pessoal ou comercial real fica armazenado neste módulo ou no repositório.
"""
from __future__ import annotations

import csv
import gzip
import json
import os
import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from . import config
from . import contrato as k
from .api import ClienteApi, ErroAmigavel, Sincronizador
from .banco import Banco

# Mapeamento estrutural das 7 filiais padrão da BAP Central (código Protheus 7d → UF, cidade, IBGE, CEP, tabela padrão)
FILIAIS_BAP_PADRAO: dict[str, dict[str, str]] = {
    "0101001": {"uf": "MT", "cidade": "Cuiabá", "ibge": "5103403", "cep": "78000000", "tabela": "MT1", "nome": "BAP Filial 0101001 - MT"},
    "0101002": {"uf": "AM", "cidade": "Manaus", "ibge": "1302603", "cep": "69000000", "tabela": "AM1", "nome": "BAP Filial 0101002 - AM"},
    "0101003": {"uf": "AP", "cidade": "Macapá", "ibge": "1600303", "cep": "68900000", "tabela": "AP1", "nome": "BAP Filial 0101003 - AP"},
    "0101004": {"uf": "RR", "cidade": "Boa Vista", "ibge": "1400100", "cep": "69300000", "tabela": "RO1", "nome": "BAP Filial 0101004 - RR"},
    "0101005": {"uf": "PA", "cidade": "Belém", "ibge": "1501402", "cep": "66000000", "tabela": "PA1", "nome": "BAP Filial 0101005 - PA"},
    "0101006": {"uf": "MA", "cidade": "São Luís", "ibge": "2111300", "cep": "65000000", "tabela": "MA1", "nome": "BAP Filial 0101006 - MA"},
    "0101007": {"uf": "PA", "cidade": "Santarém", "ibge": "1506807", "cep": "68005000", "tabela": "SA1", "nome": "BAP Filial 0101007 - PA Santarém"},
}

UF_PARA_FILIAL_PADRAO: dict[str, str] = {
    "MT": "0101001",
    "AM": "0101002",
    "AP": "0101003",
    "RR": "0101004",
    "RO": "0101004",
    "PA": "0101005",
    "MA": "0101006",
}

# Tabelas legadas do Protheus que mapeiam para tabelas ativas de ftTabelaPreco
APELIDOS_TABELA_PRECO: dict[str, str] = {
    "MAN": "AM1",
    "AMP": "AP1",
    "BEL": "PA1",
    "MAT": "MT1",
    "SAO": "MA1",
    "SAN": "SA1",
    "RRM": "RO1",
}

FORMAS_PADRAO: list[tuple[str, str, str]] = [
    ("BOLETO", "BOLETO", "Boleto"),
    ("CREDITO", "CARTAO_CREDITO", "Cartão de crédito"),
    ("DEBITO", "CARTAO_DEBITO", "Cartão de débito"),
    ("DINHEIRO", "DINHEIRO", "Dinheiro"),
    ("PIX", "PIX", "PIX"),
]

PRAZOS_PADRAO_RAW = (
    "001|DINHEIRO|0|P/ A Vista;002|PIX|0|Deposito;003|BOLETO|2|P/ 02 Dias;004|BOLETO|4|P/ 04 Dias;"
    "005|BOLETO|7|P/ 07 Dias;006|BOLETO|7/15|P/ 07/15 Dias;007|BOLETO|5/10/15|P/ 5/10/15;"
    "008|BOLETO|14|P/ 14 Dias;009|BOLETO|7/14/21|P/ 7/14/21;010|BOLETO|15|P/ 15 Dias;"
    "011|BOLETO|7/14/21/28|P/ 7/14/21/28 Dias;012|BOLETO|21|P/ 21 Dias;"
    "013|BOLETO|7/14/21/28/35/42/49|P/ 7/14/21/28/35/42/49;014|BOLETO|10/20/30/40|P/ 10/20/30/40 Dias;"
    "015|BOLETO|10/20/30/40/50|P/ 10/20/30/40/50 Dias;016|BOLETO|30|P/ 30 Dias;"
    "017|BOLETO|20/40|P/ 20/40 Dias;018|BOLETO|30/45|P/ 30/45 Dias;"
    "019|BOLETO|20/30/40/50/60/70|P/ 20/30/40/50/60/70;020|BOLETO|45|P/ 45 Dias;"
    "021|BOLETO|15/30/45/60/75|P/ 15/30/45/60/75;022|BOLETO|30/60|P/ 30/60 Dias;"
    "023|BOLETO|30/45/60|P/ 30/45/60 Dias;024|BOLETO|60|P/ 60 Dias;"
    "025|BOLETO|30/45/60/75|P/ 30/45/60/75;026|BOLETO|30/45/60/75/90|P/ 30/45/60/75/90;"
    "027|BOLETO|30/60/90|P/ 30/60/90 Dias;028|BOLETO|30/60/90/120|P/ 30/60/90/120;"
    "029|BOLETO|30/60/90/120/150|P/ 30/60/90/120/150;032|BOLETO|120|P/ 120 Dias;"
    "033|DEBITO|0|Link P/ Cartao Debito;034|CREDITO|30|Link P/ Cartao Credito 1x;"
    "035|CREDITO|30/60|Link P/ Cartao Credito 2x;036|CREDITO|30/60/90|Link P/ Cartao Credito 3x;"
    "037|CREDITO|30/60/90/120|Link P/ Cartao Credito 4x;038|CREDITO|30/60/90/120/150|Link P/ Cartao Credito 5x;"
    "039|CREDITO|30/60/90/120/150/180|Link P/ Cartao Credito 6x;"
    "040|CREDITO|30/60/90/120/150/180/210|Link P/ Cartao Credito 7x;"
    "041|CREDITO|30/60/90/120/150/180/210/240|Link P/ Cartao Credito 8x;"
    "042|CREDITO|30/60/90/120/150/180/210/240/270|Link P/ Cartao Credito 9x;"
    "043|CREDITO|30/60/90/120/150/180/210/240/270/300|Link P/ Cartao Credito 10x;"
    "044|CREDITO|30/60/90/120/150/180/210/240/270/300/330|Link P/ Cartao Credito 11x;"
    "045|BOLETO|90|P/ 90;047|BOLETO|0/30/60/90|Faturamento C/ Entrada 30/60/90;"
    "048|BOLETO|0/30/60/90/120|Faturamento C/ Entrada 30/60/90/120;"
    "049|CREDITO|30/60/90/120/150/180/210/240/270/300/330/360|Link P/ Cartao De Credito 12x;"
    "051|BOLETO|0/14/21/28|Faturamento C/ Entrada 14/21/28;052|BOLETO|15/30/45|P/ 15/30/45 Dias;"
    "053|BOLETO|180|P/ 180;054|BOLETO|20/30/40|P/ 20/30/40;"
    "055|BOLETO|15/30/45/60/75/90|P/ 15/30/45/60/75/90 Dias;"
    "057|BOLETO|20/40/60/80/100|P/ 20,40,60,80,100 Dias;059|CREDITO|0/30|Entrada P/ Cartao Credito 1x;"
    "061|BOLETO|60/90|P/ 60/90;064|BOLETO|15/30|P/ 15/30 Dias;065|BOLETO|15/30/45|P/ 15/30/45 Dias;"
    "101|BOLETO|20/40/60|P/ 20/40/60;102|BOLETO|20/40/60/80|P/ 20/40/60/80;"
    "103|BOLETO|10/20/30|P/ 10/20/30 Dias;104|BOLETO|20/40/50/70|P / 20/40/50/70;"
    "105|BOLETO|15/30/45/60|P/ 15/30/45/60;110|BOLETO|20/30/40/50|P/ 20/30/40/50 Dias;"
    "111|BOLETO|40/50/60|P/ 40/50/60 Dias;Z21|BOLETO|21|P/ 21 Dias;Z60|BOLETO|60|P/ 60 Dias"
)

NCM_CATEGORIA = {"BATERIAS": "85071090", "LUBRIFICANTES": "27101932", "PNEUS": "40111000", "QUÍMICOS": "38190000"}
CEST_POR_NCM = {"87089990": "0107500", "85071090": "0105300", "27101932": "0600700", "40111000": "1600100"}
NIVEIS_CATALOGO = ("CATEGORIA", "SISTEMA", "FAMILIA", "LINHA")
LIMITE_APLICACAO = 2000
TIPOS_LINHA_CACHE = {"s", "i", "f", "d", "dt", "b", "n", ""}


@dataclass
class ResultadoExtracaoBapCentral:
    cadastros: dict[str, list[dict[str, str]]]
    hierarquia: list[dict]
    pedidos_historicos: list[dict]
    notas_historicas: list[dict]
    titulos_historicos: list[dict]
    avisos: list[str] = field(default_factory=list)

    def resumo_contagens(self) -> dict[str, int]:
        out = {cad: len(self.cadastros.get(cad, [])) for cad in k.ORDEM}
        out["hierarquia_pessoas"] = len(self.hierarquia)
        out["pedidos_historicos"] = len(self.pedidos_historicos)
        out["notas_historicas"] = len(self.notas_historicas)
        out["titulos_historicos"] = len(self.titulos_historicos)
        return out


def _limpar_celula(valor: object) -> str:
    txt = "" if valor is None else str(valor).strip()
    if len(txt) >= 3 and txt[0] == "~" and ":" in txt[:5]:
        txt = txt.split(":", 1)[1].strip()
    return txt


def _numero_float(valor: object, padrao: float = 0.0) -> float:
    txt = _limpar_celula(valor)
    if not txt:
        return padrao
    if "," in txt and "." in txt:
        txt = txt.replace(".", "").replace(",", ".")
    elif "," in txt:
        txt = txt.replace(",", ".")
    try:
        return float(txt)
    except ValueError:
        return padrao


def _para_centavos(valor: object, permitir_negativo: bool = False) -> int:
    c = int(round(_numero_float(valor, 0.0) * 100))
    return c if permitir_negativo else max(0, c)


def _normalizar_filial(bruto: object) -> str:
    d = re.sub(r"\D", "", _limpar_celula(bruto))
    if len(d) == 8 and d.startswith("4"):
        d = d[1:]
    if d in FILIAIS_BAP_PADRAO:
        return d
    return ""


def _normalizar_cod_vendedor(bruto: object) -> str:
    txt = _limpar_celula(bruto).upper()
    if not txt:
        return ""
    if txt.isdigit():
        return txt.zfill(6)
    return re.sub(r"[^A-Z0-9_-]+", "", txt)[:20]


def _slug(texto: str) -> str:
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9]+", "-", t).strip("-")


def _parse_data_iso(bruto: object) -> str:
    txt = _limpar_celula(bruto)
    if not txt:
        return ""
    txt = txt.split(" ")[0]
    for pat, ordem in (
        (r"^(\d{4})-(\d{2})-(\d{2})$", (1, 2, 3)),
        (r"^(\d{2})-(\d{2})-(\d{4})$", (3, 2, 1)),
        (r"^(\d{2})/(\d{2})/(\d{4})$", (3, 2, 1)),
        (r"^(\d{4})(\d{2})(\d{2})$", (1, 2, 3)),
    ):
        m = re.match(pat, txt)
        if m:
            y, mo, d = int(m.group(ordem[0])), int(m.group(ordem[1])), int(m.group(ordem[2]))
            try:
                return date(y, mo, d).isoformat()
            except ValueError:
                return ""
    return ""


def _parse_parcela(bruto: object) -> int:
    txt = _limpar_celula(bruto).upper()
    if not txt:
        return 1
    if txt.isdigit():
        return max(1, min(999, int(txt)))
    if len(txt) == 1 and "A" <= txt <= "Z":
        return ord(txt) - ord("A") + 1
    dig = re.sub(r"\D", "", txt)
    return max(1, min(999, int(dig))) if dig else 1


def _gerar_cnpj_filial(codigo_filial: str, ordem: int) -> str:
    """Gera CNPJ válido com DV para filial quando não vier na origem."""
    base = "11222333" + f"{ordem:04d}"
    p1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    def dv(b: str, pesos: list[int]) -> str:
        s = sum(int(a) * p for a, p in zip(b, pesos)) % 11
        return "0" if s < 2 else str(11 - s)
    d1 = dv(base, p1)
    d2 = dv(base + d1, [6] + p1)
    return base + d1 + d2


def _resolver_pasta_dados(pasta_bap_central: Path) -> tuple[Path, Path]:
    """Devolve (raiz_bap_central, pasta_dados_csv_gz)."""
    raiz = Path(pasta_bap_central).expanduser().resolve()
    if not raiz.exists():
        raise FileNotFoundError(f"Pasta da BAP Central não encontrada: {raiz}")
    candidatos = [
        raiz / "RELATORIOS" / "DADOS",
        raiz / "DADOS",
        raiz,
    ]
    for cand in candidatos:
        if (cand / "dClientesBap.csv.gz").exists() or (cand / "ftTabelaPreco.csv.gz").exists():
            raiz_real = cand.parent.parent if cand.name.upper() == "DADOS" and cand.parent.name.upper() == "RELATORIOS" else raiz
            return raiz_real, cand
    raise FileNotFoundError(
        f"Arquivos de dados da BAP Central (dClientesBap.csv.gz / ftTabelaPreco.csv.gz) não encontrados em {raiz}."
    )


def _ler_csv_gz(arquivo: Path) -> list[dict[str, str]]:
    """Lê .csv.gz da BAP Central tratando linha de tipos (2ª linha), prefixos `~i:` e colunas duplicadas."""
    if not arquivo.exists():
        return []
    linhas: list[dict[str, str]] = []
    with gzip.open(arquivo, "rt", encoding="utf-8-sig", errors="replace", newline="") as f:
        leitor = csv.reader(f, delimiter=";")
        cab_bruto = next(leitor, None)
        if not cab_bruto:
            return []
        # Preserva primeira e última ocorrência se houver cabeçalho duplicado (ex.: DA1_FILIAL;DA1_FILIAL)
        chaves: list[str] = []
        vistos: dict[str, int] = {}
        for col in cab_bruto:
            nome = col.strip()
            if not nome:
                chaves.append("")
                continue
            if nome in vistos:
                vistos[nome] += 1
                chaves.append(f"{nome}__{vistos[nome]}")
            else:
                vistos[nome] = 1
                chaves.append(nome)
        primeira = True
        for row in leitor:
            if not row or not any(c.strip() for c in row):
                continue
            if primeira:
                primeira = False
                if all(c.strip() in TIPOS_LINHA_CACHE for c in row):
                    continue
            d: dict[str, str] = {}
            for idx, chave in enumerate(chaves):
                if not chave:
                    continue
                val = _limpar_celula(row[idx]) if idx < len(row) else ""
                d[chave] = val
            linhas.append(d)
    return linhas


def _ler_catalogo_produtos(raiz_bap: Path, catalogo_fallback: Path | None = None) -> list[dict[str, str]]:
    colunas_validas = {
        "CODIGO_BAP", "DESCRICAO", "STATUS_CADASTRO", "CATEGORIA", "SISTEMA",
        "FAMILIA", "LINHA", "APLICACAO", "REFERENCIAS_CRUZADAS", "OFERECA_JUNTO",
    }
    candidatos: list[Path] = [
        raiz_bap / "BAP Ajuda 2.0" / "BASE_BAP_UNIFICADA_PRODUTOS_BAP.xlsx",
    ]
    if catalogo_fallback:
        candidatos.append(Path(catalogo_fallback))
    padrao_repo = config.pasta_programa() / "ferramentas" / "dados" / "base_bap_catalogo.csv"
    if padrao_repo not in candidatos:
        candidatos.append(padrao_repo)

    for arq in candidatos:
        if not arq.exists():
            continue
        if arq.suffix.lower() == ".csv":
            with open(arq, encoding="utf-8-sig", newline="") as f:
                return [{c: str(v or "") for c, v in d.items() if c in colunas_validas} for d in csv.DictReader(f, delimiter=";")]
        if arq.suffix.lower() == ".xlsx":
            try:
                import openpyxl  # type: ignore
                wb = openpyxl.load_workbook(arq, read_only=True)
                if "PRODUTOS" in wb.sheetnames:
                    it = wb["PRODUTOS"].iter_rows(values_only=True)
                    cab = [str(c or "") for c in next(it)]
                    return [{c: str(v or "") for c, v in zip(cab, ln) if c in colunas_validas} for ln in it]
            except Exception:  # noqa: BLE001
                continue
    return []


def _parse_referencias(texto: str) -> list[tuple[str, str]]:
    t = " ".join(str(texto or "").split())
    if t.upper().startswith("REFERENCIAS CRUZADAS -"):
        t = t[len("REFERENCIAS CRUZADAS -"):]
    pares: list[tuple[str, str]] = []
    for item in re.split(r"[,;]", t):
        marca, sep, codigo = item.partition(":")
        marca, codigo = marca.strip(), codigo.split(" / ")[0].strip()
        if sep and marca and codigo and len(codigo) <= 30 and len(marca) <= 60 and (marca, codigo) not in pares:
            pares.append((marca, codigo))
    return pares[:k.MAX_REFERENCIAS]


def _parse_oferece_junto(texto: str, existentes: set[str], proprio: str) -> list[str]:
    ids: list[str] = []
    for cod in re.split(r"[,/;\s]+", str(texto or "")):
        ext = f"BAP-PRO-{cod}"
        if cod and ext in existentes and ext != proprio and ext not in ids:
            ids.append(ext)
    return ids[:k.MAX_OFERECE_JUNTO]


def _separar_logradouro_numero(end_completo: str) -> tuple[str, str]:
    txt = " ".join(str(end_completo or "").split())
    if not txt:
        return "", ""
    m = re.match(r"^(.*?)[,\s]+(?:N[º°.]?\s*)?(\d{1,6}[A-Za-z]?|S/?N)$", txt, re.I)
    if m and m.group(1).strip():
        return m.group(1).strip()[:160], m.group(2).strip()[:20]
    return txt[:160], "S/N"


def extrair_bap_central(
    pasta_bap_central: Path | str,
    catalogo_fallback: Path | None = None,
) -> ResultadoExtracaoBapCentral:
    """Lê os arquivos atualizados da pasta local da BAP Central e devolve os 8 cadastros validados + pacote VM."""
    raiz_bap, pasta_dados = _resolver_pasta_dados(Path(pasta_bap_central))
    avisos: list[str] = []

    # 1. Filiais (7 filiais regionais da BAP Central)
    filiais: list[dict[str, str]] = []
    for idx, (cod_fil, info) in enumerate(sorted(FILIAIS_BAP_PADRAO.items()), start=1):
        filiais.append({
            "external_id": f"BAP-FIL-{cod_fil}",
            "ativo": "1",
            "codigo": cod_fil,
            "nome": info["nome"][:60],
            "cnpj": _gerar_cnpj_filial(cod_fil, idx),
            "crt": "3",
            "logradouro": "Distrito Comercial",
            "numero": str(idx * 100),
            "bairro": "Distrito Industrial",
            "cep": info["cep"],
            "cidade": info["cidade"],
            "uf": info["uf"],
            "regime_pis_cofins": "nao_cumulativo",
            "minimo_cif_cents": "150000",
            "minimo_faturamento_cents": "50000",
            "modalidade_frete_padrao": "cif",
        })

    # 2. Formas e prazos de pagamento
    formas: list[dict[str, str]] = [
        {"external_id": f"BAP-FOR-{a}", "ativo": "1", "codigo": b, "nome": c}
        for a, b, c in FORMAS_PADRAO
    ]
    prazos_por_cod: dict[str, dict[str, str]] = {}
    for item in PRAZOS_PADRAO_RAW.split(";"):
        cod, forma_cod, parc, desc = item.split("|")
        prazos_por_cod[cod.upper()] = {
            "external_id": f"BAP-PRZ-{cod.upper()}",
            "ativo": "1",
            "forma_external_id": f"BAP-FOR-{forma_cod}",
            "codigo": cod.upper(),
            "parcelas_dias": parc,
            "descricao": desc[:60],
            "valor_minimo_cents": "0",
        }

    # 3. Ler fontes da BAP Central
    raw_clientes = _ler_csv_gz(pasta_dados / "dClientesBap.csv.gz")
    raw_precos = _ler_csv_gz(pasta_dados / "ftTabelaPreco.csv.gz")
    raw_estoque = _ler_csv_gz(pasta_dados / "ftEstoqueBap.csv.gz")
    raw_ncc = _ler_csv_gz(pasta_dados / "ftNCC.csv.gz")
    raw_pedidos = _ler_csv_gz(pasta_dados / "ftPedidos.csv.gz")
    raw_titulos = _ler_csv_gz(pasta_dados / "ftTitulos.csv.gz")

    coords_por_cli: dict[str, tuple[float, float]] = {}
    arq_coords = raiz_bap / "RELATORIOS" / "COORDENADAS_CLIENTES.json"
    if arq_coords.exists():
        try:
            bruto_coords = json.loads(arq_coords.read_text(encoding="utf-8"))
            if isinstance(bruto_coords, dict):
                for chave, val in bruto_coords.items():
                    if isinstance(val, dict) and val.get("LATITUDE") is not None and val.get("LONGITUDE") is not None:
                        lat = _numero_float(val.get("LATITUDE"), 999.0)
                        lon = _numero_float(val.get("LONGITUDE"), 999.0)
                        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                            coords_por_cli[chave.strip()] = (lat, lon)
        except Exception:  # noqa: BLE001
            avisos.append("Não foi possível ler COORDENADAS_CLIENTES.json; clientes seguem sem lat/lon.")

    # 4. Hierarquia (planner_config.json) + Vendedores (planner + clientes + pedidos)
    hierarquia: list[dict] = []
    vendedores_por_cod: dict[str, dict[str, str]] = {}
    arq_planner = raiz_bap / "planner_config.json"
    if arq_planner.exists():
        try:
            planner = json.loads(arq_planner.read_text(encoding="utf-8"))
            for p in planner.get("pessoas") or []:
                if not isinstance(p, dict):
                    continue
                cargo = str(p.get("cargo") or "VENDEDOR").strip().upper()
                nome = " ".join(str(p.get("nome") or "").split())[:80]
                if not nome:
                    continue
                cod = _normalizar_cod_vendedor(p.get("cod_protheus") or p.get("cod_maxima") or _slug(nome)[:16])
                uf_base = str(p.get("uf_base") or "AM").strip().upper()
                fil_cod = UF_PARA_FILIAL_PADRAO.get(uf_base, "0101002")
                ativo_bool = bool(p.get("ativo", True))
                email_p = str(p.get("email") or "").strip().lower()[:160]
                responde_a = " ".join(str(p.get("responde_a") or "").split())[:80]
                pessoa_item = {
                    "external_id": f"BAP-USR-{cargo[:3]}-{cod or _slug(nome)[:16]}",
                    "vendedor_external_id": f"BAP-VEN-{cod}" if cargo == "VENDEDOR" and cod else "",
                    "cod_protheus": cod,
                    "nome": nome,
                    "cargo": cargo,
                    "perfil_erp": "gerente" if cargo == "GERENTE" else ("supervisor" if cargo == "SUPERVISOR" else "vendedor"),
                    "responde_a": responde_a,
                    "uf_base": uf_base,
                    "filial_external_id": f"BAP-FIL-{fil_cod}",
                    "email": email_p,
                    "ativo": ativo_bool,
                }
                hierarquia.append(pessoa_item)
                if cargo == "VENDEDOR" and cod:
                    vendedores_por_cod[cod] = {
                        "external_id": f"BAP-VEN-{cod}",
                        "ativo": "1" if ativo_bool else "0",
                        "nome": nome,
                        "filial_external_id": f"BAP-FIL-{fil_cod}",
                    }
        except Exception:  # noqa: BLE001
            avisos.append("Não foi possível ler planner_config.json; vendedores serão extraídos apenas das movimentações.")

    # Completa vendedores presentes em clientes e pedidos (garantia de integridade referencial)
    for row in raw_clientes:
        cod_v = _normalizar_cod_vendedor(row.get("A1_VEND"))
        if cod_v and cod_v not in vendedores_por_cod:
            uf_c = str(row.get("A1_EST") or "AM").strip().upper()
            fil_c = UF_PARA_FILIAL_PADRAO.get(uf_c, "0101002")
            vendedores_por_cod[cod_v] = {
                "external_id": f"BAP-VEN-{cod_v}",
                "ativo": "1",
                "nome": f"Vendedor {cod_v}",
                "filial_external_id": f"BAP-FIL-{fil_c}",
            }
    for row in raw_pedidos:
        cod_v = _normalizar_cod_vendedor(row.get("C5_VEND1"))
        if cod_v and cod_v not in vendedores_por_cod:
            fil_p = _normalizar_filial(row.get("D2_FILIAL") or row.get("D2FILIAL")) or "0101002"
            vendedores_por_cod[cod_v] = {
                "external_id": f"BAP-VEN-{cod_v}",
                "ativo": "1",
                "nome": f"Vendedor {cod_v}",
                "filial_external_id": f"BAP-FIL-{fil_p}",
            }
    vendedores = sorted(vendedores_por_cod.values(), key=lambda x: x["external_id"])

    # 5. Produtos com arvore_catalogo embutida (ADR 0035, sem cadastro separado catalogo_no) + stubs para SKUs extras
    base_cat = _ler_catalogo_produtos(raiz_bap, catalogo_fallback=catalogo_fallback)
    produtos_por_sku: dict[str, dict[str, str]] = {}
    existentes_pro = {f"BAP-PRO-{str(d.get('CODIGO_BAP') or '').strip()}" for d in base_cat if str(d.get("CODIGO_BAP") or "").strip()}

    for d in base_cat:
        sku = str(d.get("CODIGO_BAP") or "").strip()
        if not sku:
            continue
        caminho: list[str] = []
        for col in NIVEIS_CATALOGO:
            val = " ".join(str(d.get(col) or "").split())
            if not _slug(val):
                break
            caminho.append(val[:k.MAX_ARVORE_CATALOGO_CHARS])
        caminho = caminho[:k.NIVEL_MAXIMO_CATALOGO]
        ncm = NCM_CATEGORIA.get(str(d.get("CATEGORIA") or "").strip().upper(), "87089990")
        ext_pro = f"BAP-PRO-{sku}"
        prod: dict[str, str] = {
            "external_id": ext_pro[:200],
            "ativo": "0" if str(d.get("STATUS_CADASTRO") or "").strip().upper() == "INATIVO" else "1",
            "sku": sku[:60],
            "nome": (" ".join(str(d.get("DESCRICAO") or sku).split()) or sku)[:200],
            "unidade": "UN",
            "marca": "BAP",
            "ncm": ncm,
            "cest": CEST_POR_NCM.get(ncm, ""),
            "arvore_catalogo": "|".join(caminho),
            "categoria": (caminho[0] if caminho else "")[:80],
            "aplicacao": " ".join(str(d.get("APLICACAO") or "").split())[:LIMITE_APLICACAO],
            "oferece_junto": "|".join(_parse_oferece_junto(str(d.get("OFERECA_JUNTO") or ""), existentes_pro, ext_pro)),
        }
        for i, (marca_ref, cod_ref) in enumerate(_parse_referencias(str(d.get("REFERENCIAS_CRUZADAS") or "")), start=1):
            prod[f"referencia_{i}"] = cod_ref
            prod[f"marca_referencia_{i}"] = marca_ref
        produtos_por_sku[sku] = prod

    def _garantir_produto(sku_bruto: str, desc_bruta: str = "") -> str:
        sku = sku_bruto.strip()[:60]
        if not sku:
            return ""
        if sku not in produtos_por_sku:
            desc = (" ".join(desc_bruta.split()) or f"Produto {sku}")[:200]
            produtos_por_sku[sku] = {
                "external_id": f"BAP-PRO-{sku}"[:200],
                "ativo": "1",
                "sku": sku,
                "nome": desc,
                "unidade": "UN",
                "marca": "BAP",
                "ncm": "87089990",
                "cest": CEST_POR_NCM["87089990"],
            }
        return produtos_por_sku[sku]["external_id"]

    # 6. Preços (ftTabelaPreco.csv.gz)
    hoje_iso = date.today().isoformat()
    precos_map: dict[str, dict[str, str]] = {}
    tabela_para_filial: dict[str, str] = {}
    for row in raw_precos:
        fil = _normalizar_filial(row.get("DA1_FILIAL__2") or row.get("DA1_FILIAL"))
        tab = _limpar_celula(row.get("DA1_CODTAB")).upper()
        sku = _limpar_celula(row.get("DA1_CODPRO"))
        if not fil or not tab or not sku:
            continue
        preco_cents = _para_centavos(row.get("DA1_PRCVEN"))
        if preco_cents <= 0:
            continue
        pro_ext = _garantir_produto(sku, _limpar_celula(row.get("B1_DESC")))
        tab_ext = f"BAP-TAB-{tab}"
        tabela_para_filial[tab] = fil
        ext_pre = f"BAP-PRE-{fil}-{tab}-{sku}"[:200]
        precos_map[ext_pre] = {
            "external_id": ext_pre,
            "ativo": "1",
            "tabela_external_id": tab_ext,
            "tabela_nome": f"Tabela {tab}",
            "vigencia_inicio": hoje_iso,
            "produto_external_id": pro_ext,
            "unidade": "UN",
            "preco_cents": str(preco_cents),
            "filial_external_id": f"BAP-FIL-{fil}",
        }
    precos = sorted(precos_map.values(), key=lambda x: x["external_id"])

    # 7. Estoque (ftEstoqueBap.csv.gz)
    estoque_map: dict[str, dict[str, str]] = {}
    for row in raw_estoque:
        fil = _normalizar_filial(row.get("B2_FILIAL") or row.get("B2_FILIAL_ORIGINAL"))
        sku = _limpar_celula(row.get("B2_COD"))
        if not fil or not sku:
            continue
        loc = re.sub(r"[^A-Za-z0-9_-]+", "", _limpar_celula(row.get("B2_LOCAL")) or "01")[:10] or "01"
        pro_ext = _garantir_produto(sku, _limpar_celula(row.get("B1_DESC")))
        saldo = max(0.0, _numero_float(row.get("B2_QATU"), 0.0))
        saldo_txt = str(int(saldo)) if saldo.is_integer() else f"{saldo:.4f}".rstrip("0").rstrip(".")
        ext_est = f"BAP-EST-{fil}-{loc}-{sku}"[:200]
        estoque_map[ext_est] = {
            "external_id": ext_est,
            "ativo": "1",
            "deposito_external_id": f"BAP-DEP-{fil}-{loc}",
            "deposito_nome": f"Depósito {loc}",
            "produto_external_id": pro_ext,
            "saldo": saldo_txt,
            "filial_external_id": f"BAP-FIL-{fil}",
        }
    estoques = sorted(estoque_map.values(), key=lambda x: x["external_id"])

    # 8. NCC (crédito de devolução por cliente)
    ncc_por_cli: dict[str, int] = {}
    for row in raw_ncc:
        cod_c = _limpar_celula(row.get("E1_CLIENTE")).zfill(6) if _limpar_celula(row.get("E1_CLIENTE")).isdigit() else _limpar_celula(row.get("E1_CLIENTE"))
        loja_c = (_limpar_celula(row.get("E1_LOJA")) or "01").zfill(2)
        if not cod_c:
            continue
        saldo_ncc = _para_centavos(row.get("E1_SALDO") or row.get("E1_VALOR"))
        if saldo_ncc > 0:
            chave = f"{cod_c}-{loja_c}"
            ncc_por_cli[chave] = ncc_por_cli.get(chave, 0) + saldo_ncc

    # 9. Clientes (dClientesBap.csv.gz) — 100% vinculados a uma tabela_preco_external_id existente!
    tabelas_disponiveis = set(tabela_para_filial.keys())
    tabela_fallback_global = "AM1" if "AM1" in tabelas_disponiveis else (sorted(tabelas_disponiveis)[0] if tabelas_disponiveis else "AM1")

    def _resolver_tabela_e_filial_cliente(tab_bruta: str, uf: str) -> tuple[str, str]:
        tab = tab_bruta.strip().upper()
        if tab in APELIDOS_TABELA_PRECO:
            tab = APELIDOS_TABELA_PRECO[tab]
        if tab in tabelas_disponiveis:
            return tab, tabela_para_filial[tab]
        fil_uf = UF_PARA_FILIAL_PADRAO.get(uf, "0101002")
        tab_uf = FILIAIS_BAP_PADRAO[fil_uf]["tabela"]
        if tab_uf in tabelas_disponiveis:
            return tab_uf, tabela_para_filial[tab_uf]
        return tabela_fallback_global, tabela_para_filial.get(tabela_fallback_global, fil_uf)

    clientes_map: dict[str, dict[str, str]] = {}
    cliente_cod_para_ext: dict[str, str] = {}
    for row in raw_clientes:
        cod_c = _limpar_celula(row.get("A1_COD"))
        if not cod_c:
            continue
        cod_norm = cod_c.zfill(6) if cod_c.isdigit() else cod_c
        loja = (_limpar_celula(row.get("A1_LOJA")) or "01").zfill(2)
        chave_cli = f"{cod_norm}-{loja}"
        ext_cli = f"BAP-CLI-{chave_cli}"[:200]

        uf = _limpar_celula(row.get("A1_EST")).upper()
        if uf not in k.CODIGO_UF:
            uf = "AM"
        cod_uf = k.CODIGO_UF[uf]
        tab_cod, fil_cod = _resolver_tabela_e_filial_cliente(_limpar_celula(row.get("A1_TABELA")), uf)

        razao = " ".join(_limpar_celula(row.get("A1_NOME")).split())[:160]
        if not razao:
            razao = f"Cliente {chave_cli}"
        fantasia = " ".join(_limpar_celula(row.get("A1_NREDUZ")).split())[:160]

        doc = re.sub(r"\D", "", _limpar_celula(row.get("A1_CGC")))
        if doc and not (k.cpf_valido(doc) if len(doc) == 11 else (len(doc) == 14 and k.cnpj_valido(doc))):
            doc = ""

        ie = re.sub(r"[^A-Za-z0-9]", "", _limpar_celula(row.get("A1_INSCR")))[:20]
        suframa = re.sub(r"\D", "", _limpar_celula(row.get("A1_SUFRAMA")))
        if not re.match(k.INSCRICAO_SUFRAMA_PADRAO, suframa):
            suframa = ""

        ddd = re.sub(r"\D", "", _limpar_celula(row.get("A1_DDD")))
        tel = re.sub(r"\D", "", _limpar_celula(row.get("A1_TEL")))
        telefone = (ddd + tel)[:30] if tel else ""
        email = _limpar_celula(row.get("A1_EMAIL")).lower().split(";")[0].split(",")[0].strip()[:160]
        if email and "@" not in email:
            email = ""

        cod_vend = _normalizar_cod_vendedor(row.get("A1_VEND"))
        vend_ext = f"BAP-VEN-{cod_vend}" if cod_vend in vendedores_por_cod else ""

        # Condição / forma de pagamento / prazo médio
        cond_cod = _limpar_celula(row.get("A1_COND")).upper()
        if cond_cod and cond_cod not in prazos_por_cod:
            prazos_por_cod[cond_cod] = {
                "external_id": f"BAP-PRZ-{cond_cod}",
                "ativo": "1",
                "forma_external_id": "BAP-FOR-BOLETO",
                "codigo": cond_cod[:20],
                "parcelas_dias": "30",
                "descricao": f"Condição {cond_cod}"[:60],
                "valor_minimo_cents": "0",
            }
        prazo_info = prazos_por_cod.get(cond_cod)
        forma_cod = "BOLETO"
        prazo_medio = 30
        if prazo_info:
            f_id = prazo_info["forma_external_id"].replace("BAP-FOR-", "")
            forma_cod = {"CREDITO": "CARTAO_CREDITO", "DEBITO": "CARTAO_DEBITO"}.get(f_id, f_id)
            dias_lista = [int(d) for d in prazo_info["parcelas_dias"].split("/") if d.isdigit()]
            if dias_lista:
                prazo_medio = round(sum(dias_lista) / len(dias_lista))

        limite_cents = _para_centavos(row.get("Limite") or row.get("A1_LC"))
        saldo_disp_cents = _para_centavos(row.get("Saldo Disponivel"))
        ncc_cents = ncc_por_cli.get(chave_cli, 0)

        status_txt = _limpar_celula(row.get("STATUS")).upper()
        msblql = _limpar_celula(row.get("A1_MSBLQL"))
        ativo_cli = "0" if (status_txt == "INATIVO" or msblql == "1") else "1"

        # Endereço principal com IBGE 7 dígitos
        cod_mun5 = re.sub(r"\D", "", _limpar_celula(row.get("A1_COD_MUN")))
        if len(cod_mun5) == 7 and cod_mun5[:2] == cod_uf:
            cod_mun7 = cod_mun5
        elif len(cod_mun5) == 5:
            cod_mun7 = cod_uf + cod_mun5
        elif len(cod_mun5) > 0 and len(cod_mun5) < 5:
            cod_mun7 = cod_uf + cod_mun5.zfill(5)
        else:
            cod_mun7 = FILIAIS_BAP_PADRAO.get(fil_cod, FILIAIS_BAP_PADRAO["0101002"])["ibge"]
            if cod_mun7[:2] != cod_uf:
                cod_mun7 = ""

        cep = re.sub(r"\D", "", _limpar_celula(row.get("A1_CEP")))
        if len(cep) != 8:
            cep = ""
        logr, num = _separar_logradouro_numero(_limpar_celula(row.get("A1_END")))
        mun_nome = " ".join(_limpar_celula(row.get("A1_MUN")).split())[:120]
        bairro = " ".join(_limpar_celula(row.get("A1_BAIRRO")).split())[:60]
        compl = " ".join(_limpar_celula(row.get("A1_COMPLEM")).split())[:60]

        cli: dict[str, str] = {
            "external_id": ext_cli,
            "ativo": ativo_cli,
            "razao_social": razao,
            "nome_fantasia": fantasia,
            "documento": doc,
            "inscricao_estadual": ie,
            "vendedor_external_id": vend_ext,
            "filial_external_id": f"BAP-FIL-{fil_cod}",
            "tabela_preco_external_id": f"BAP-TAB-{tab_cod}",
            "limite_credito_cents": str(limite_cents),
            "credito_disponivel_cents": str(saldo_disp_cents),
            "credito_devolucao_cents": str(ncc_cents),
            "inscricao_suframa": suframa,
            "telefone": telefone,
            "email": email,
            "formas_pagamento": forma_cod if forma_cod in k.FORMAS_ACEITAS else "BOLETO",
            "prazo_medio_max_dias": str(max(0, prazo_medio)),
            "endereco_principal_codigo_uf": cod_uf,
            "endereco_principal_uf": uf,
            "endereco_principal_codigo_municipio": cod_mun7,
            "endereco_principal_municipio": mun_nome,
            "endereco_principal_bairro": bairro,
            "endereco_principal_cep": cep,
            "endereco_principal_logradouro": logr,
            "endereco_principal_numero": num,
            "endereco_principal_complemento": compl,
        }

        if chave_cli in coords_por_cli:
            lat, lon = coords_por_cli[chave_cli]
            cli["latitude"] = f"{lat:.6f}"
            cli["longitude"] = f"{lon:.6f}"

        clientes_map[ext_cli] = cli
        cliente_cod_para_ext.setdefault(cod_norm, ext_cli)
        cliente_cod_para_ext[chave_cli] = ext_cli

    # 10. Pedidos históricos + Notas históricas (ftPedidos.csv.gz)
    pedidos_agrup: dict[tuple[str, str], dict] = {}
    notas_map: dict[str, dict] = {}
    for row in raw_pedidos:
        fil = _normalizar_filial(row.get("D2_FILIAL") or row.get("D2FILIAL"))
        num_ped = _limpar_celula(row.get("D2_PEDIDO") or row.get("NUM_PEDIDO"))
        sku = _limpar_celula(row.get("D2_COD"))
        if not fil or not num_ped or not sku:
            continue
        tipo_mov = _limpar_celula(row.get("TIPO")).upper()
        if tipo_mov in ("TRF",):
            continue
        pro_ext = _garantir_produto(sku)
        cod_cli = _limpar_celula(row.get("D2_CLIENTE"))
        cod_cli_norm = cod_cli.zfill(6) if cod_cli.isdigit() else cod_cli
        cli_ext = cliente_cod_para_ext.get(cod_cli_norm) or cliente_cod_para_ext.get(f"{cod_cli_norm}-01")
        if not cli_ext:
            continue
        cod_v = _normalizar_cod_vendedor(row.get("C5_VEND1"))
        vend_ext = f"BAP-VEN-{cod_v}" if cod_v in vendedores_por_cod else ""
        emissao = _parse_data_iso(row.get("D2_EMISSAO") or row.get("DATA_PEDIDO")) or hoje_iso
        cond_cod = _limpar_celula(row.get("C5_CONDPAG")).upper()
        doc_nf = re.sub(r"\D", "", _limpar_celula(row.get("D2_DOC") or row.get("NUM_NF")))
        serie_nf = re.sub(r"\D", "", _limpar_celula(row.get("D2_SERIE")) or "1") or "1"
        st_venda = _limpar_celula(row.get("STATUS VENDA")).upper()
        qtd = max(1.0, abs(_numero_float(row.get("D2_QUANT"), 1.0)))
        qtd_escala4 = max(1, int(round(qtd * 10_000)))
        preco_unit_cents = _para_centavos(row.get("PRECO_VENDA"))
        preco_tab_cents = _para_centavos(row.get("PRECO_TABELA")) or preco_unit_cents
        total_item_cents = _para_centavos(row.get("VALOR TOTAL")) or int(round(preco_unit_cents * qtd))

        chave_ped = (fil, num_ped)
        ped = pedidos_agrup.get(chave_ped)
        if ped is None:
            status_erp = "cancelado" if "DEVOLUÇÃO TOTAL" in st_venda else ("faturado" if doc_nf else "aprovado")
            ped = {
                "external_id": f"BAP-PED-{fil}-{num_ped}"[:64],
                "filial_external_id": f"BAP-FIL-{fil}",
                "cliente_external_id": cli_ext,
                "vendedor_external_id": vend_ext,
                "condicao_external_id": f"BAP-PRZ-{cond_cod}" if cond_cod in prazos_por_cod else "",
                "emitido_em": f"{emissao}T12:00:00.000Z",
                "status": status_erp,
                "doc_nf": doc_nf,
                "serie_nf": int(serie_nf) if serie_nf.isdigit() else 1,
                "total_cents": 0,
                "itens": [],
            }
            pedidos_agrup[chave_ped] = ped

        seq = len(ped["itens"]) + 1
        ped["itens"].append({
            "sequencia": seq,
            "produto_external_id": pro_ext,
            "sku": sku[:60],
            "quantidade_escala4": qtd_escala4,
            "preco_unitario_cents": preco_unit_cents,
            "preco_tabela_cents": preco_tab_cents,
            "total_cents": total_item_cents,
        })
        ped["total_cents"] += total_item_cents

        if doc_nf:
            num_nf_int = int(doc_nf) if doc_nf.isdigit() else 0
            ser_int = int(serie_nf) if serie_nf.isdigit() else 1
            if num_nf_int > 0:
                nf_ext = f"BAP-NF-{fil}-{ser_int}-{num_nf_int}"[:64]
                nf = notas_map.get(nf_ext)
                if nf is None:
                    nf = {
                        "external_id": nf_ext,
                        "filial_external_id": f"BAP-FIL-{fil}",
                        "cliente_external_id": cli_ext,
                        "vendedor_external_id": vend_ext,
                        "pedido_external_id": ped["external_id"],
                        "serie": min(999, ser_int),
                        "numero": min(999_999_999, num_nf_int),
                        "emitida_em": f"{emissao}T14:00:00.000Z",
                        "status": "cancelada" if "DEVOLUÇÃO TOTAL" in st_venda else "autorizada",
                        "total_cents": 0,
                    }
                    notas_map[nf_ext] = nf
                nf["total_cents"] += total_item_cents

    # 11. Títulos a receber históricos (ftTitulos.csv.gz) + notas de suporte quando a NF for mais antiga que ftPedidos
    titulos_map: dict[str, dict] = {}
    for row in raw_titulos:
        fil = _normalizar_filial(row.get("E1_FILIAL"))
        cod_cli = _limpar_celula(row.get("E1_CLIENTE"))
        if not fil or not cod_cli:
            continue
        cod_cli_norm = cod_cli.zfill(6) if cod_cli.isdigit() else cod_cli
        loja = (_limpar_celula(row.get("E1_LOJA")) or "01").zfill(2)
        cli_ext = cliente_cod_para_ext.get(f"{cod_cli_norm}-{loja}") or cliente_cod_para_ext.get(cod_cli_norm)
        if not cli_ext:
            continue
        num_doc = re.sub(r"\D", "", _limpar_celula(row.get("E1_NUM")))
        pref = re.sub(r"\D", "", _limpar_celula(row.get("E1_PREFIXO")) or "1") or "1"
        if not num_doc or not num_doc.isdigit():
            continue
        num_nf_int = min(999_999_999, int(num_doc))
        ser_int = min(999, int(pref)) if pref.isdigit() else 1
        parcela = _parse_parcela(row.get("E1_PARCELA"))
        valor_cents = _para_centavos(row.get("E1_VALOR"))
        if valor_cents <= 0:
            continue
        saldo_cents = min(valor_cents, _para_centavos(row.get("E1_SALDO")))
        emissao = _parse_data_iso(row.get("E1_EMISSAO")) or hoje_iso
        vencimento = _parse_data_iso(row.get("E1_VENCREA")) or emissao
        atraso = int(round(_numero_float(row.get("ATRASO"), 0.0)))

        nf_ext = f"BAP-NF-{fil}-{ser_int}-{num_nf_int}"[:64]
        if nf_ext not in notas_map:
            notas_map[nf_ext] = {
                "external_id": nf_ext,
                "filial_external_id": f"BAP-FIL-{fil}",
                "cliente_external_id": cli_ext,
                "vendedor_external_id": clientes_map[cli_ext].get("vendedor_external_id", ""),
                "pedido_external_id": "",
                "serie": ser_int,
                "numero": num_nf_int,
                "emitida_em": f"{emissao}T14:00:00.000Z",
                "status": "autorizada",
                "total_cents": valor_cents,
            }

        tit_ext = f"BAP-TIT-{fil}-{ser_int}-{num_nf_int}-{parcela}"[:64]
        titulos_map[tit_ext] = {
            "external_id": tit_ext,
            "nota_external_id": nf_ext,
            "filial_external_id": f"BAP-FIL-{fil}",
            "cliente_external_id": cli_ext,
            "parcela": parcela,
            "total_parcelas": parcela,
            "emissao": emissao,
            "vencimento": vencimento,
            "valor_cents": valor_cents,
            "saldo_cents": saldo_cents,
            "status": "aberto" if saldo_cents > 0 else "baixado",
            "atraso_dias": atraso,
        }

    # Ajusta total_parcelas de cada título pela maior parcela da mesma nota
    max_parcela_nf: dict[str, int] = {}
    for t in titulos_map.values():
        nf_ext = t["nota_external_id"]
        if t["parcela"] > max_parcela_nf.get(nf_ext, 1):
            max_parcela_nf[nf_ext] = t["parcela"]
    for t in titulos_map.values():
        t["total_parcelas"] = max_parcela_nf.get(t["nota_external_id"], t["parcela"])

    # Monta dicionário final dos 8 cadastros (ADR 0035) e valida 100% contra contrato.para_registro()
    cadastros: dict[str, list[dict[str, str]]] = {
        "filial": filiais,
        "vendedor": vendedores,
        "forma_pagamento": formas,
        "prazo_pagamento": sorted(prazos_por_cod.values(), key=lambda x: x["external_id"]),
        "produto": sorted(produtos_por_sku.values(), key=lambda x: x["external_id"]),
        "preco": precos,
        "estoque": estoques,
        "cliente": sorted(clientes_map.values(), key=lambda x: x["external_id"]),
    }

    for cad in k.ORDEM:
        validos: list[dict[str, str]] = []
        invalidos = 0
        for ln in cadastros[cad]:
            _, errs = k.para_registro(cad, ln)
            if errs:
                invalidos += 1
            else:
                validos.append(ln)
        cadastros[cad] = validos
        if invalidos:
            avisos.append(f"{k.ROTULOS[cad]}: {invalidos} linha(s) fora do formato do ERP foram descartadas.")

    return ResultadoExtracaoBapCentral(
        cadastros=cadastros,
        hierarquia=hierarquia,
        pedidos_historicos=list(pedidos_agrup.values()),
        notas_historicas=list(notas_map.values()),
        titulos_historicos=list(titulos_map.values()),
        avisos=avisos,
    )


def gravar_pacote_vm(
    extracao: ResultadoExtracaoBapCentral,
    arquivo_destino: Path | str,
    codigo_empresa: str = "thathyany",
) -> Path:
    """Grava o pacote privado JSON (hierarquia + pedidos + notas + títulos) fora de qualquer repositório Git."""
    destino = Path(arquivo_destino).expanduser().resolve()
    # Proteção: nunca gravar pacote real dentro do repositório do Simulador
    pasta_repo = config.pasta_programa().resolve()
    try:
        destino.relative_to(pasta_repo)
        raise ValueError(
            "Por segurança (LGPD), o pacote privado da VM não pode ser gravado dentro da pasta do repositório."
        )
    except ValueError as err:
        if "não pode ser gravado" in str(err):
            raise
    destino.parent.mkdir(parents=True, exist_ok=True)
    pacote = {
        "versao_pacote": 1,
        "gerado_em": k.agora_utc(),
        "codigo_empresa": codigo_empresa,
        "resumo": extracao.resumo_contagens(),
        "hierarquia": extracao.hierarquia,
        "pedidos_historicos": extracao.pedidos_historicos,
        "notas_historicas": extracao.notas_historicas,
        "titulos_historicos": extracao.titulos_historicos,
    }
    destino.write_text(json.dumps(pacote, ensure_ascii=False), encoding="utf-8")
    return destino


def _rodar_git(cmd: list[str], cwd: Path | None = None, timeout_s: int = 180) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GCM_INTERACTIVE", "never")
    kwargs: dict = {
        "cwd": str(cwd) if cwd else None,
        "env": env,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout_s,
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run(cmd, **kwargs)


def _commit_curto_git(pasta: Path) -> str:
    try:
        r = _rodar_git(["git", "-C", str(pasta), "rev-parse", "--short", "HEAD"], timeout_s=15)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def garantir_repo_bap_central(
    pasta_destino: Path | str,
    url_repo: str = "",
    aviso: Callable[[str], None] = print,
    timeout_s: int = 180,
) -> dict:
    """Clona a BAP Central do GitHub para `pasta_destino` (se ainda não existir) ou executa `git pull --ff-only`.

    - Usa exclusivamente as credenciais já configuradas no Git/Windows do usuário (nenhum token fica no Simulador).
    - Se a pasta já existir com arquivos locais sem `.git`, preserva os arquivos e segue normalmente.
    - Em caso de falha de rede ou autenticação, nunca trava o Simulador: devolve status e aviso amigável.
    """
    destino = Path(pasta_destino).expanduser()
    url = (url_repo or "").strip()
    git_bin = shutil.which("git")

    # 1. Pasta já é um clone Git -> atualiza com pull --ff-only
    if (destino / ".git").exists():
        if not git_bin:
            msg = "Git não encontrado no PATH; usando a cópia local existente da BAP Central."
            aviso(msg)
            return {"ok": False, "acao": "sem_git", "pasta": str(destino), "detalhe": msg}
        aviso(f"Atualizando repositório da BAP Central em {destino} (git pull)...")
        try:
            r = _rodar_git([git_bin, "-C", str(destino), "pull", "--ff-only"], timeout_s=timeout_s)
        except subprocess.TimeoutExpired:
            msg = "Tempo esgotado ao atualizar BAP Central do GitHub; usando a cópia local existente."
            aviso(msg)
            return {"ok": False, "acao": "timeout", "pasta": str(destino), "detalhe": msg}
        except OSError as err:
            msg = f"Não foi possível executar o Git ({err}); usando a cópia local existente."
            aviso(msg)
            return {"ok": False, "acao": "erro_exec", "pasta": str(destino), "detalhe": msg}
        if r.returncode == 0:
            sha = _commit_curto_git(destino)
            info = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else "atualizado"
            aviso(f"BAP Central atualizada do GitHub ({destino} · commit {sha or '-'} · {info}).")
            return {"ok": True, "acao": "atualizado", "pasta": str(destino), "commit": sha, "detalhe": info}
        err_txt = ((r.stderr or r.stdout or "").strip().splitlines() or ["erro desconhecido"])[-1][:220]
        msg = f"Não foi possível atualizar BAP Central do GitHub ({err_txt}). Usando dados locais existentes."
        aviso(msg)
        return {"ok": False, "acao": "pull_erro", "pasta": str(destino), "detalhe": err_txt}

    # 2. Pasta já existe com arquivos mas não é clone Git -> preserva sem sobrescrever
    if destino.exists() and any(destino.iterdir()):
        aviso(f"Pasta local da BAP Central ({destino}) já possui arquivos (sem .git); usando dados locais.")
        return {"ok": True, "acao": "local", "pasta": str(destino), "detalhe": "pasta local existente"}

    # 3. Pasta não existe (ou está vazia) -> clona do GitHub
    if not url:
        msg = f"Pasta da BAP Central não encontrada ({destino}) e nenhum repositório Git foi configurado."
        aviso(msg)
        return {"ok": False, "acao": "sem_url", "pasta": str(destino), "detalhe": msg}
    if not git_bin:
        msg = "Git não encontrado no Windows. Instale o Git for Windows para clonar a BAP Central automaticamente."
        aviso(msg)
        return {"ok": False, "acao": "sem_git", "pasta": str(destino), "detalhe": msg}

    destino.parent.mkdir(parents=True, exist_ok=True)
    aviso(f"Clonando BAP Central do GitHub para {destino} (git clone --depth 1)...")
    try:
        r = _rodar_git([git_bin, "clone", "--depth", "1", url, str(destino)], timeout_s=timeout_s)
    except subprocess.TimeoutExpired:
        msg = "Tempo esgotado ao clonar a BAP Central do GitHub."
        aviso(msg)
        return {"ok": False, "acao": "timeout", "pasta": str(destino), "detalhe": msg}
    except OSError as err:
        msg = f"Não foi possível executar o Git ({err})."
        aviso(msg)
        return {"ok": False, "acao": "erro_exec", "pasta": str(destino), "detalhe": msg}

    if r.returncode == 0:
        sha = _commit_curto_git(destino)
        aviso(f"BAP Central clonada com sucesso em {destino} (commit {sha or '-'}).")
        return {"ok": True, "acao": "clonado", "pasta": str(destino), "commit": sha, "detalhe": "clone concluído"}

    err_txt = ((r.stderr or r.stdout or "").strip().splitlines() or ["erro desconhecido"])[-1][:220]
    msg = (
        f"Não foi possível clonar BAP Central para {destino} ({err_txt}). "
        f"Confira a internet e o login do Git/GitHub no Windows."
    )
    aviso(msg)
    return {"ok": False, "acao": "clone_erro", "pasta": str(destino), "detalhe": err_txt}


class SincronizadorBapCentral:
    """Orquestrador de 1 clique: atualiza Git da BAP Central → importa no SQLite → envia ao ERP via REST /v1."""

    def __init__(
        self,
        banco: Banco,
        cliente: ClienteApi | None,
        pasta_bap_central: Path | str,
        url_repo_bap_central: str = "",
        aviso: Callable[[str], None] = print,
        ao_erro_403: Callable[[ErroAmigavel], None] | None = None,
    ):
        self.banco = banco
        self.cliente = cliente
        self.pasta_bap_central = Path(pasta_bap_central)
        self.url_repo_bap_central = (url_repo_bap_central or "").strip()
        self.aviso = aviso
        self.ao_erro_403 = ao_erro_403
        self.cancelado = False
        self._sinc: Sincronizador | None = None

    def cancelar(self) -> None:
        self.cancelado = True
        if self._sinc:
            self._sinc.cancelado = True

    def executar(
        self,
        zerar_local: bool = False,
        enviar_erp: bool = True,
        salvar_pacote_vm: bool = False,
        arquivo_pacote_vm: Path | None = None,
        codigo_empresa: str = "thathyany",
        atualizar_git: bool = True,
        modo_envio: str = "delta",
    ) -> dict:
        if modo_envio not in ("delta", "completo"):
            raise ValueError("modo_envio deve ser 'delta' ou 'completo'")
        # Carga completa sempre substitui o banco local para garantir que o conjunto enviado reflita 100% da BAP Central
        if modo_envio == "completo":
            zerar_local = True

        git_res: dict | None = None
        if atualizar_git and (self.url_repo_bap_central or (self.pasta_bap_central / ".git").exists()):
            git_res = garantir_repo_bap_central(
                self.pasta_bap_central,
                url_repo=self.url_repo_bap_central,
                aviso=self.aviso,
            )
            if self.cancelado:
                return {"cancelado": True, "git": git_res}

        self.aviso(f"Lendo dados atualizados da BAP Central em: {self.pasta_bap_central}")
        extracao = extrair_bap_central(self.pasta_bap_central)
        for av in extracao.avisos:
            self.aviso(f"Aviso BAP Central: {av}")

        if self.cancelado:
            return {"cancelado": True, "git": git_res, "resumo": extracao.resumo_contagens()}

        if zerar_local:
            self.aviso("Zerando cadastros antigos no banco local do Simulador...")
            self.banco.limpar_cadastros()

        importado: dict[str, dict] = {}
        for cad in k.ORDEM:
            if self.cancelado:
                return {"cancelado": True, "git": git_res, "importado": importado}
            res = self.banco.importar_linhas(cad, extracao.cadastros[cad])
            importado[cad] = res
            self.aviso(
                f"BAP Central → SQLite ({k.ROTULOS[cad]}): "
                f"{res['novas']} novas, {res['alteradas']} alteradas, {res['iguais']} iguais."
            )

        caminho_pacote: str | None = None
        if salvar_pacote_vm:
            destino = arquivo_pacote_vm or (config.pasta_dados() / "carga_vm" / f"pacote_vm_{codigo_empresa.lower()}.json")
            caminho_pacote = str(gravar_pacote_vm(extracao, destino, codigo_empresa=codigo_empresa))
            self.aviso(
                f"Pacote privado da VM gravado fora do Git: {caminho_pacote} "
                f"({len(extracao.hierarquia)} pessoas, {len(extracao.pedidos_historicos)} pedidos, "
                f"{len(extracao.notas_historicas)} notas, {len(extracao.titulos_historicos)} títulos)."
            )

        envio: dict | None = None
        if enviar_erp:
            if self.cliente is None:
                raise ValueError("Configure a chave da API na aba Empresa para enviar ao ERP.")
            rot_modo = "carga completa (inativa antigos no ERP)" if modo_envio == "completo" else "delta"
            self.aviso(f"Enviando cadastros da BAP Central ao Macuxi ERP ({self.cliente.prefixo} · modo {rot_modo})...")
            self._sinc = Sincronizador(
                self.banco,
                self.cliente,
                aviso=self.aviso,
                ao_erro_403=self.ao_erro_403,
            )
            envio = self._sinc.rodada(modo=modo_envio)

        return {
            "cancelado": self.cancelado,
            "modo_envio": modo_envio,
            "git": git_res,
            "resumo": extracao.resumo_contagens(),
            "importado": importado,
            "envio": envio,
            "pacote_vm": caminho_pacote,
            "avisos": extracao.avisos,
        }
