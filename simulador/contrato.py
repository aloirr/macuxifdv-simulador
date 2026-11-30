"""Contrato da API de entrada do Macuxi ERP (/v1/entrada), espelhado do `packages/platform-sdk/src/hub-v1.ts` e `entrada.ts`.

Cada cadastro é uma tabela (e um CSV em `mockup-data/<cadastro>.csv`). As regras aqui são as de formato que o ERP
confere antes de aceitar a linha; as regras de negócio (referência, duplicidade, RN-CAD) o ERP confere depois e devolve
por linha no resultado do lote.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone

VERSAO_CONTRATO = "v1"
PREFIXO = "/v1/entrada"
LIMITE_REGISTROS_LOTE = 5000

# Ordem de envio: cada cadastro só referencia os anteriores.
ORDEM = [
    "filial", "vendedor", "forma_pagamento", "prazo_pagamento", "catalogo_no", "produto",
    "produto_unidade", "preco", "estoque", "cliente", "cliente_endereco",
]
ROTULOS = {
    "filial": "Filiais", "vendedor": "Vendedores", "forma_pagamento": "Formas de pagamento",
    "prazo_pagamento": "Prazos de pagamento", "catalogo_no": "Catálogo (árvore)", "produto": "Produtos", "produto_unidade": "Unidades",
    "preco": "Preços", "estoque": "Estoque", "cliente": "Clientes", "cliente_endereco": "Endereços de clientes",
}
DEPENDE = {
    "vendedor": ["filial"], "prazo_pagamento": ["forma_pagamento"], "produto_unidade": ["produto"],
    "preco": ["filial", "produto"], "estoque": ["filial", "produto"], "cliente": ["filial", "vendedor"],
    "cliente_endereco": ["cliente"],
}
# Catálogo de produtos: teto de referências cruzadas e de "oferece junto" (o ERP corta acima de 3, com aviso).
MAX_REFERENCIAS = 3
MAX_OFERECE_JUNTO = 3
NIVEL_MAXIMO_CATALOGO = 8
# RN-CAD-09: códigos de forma aceitos (dicionário do tPag do ERP).
FORMAS_ACEITAS = {"DINHEIRO", "PIX", "CARTAO", "CARTAO_CREDITO", "CARTAO_DEBITO", "BOLETO"}


@dataclass(frozen=True)
class Campo:
    nome: str
    tipo: str = "texto"  # texto | inteiro | numero | booleano | data | lista
    obrigatorio: bool = False
    maximo: int | None = None
    padrao: str | None = None  # regex
    minimo_num: float | None = None
    opcoes: tuple[str, ...] | None = None
    maximo_num: float | None = None


def _t(nome, obrig=False, maximo=None, padrao=None, opcoes=None):
    return Campo(nome, "texto", obrig, maximo, padrao, None, opcoes)


UF = r"^[A-Z]{2}$"
CEP = r"^\d{8}$"
SIGLA = r"^[A-Z]{1,4}$"

CAMPOS: dict[str, list[Campo]] = {
    "filial": [_t("codigo", True, 20), _t("nome", True, 60), _t("cnpj", False, 18, r"^\d{14}$"), _t("crt", False, None, None, ("1", "2", "3", "4")),
               _t("logradouro", False, 160), _t("numero", False, 20), _t("complemento", False, 80), _t("bairro", False, 80),
               _t("cep", False, None, CEP), _t("cidade", False, 80), _t("uf", False, None, UF), _t("telefone", False, 30),
               _t("regime_pis_cofins", opcoes=("cumulativo", "nao_cumulativo"))],
    "vendedor": [_t("nome", True, 80), _t("filial_external_id", False, 200)],
    "forma_pagamento": [_t("codigo", True, 30), _t("nome", True, 60)],
    "prazo_pagamento": [_t("forma_external_id", True, 200), _t("codigo", True, 20), _t("parcelas_dias", True, None, r"^\d{1,3}(/\d{1,3})*$"), _t("descricao", False, 60)],
    # Nó do catálogo (CATEGORIA › SISTEMA › FAMILIA › LINHA): o pai vem antes do filho; a raiz tem pai_external_id vazio.
    "catalogo_no": [_t("codigo", True, 60), _t("nome", True, 120), _t("pai_external_id", False, 200),
                    Campo("nivel", "inteiro", True, minimo_num=1, maximo_num=NIVEL_MAXIMO_CATALOGO), Campo("ordem", "inteiro", True, minimo_num=0)],
    "produto": [_t("sku", True, 60), _t("nome", True, 120), _t("unidade", True, None, SIGLA), _t("ean"), _t("marca", False, 60),
                _t("ncm", False, None, r"^\d{8}$"), _t("cest", padrao=r"^[0-9]{7}$"),
                _t("catalogo_no_external_id", False, 200), _t("categoria", False, 80), _t("marca_codigo", False, 30), _t("aplicacao"),
                *[_t(f"referencia_{i}", False, 30) for i in range(1, MAX_REFERENCIAS + 1)],
                *[_t(f"marca_referencia_{i}", False, 60) for i in range(1, MAX_REFERENCIAS + 1)],
                Campo("oferece_junto", "lista")],
    "produto_unidade": [_t("produto_external_id", True, 200), _t("unidade", True, None, SIGLA), Campo("fator", "numero", True, minimo_num=1e-9), _t("ean"), Campo("padrao", "booleano", True)],
    "preco": [_t("tabela_external_id", True, 200), _t("tabela_nome", True, 120), Campo("vigencia_inicio", "data", True), Campo("vigencia_fim", "data"),
              _t("produto_external_id", True, 200), Campo("preco_cents", "inteiro", True, minimo_num=0), _t("filial_external_id", False, 200)],
    "estoque": [_t("deposito_external_id", True, 200), _t("deposito_nome", False, 120), _t("produto_external_id", True, 200), Campo("saldo", "numero", True), _t("filial_external_id", True, 200)],
    "cliente": [_t("razao_social", True, 60), _t("nome_fantasia", False, 60), _t("documento"), _t("inscricao_estadual"), _t("vendedor_external_id", False, 200),
                _t("filial_external_id", True, 200), Campo("limite_credito_cents", "inteiro", True, minimo_num=0), Campo("formas_pagamento", "lista"),
                Campo("prazo_medio_max_dias", "inteiro", minimo_num=0),
                _t("endereco_logradouro"), _t("endereco_numero"), _t("endereco_complemento"), _t("endereco_bairro"), _t("endereco_cidade"), _t("endereco_uf", False, None, UF), _t("endereco_cep")],
    "cliente_endereco": [_t("cliente_external_id", True, 200), _t("logradouro", True, 60), _t("cidade", True, 60), _t("uf", True, None, UF), _t("numero"), _t("complemento"),
                         _t("bairro"), _t("cep"), _t("tipo", True, None, None, ("principal", "entrega", "cobranca")), Campo("principal", "booleano", True)],
}
COMUNS = ["external_id", "ativo", "alterado_em"]


def colunas(cadastro: str) -> list[str]:
    """Colunas do CSV/tabela, na ordem: external_id, ativo, alterado_em e os campos do cadastro."""
    return COMUNS + [c.nome for c in CAMPOS[cadastro]]


# ---------------------------------------------------------------------------------------------------------------- DV
def cnpj_valido(v: str) -> bool:
    d = re.sub(r"\D", "", v or "")
    if len(d) != 14 or len(set(d)) == 1:
        return False
    def dv(base, pesos):
        s = sum(int(a) * b for a, b in zip(base, pesos)) % 11
        return "0" if s < 2 else str(11 - s)
    p1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    return d[12] == dv(d[:12], p1) and d[13] == dv(d[:13], [6] + p1)


def cpf_valido(v: str) -> bool:
    d = re.sub(r"\D", "", v or "")
    if len(d) != 11 or len(set(d)) == 1:
        return False
    for n in (9, 10):
        s = sum(int(d[i]) * (n + 1 - i) for i in range(n)) * 10 % 11
        if str(0 if s == 10 else s) != d[n]:
            return False
    return True


# ------------------------------------------------------------------------------------------------- conversão e conferência
VERDADE = {"1", "true", "sim", "s", "verdadeiro", "t", "yes", "y"}
FALSO = {"0", "false", "nao", "não", "n", "falso", "f", "no", ""}


def agora_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{datetime.now(timezone.utc).microsecond // 1000:03d}Z"


def data_hora_local(carimbo: str) -> str:
    """Carimbo UTC do banco (2026-11-30T13:36:54.123Z) na hora do computador: 30/11/2026 09:36:54. Texto que não é carimbo volta igual."""
    try:
        return datetime.fromisoformat(str(carimbo).replace("Z", "+00:00")).astimezone().strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        return str(carimbo)


def valor_exibido(coluna: str, valor: object) -> str:
    """Valor de uma célula da aba Dados: o carimbo `alterado_em` aparece na hora do computador (30/11/2026 09:54:01); o resto, igual."""
    if valor is None or valor == "":
        return ""
    return data_hora_local(str(valor)) if coluna == "alterado_em" else str(valor)


def _numero(s: str) -> float:
    s = s.strip()
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    return float(s)


def para_registro(cadastro: str, linha: dict[str, str]) -> tuple[dict, list[str]]:
    """Converte uma linha da tabela (textos) no registro da API e devolve (registro, erros). O erro nunca ecoa o valor."""
    erros: list[str] = []
    ext = (linha.get("external_id") or "").strip()
    if not (1 <= len(ext) <= 200):
        erros.append("external_id: obrigatório (1 a 200 caracteres)")
    ativo_txt = (linha.get("ativo") or "1").strip().lower()
    if ativo_txt not in VERDADE | FALSO:
        erros.append("ativo: use 1/0 ou sim/não")
    reg: dict = {"external_id": ext, "ativo": ativo_txt in VERDADE, "alterado_em": (linha.get("alterado_em") or "").strip() or agora_utc()}
    endereco: dict = {}
    for c in CAMPOS[cadastro]:
        bruto = (linha.get(c.nome) or "").strip()
        if not bruto:
            if c.obrigatorio:
                erros.append(f"{c.nome}: obrigatório")
            continue
        try:
            if c.tipo == "inteiro":
                valor = int(round(_numero(bruto)))
            elif c.tipo == "numero":
                valor = _numero(bruto)
            elif c.tipo == "booleano":
                if bruto.lower() not in VERDADE | FALSO:
                    raise ValueError
                valor = bruto.lower() in VERDADE
            elif c.tipo == "data":
                valor = date.fromisoformat(bruto).isoformat()
            elif c.tipo == "lista":
                valor = [p.strip() for p in re.split(r"[|,]", bruto) if p.strip()]
            else:
                valor = bruto
        except ValueError:
            erros.append(f"{c.nome}: formato inválido ({c.tipo})")
            continue
        if c.tipo == "texto":
            if c.maximo and len(valor) > c.maximo:
                erros.append(f"{c.nome}: acima de {c.maximo} caracteres")
            if c.padrao and not re.match(c.padrao, valor):
                erros.append(f"{c.nome}: formato inválido")
            if c.opcoes and valor not in c.opcoes:
                erros.append(f"{c.nome}: use {', '.join(c.opcoes)}")
        if c.minimo_num is not None and isinstance(valor, (int, float)) and valor < c.minimo_num:
            erros.append(f"{c.nome}: abaixo do mínimo")
        if c.maximo_num is not None and isinstance(valor, (int, float)) and valor > c.maximo_num:
            erros.append(f"{c.nome}: acima do máximo")
        if c.nome.startswith("endereco_"):
            endereco[c.nome[9:]] = valor
        elif c.nome.startswith(("referencia_", "marca_referencia_")):
            continue  # viram o array `referencias` logo abaixo
        else:
            reg[c.nome] = valor
    if endereco:
        reg["endereco"] = endereco
    if cadastro == "produto":
        referencias = []
        for i in range(1, MAX_REFERENCIAS + 1):
            codigo = (linha.get(f"referencia_{i}") or "").strip()
            marca = (linha.get(f"marca_referencia_{i}") or "").strip()
            if codigo or marca:
                referencias.append({"marca_nome": marca, "codigo": codigo})
        if referencias:
            reg["referencias"] = referencias
    # regras de dígito e dicionário que o ERP também confere
    if cadastro == "filial" and reg.get("cnpj") and not cnpj_valido(reg["cnpj"]):
        erros.append("cnpj: dígito verificador inválido")
    if cadastro == "cliente" and reg.get("documento"):
        d = re.sub(r"\D", "", reg["documento"])
        if not (cpf_valido(d) if len(d) == 11 else cnpj_valido(d)):
            erros.append("documento: CPF/CNPJ inválido")
        reg["documento"] = d
    if cadastro == "forma_pagamento" and reg.get("codigo") and reg["codigo"] not in FORMAS_ACEITAS:
        erros.append(f"codigo: forma não aceita (use {', '.join(sorted(FORMAS_ACEITAS))})")
    if cadastro == "cliente":
        for f in reg.get("formas_pagamento", []):
            if f not in FORMAS_ACEITAS:
                erros.append("formas_pagamento: forma não aceita")
                break
    return reg, erros


def envelope(cadastro: str, registros: list[dict], cursor: dict | None) -> dict:
    return {
        "versao_contrato": VERSAO_CONTRATO, "entidade": cadastro, "modo": "delta", "enviado_em": agora_utc(),
        "cursor": cursor, "registros": registros, "linhas_invalidas": [], "linhas_invalidas_omitidas": 0,
    }
