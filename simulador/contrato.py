"""Contrato da API REST central (/v1) e do modo legado (/v1/entrada) do Macuxi ERP (ADR 0027).

Cada cadastro local é uma tabela (e um CSV em `mockup-data/<cadastro>.csv`). As regras aqui são apenas as de formato
que o ERP confere antes de aceitar a linha; as regras de negócio (referência, duplicidade, RN-CAD, RN-PED, RN-FAT) o
ERP confere depois e devolve na resposta HTTP ou por linha no resultado do lote.
"""
from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from datetime import date, datetime, timezone

VERSAO_CONTRATO = "v1"
PREFIXO_REST = "/v1"
PREFIXO_LEGADO = "/v1/entrada"
PREFIXO = PREFIXO_REST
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

# Mapeamento 1:1 das 11 tabelas locais para os 10 recursos de cadastros da API REST central (ADR 0027 §3.2).
RECURSO_REST: dict[str, str] = {
    "filial": "filiais",
    "vendedor": "vendedores",
    "catalogo_no": "catalogo",
    "forma_pagamento": "formas-pagamento",
    "prazo_pagamento": "prazos-pagamento",
    "produto": "produtos",
    "produto_unidade": "produtos",
    "preco": "precos",
    "estoque": "estoque",
    "cliente": "clientes",
    "cliente_endereco": "enderecos",
}

# Os 10 recursos REST de cadastros na ordem de dependência.
RECURSOS_CADASTROS_REST: tuple[str, ...] = (
    "filiais", "vendedores", "formas-pagamento", "prazos-pagamento", "catalogo",
    "produtos", "precos", "estoque", "clientes", "enderecos",
)

# Os 4 recursos operacionais / de retorno do ERP (mão dupla, ADR 0027 §3.2 e §3.3.1).
RECURSOS_RETORNO_ERP: dict[str, dict[str, object]] = {
    "pedidos": {
        "tabela": "pedidos_erp",
        "rotulo": "Pedidos (ERP)",
        "rotulo_curto": "Pedidos",
        "somente_leitura": False,
        "escopos": ("pedidos:ler", "pedidos:escrever"),
    },
    "pre-cadastros": {
        "tabela": "pre_cadastros_erp",
        "rotulo": "Pré-cadastros (ERP)",
        "rotulo_curto": "Pré-cadastros",
        "somente_leitura": False,
        "escopos": ("pre-cadastros:ler", "pre-cadastros:escrever"),
    },
    "notas-fiscais": {
        "tabela": "notas_fiscais_erp",
        "rotulo": "Notas fiscais (ERP)",
        "rotulo_curto": "Notas fiscais",
        "somente_leitura": True,  # RN-INF-19: imutabilidade fiscal absoluta
        "escopos": ("notas-fiscais:ler",),
    },
    "titulos": {
        "tabela": "titulos_erp",
        "rotulo": "Títulos (ERP)",
        "rotulo_curto": "Títulos",
        "somente_leitura": False,
        "escopos": ("titulos:ler", "titulos:escrever"),
    },
}

TABELA_PARA_RECURSO_RETORNO: dict[str, str] = {
    str(info["tabela"]): recurso for recurso, info in RECURSOS_RETORNO_ERP.items()
}

ROTULOS_RECURSOS_REST: dict[str, str] = {
    "filiais": "Filiais",
    "vendedores": "Vendedores",
    "catalogo": "Catálogo (árvore)",
    "formas-pagamento": "Formas de pagamento",
    "prazos-pagamento": "Prazos de pagamento",
    "produtos": "Produtos",
    "precos": "Preços",
    "estoque": "Estoque",
    "clientes": "Clientes",
    "enderecos": "Endereços de clientes",
    "pedidos": "Pedidos (ERP)",
    "pre-cadastros": "Pré-cadastros (ERP)",
    "notas-fiscais": "Notas fiscais (ERP)",
    "titulos": "Títulos (ERP)",
}

COLUNAS_RETORNO: dict[str, list[str]] = {
    "pedidos_erp": [
        "id", "external_id", "numero_erp", "cliente_external_id", "filial_external_id",
        "status", "total_cents", "ambiente", "atualizado_em", "deletado_em",
    ],
    "pre_cadastros_erp": [
        "id", "external_id", "razao_social", "documento_mascarado", "vendedor_external_id",
        "status", "motivo_codigo", "atualizado_em", "deletado_em",
    ],
    "notas_fiscais_erp": [
        "id", "pedido_id", "numero", "serie", "chave", "status", "ambiente",
        "conta_como_real", "valor_total_cents", "emitida_em", "atualizado_em",
    ],
    "titulos_erp": [
        "id", "external_id", "nota_id", "parcela", "total_parcelas", "vencimento",
        "valor_cents", "saldo_cents", "status", "ambiente", "conta_como_real",
        "atualizado_em", "deletado_em",
    ],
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
COLUNAS_DATA_HORA = {"alterado_em", "atualizado_em", "emitida_em", "deletado_em"}


def colunas(cadastro: str) -> list[str]:
    """Colunas do CSV/tabela, na ordem: external_id, ativo, alterado_em e os campos do cadastro."""
    return COMUNS + [c.nome for c in CAMPOS[cadastro]]


def recurso_rest(cadastro: str) -> str:
    """Devolve o recurso REST oficial da ADR 0027 para uma tabela local ou recurso já normalizado."""
    if cadastro in RECURSO_REST:
        return RECURSO_REST[cadastro]
    if cadastro in ROTULOS_RECURSOS_REST:
        return cadastro
    raise KeyError(f"Cadastro/recurso desconhecido: {cadastro}")


def recurso_cursor(cadastro: str) -> str:
    """Nome da entidade/recurso usado em GET /v1/cursores/:entidade sem colisão entre produto e produto_unidade."""
    if cadastro == "produto_unidade":
        return "produto_unidade"
    return recurso_rest(cadastro)


def url_external_id(external_id: str) -> str:
    """Formata external_id com prefixo explícito `ext:` e URL-encoding seguro (RN-INF-24)."""
    ext = (external_id or "").strip()
    if not (1 <= len(ext) <= 200):
        raise ValueError("external_id deve ter entre 1 e 200 caracteres")
    return "ext:" + urllib.parse.quote(ext, safe="")


def caminho_unitario(cadastro: str, external_id: str | None = None, produto_external_id: str | None = None) -> str:
    """Monta o caminho relativo sob `/v1` para operação unitária REST."""
    if cadastro == "produto_unidade":
        if not produto_external_id:
            raise ValueError("produto_external_id é obrigatório para unidade de produto")
        base = f"/produtos/{url_external_id(produto_external_id)}/unidades"
        return f"{base}/{url_external_id(external_id)}" if external_id else base
    rec = recurso_rest(cadastro)
    return f"/{rec}/{url_external_id(external_id)}" if external_id else f"/{rec}"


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
    agora = datetime.now(timezone.utc)
    return agora.strftime("%Y-%m-%dT%H:%M:%S.") + f"{agora.microsecond // 1000:03d}Z"


def data_hora_local(carimbo: str) -> str:
    """Carimbo UTC do banco (2026-11-30T13:36:54.123Z) na hora do computador: 30/11/2026 09:36:54. Texto que não é carimbo volta igual."""
    try:
        return datetime.fromisoformat(str(carimbo).replace("Z", "+00:00")).astimezone().strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        return str(carimbo)


def valor_exibido(coluna: str, valor: object) -> str:
    """Valor de uma célula da aba Dados: carimbos UTC aparecem na hora do computador; o resto, igual."""
    if valor is None or valor == "":
        return ""
    return data_hora_local(str(valor)) if coluna in COLUNAS_DATA_HORA else str(valor)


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


def para_payload_unitario(
    cadastro: str,
    linha: dict[str, str],
    campos_alterados: set[str] | list[str] | tuple[str, ...] | None = None,
    unidades: list[dict[str, str]] | None = None,
) -> tuple[dict, list[str]]:
    """Monta o payload JSON limpo para POST/PUT (completo) ou PATCH (somente `campos_alterados`).

    Reaproveita `para_registro()` sem inventar campos nem regras de negócio, remove `alterado_em` e
    anexa `unidades[]` em `produto` quando fornecidas.
    """
    reg, erros = para_registro(cadastro, linha)
    reg.pop("alterado_em", None)

    if cadastro == "produto" and unidades:
        lista_unidades = []
        for idx, u in enumerate(unidades):
            u_linha = dict(u)
            if not u_linha.get("produto_external_id") and linha.get("external_id"):
                u_linha["produto_external_id"] = linha["external_id"]
            u_reg, u_erros = para_registro("produto_unidade", u_linha)
            u_reg.pop("alterado_em", None)
            u_reg.pop("produto_external_id", None)
            if u_erros:
                erros.extend(f"unidades[{idx}].{e}" for e in u_erros)
            else:
                lista_unidades.append(u_reg)
        if lista_unidades:
            reg["unidades"] = lista_unidades

    if campos_alterados is not None:
        alterados = {c for c in campos_alterados if c != "alterado_em"}
        # Em PATCH, campos obrigatórios não incluídos em campos_alterados podem não ter sido informados na linha parcial.
        erros = [
            e for e in erros
            if not (e.endswith(": obrigatório") or e.startswith("external_id: obrigatório"))
            or e.split(":", 1)[0] in alterados
        ]
        parcial: dict = {}
        endereco_alterado = {c[9:] for c in alterados if c.startswith("endereco_")}
        ref_alterada = any(c.startswith(("referencia_", "marca_referencia_")) for c in alterados)
        for chave, valor in reg.items():
            if chave == "endereco" and endereco_alterado:
                parcial["endereco"] = {k_e: v_e for k_e, v_e in valor.items() if k_e in endereco_alterado}
            elif chave == "referencias" and ref_alterada:
                parcial["referencias"] = valor
            elif chave == "unidades" and ("unidades" in alterados or unidades):
                parcial["unidades"] = valor
            elif chave in alterados:
                parcial[chave] = valor
        return parcial, erros

    return reg, erros


def envelope(
    cadastro: str,
    registros: list[dict],
    cursor: dict | None,
    modo: str = "delta",
    sessao: dict | None = None,
) -> dict:
    """Monta o envelope oficial de lote REST/legado, com suporte a carga completa (`sessao`, RN-INF-22)."""
    if modo not in ("delta", "completo"):
        raise ValueError("modo deve ser 'delta' ou 'completo'")
    corpo: dict = {
        "versao_contrato": VERSAO_CONTRATO,
        "entidade": cadastro,
        "modo": modo,
        "enviado_em": agora_utc(),
        "cursor": cursor,
        "registros": registros,
        "linhas_invalidas": [],
        "linhas_invalidas_omitidas": 0,
    }
    if modo == "delta" and sessao is not None:
        raise ValueError("sessao não é permitida no modo delta")
    if modo == "completo":
        if not isinstance(sessao, dict) or not {"id", "parte", "ultimo"} <= set(sessao):
            raise ValueError("sessao deve conter id, parte e ultimo no modo completo")
        corpo["sessao"] = {
            "id": str(sessao["id"]),
            "parte": int(sessao["parte"]),
            "ultimo": bool(sessao["ultimo"]),
        }
    return corpo
