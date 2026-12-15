"""Contrato da API REST central (/v1) e do modo legado (/v1/entrada) do Macuxi ERP (ADR 0027).

Cada cadastro local é uma tabela (e um CSV em `mockup-data/<cadastro>.csv`). As regras aqui são apenas as de formato
que o ERP confere antes de aceitar a linha; as regras de negócio (referência, duplicidade, RN-CAD, RN-PED, RN-FAT) o
ERP confere depois e devolve na resposta HTTP ou por linha no resultado do lote.
"""
from __future__ import annotations

import json
import re
import unicodedata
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
    "filial", "vendedor", "forma_pagamento", "prazo_pagamento", "produto",
    "preco", "estoque", "cliente",
]
ROTULOS = {
    "filial": "Filiais", "vendedor": "Vendedores", "forma_pagamento": "Formas de pagamento",
    "prazo_pagamento": "Prazos de pagamento", "produto": "Produtos",
    "preco": "Preços", "estoque": "Estoque", "cliente": "Clientes",
}
DEPENDE = {
    "vendedor": ["filial"], "prazo_pagamento": ["forma_pagamento"],
    "preco": ["filial", "produto"], "estoque": ["filial", "produto"], "cliente": ["filial", "vendedor"],
}

# Mapeamento 1:1 das 8 tabelas locais para os 8 recursos de cadastros da API REST central (ADR 0027 §3.2 + ADR 0035).
RECURSO_REST: dict[str, str] = {
    "filial": "filiais",
    "vendedor": "vendedores",
    "forma_pagamento": "formas-pagamento",
    "prazo_pagamento": "prazos-pagamento",
    "produto": "produtos",
    "preco": "precos",
    "estoque": "estoque",
    "cliente": "clientes",
}

# Os 8 recursos REST de cadastros na ordem de dependência (sem /v1/enderecos, sem /v1/produtos/:id/unidades e sem /v1/catalogo — ADR 0035).
RECURSOS_CADASTROS_REST: tuple[str, ...] = (
    "filiais", "vendedores", "formas-pagamento", "prazos-pagamento",
    "produtos", "precos", "estoque", "clientes",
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

ROTULOS_TABELAS_RETORNO: dict[str, str] = {
    str(info["tabela"]): str(info["rotulo"]) for info in RECURSOS_RETORNO_ERP.values()
}

ROTULOS_RECURSOS_REST: dict[str, str] = {
    "filiais": "Filiais",
    "vendedores": "Vendedores",
    "formas-pagamento": "Formas de pagamento",
    "prazos-pagamento": "Prazos de pagamento",
    "produtos": "Produtos",
    "precos": "Preços",
    "estoque": "Estoque",
    "clientes": "Clientes",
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

# Catálogo de produtos: teto de referências cruzadas, "oferece junto", etiquetas, similares e categorias liberadas.
NUM_REFERENCIAS_FIXAS = 3
MAX_REFERENCIAS = 32
MAX_APLICACAO = 20_000
MAX_OFERECE_JUNTO = 3
MAX_ETIQUETAS = 10
MAX_ETIQUETA_CHARS = 40
MAX_SIMILARES = 50
MAX_CATEGORIAS_LIBERADAS = 200
NIVEL_MAXIMO_CATALOGO = 8
MAX_ARVORE_CATALOGO_CHARS = 120
# RN-CAD-09: códigos de forma aceitos (dicionário do tPag do ERP).
FORMAS_ACEITAS = {"DINHEIRO", "PIX", "CARTAO", "CARTAO_CREDITO", "CARTAO_DEBITO", "BOLETO"}
MODALIDADES_FRETE_FILIAL: tuple[str, ...] = ("cif", "fob", "retira", "terceiros")

# Códigos IBGE das UFs (2 primeiros dígitos do código de município, espelho de modules/cadastros/domain/municipio.ts).
CODIGO_UF: dict[str, str] = {
    "RO": "11", "AC": "12", "AM": "13", "RR": "14", "PA": "15", "AP": "16", "TO": "17",
    "MA": "21", "PI": "22", "CE": "23", "RN": "24", "PB": "25", "PE": "26", "AL": "27",
    "SE": "28", "BA": "29", "MG": "31", "ES": "32", "RJ": "33", "SP": "35", "PR": "41",
    "SC": "42", "RS": "43", "MS": "50", "MT": "51", "GO": "52", "DF": "53",
}
TIPOS_ENDERECO_CLIENTE: tuple[str, ...] = ("principal", "cobranca", "entrega")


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
CODIGO_UF_PADRAO = r"^\d{2}$"
CODIGO_MUNICIPIO_PADRAO = r"^\d{7}$"
CEP = r"^\d{8}$"
UNIDADE_VENDA = r"^[A-Z]{1,10}$"
SIGLA = UNIDADE_VENDA
EAN_PADRAO = r"^(\d{8}|\d{12,14}|SEM GTIN)$"
INSCRICAO_SUFRAMA_PADRAO = r"^\d{8,9}$"


def _campos_endereco_cliente(tipo: str) -> list[Campo]:
    p = f"endereco_{tipo}_"
    return [
        _t(f"{p}codigo_uf", False, 2, CODIGO_UF_PADRAO),
        _t(f"{p}uf", False, 2, UF),
        _t(f"{p}codigo_municipio", False, 7, CODIGO_MUNICIPIO_PADRAO),
        _t(f"{p}municipio", False, 120),
        _t(f"{p}bairro", False, 60),
        _t(f"{p}cep", False, 8, CEP),
        _t(f"{p}logradouro", False, 160),
        _t(f"{p}numero", False, 20),
        _t(f"{p}complemento", False, 60),
    ]


CAMPOS: dict[str, list[Campo]] = {
    "filial": [_t("codigo", True, 20), _t("nome", True, 60), _t("cnpj", False, 18, r"^\d{14}$"), _t("crt", False, None, None, ("1", "2", "3", "4")),
               _t("logradouro", False, 160), _t("numero", False, 20), _t("complemento", False, 80), _t("bairro", False, 80),
               _t("cep", False, None, CEP), _t("cidade", False, 80), _t("uf", False, None, UF), _t("telefone", False, 30),
               _t("regime_pis_cofins", opcoes=("cumulativo", "nao_cumulativo")),
               Campo("minimo_cif_cents", "inteiro", False, minimo_num=0),
               Campo("minimo_faturamento_cents", "inteiro", False, minimo_num=0),
               _t("modalidade_frete_padrao", opcoes=MODALIDADES_FRETE_FILIAL)],
    "vendedor": [_t("nome", True, 80), _t("filial_external_id", False, 200)],
    "forma_pagamento": [_t("codigo", True, 30), _t("nome", True, 60)],
    "prazo_pagamento": [_t("forma_external_id", True, 200), _t("codigo", True, 20), _t("parcelas_dias", True, None, r"^\d{1,3}(/\d{1,3})*$"),
                        _t("descricao", False, 60), Campo("valor_minimo_cents", "inteiro", False, minimo_num=0)],
    "produto": [_t("sku", True, 60), _t("nome", True, 200), _t("unidade", True, 10, UNIDADE_VENDA), _t("ean"),
                _t("caixa_master_unidade", False, 10, UNIDADE_VENDA),
                Campo("caixa_master_quantidade", "numero", False, minimo_num=1e-9),
                _t("caixa_master_ean", False, 14, EAN_PADRAO),
                _t("marca", False, 80), _t("ncm", False, None, r"^\d{8}$"), _t("cest", padrao=r"^[0-9]{7}$"),
                Campo("arvore_catalogo", "lista"), _t("categoria", False, 80), _t("marca_codigo", False, 30), _t("aplicacao", False, MAX_APLICACAO),
                *[_t(f"referencia_{i}", False, 30) for i in range(1, NUM_REFERENCIAS_FIXAS + 1)],
                *[_t(f"marca_referencia_{i}", False, 120) for i in range(1, NUM_REFERENCIAS_FIXAS + 1)],
                _t("referencias_adicionais"),
                Campo("oferece_junto", "lista"),
                Campo("desconto_maximo_pct", "numero", False, minimo_num=0, maximo_num=100),
                Campo("etiquetas", "lista"),
                Campo("similares", "lista")],
    "preco": [_t("tabela_external_id", True, 200), _t("tabela_nome", True, 120), Campo("vigencia_inicio", "data", True), Campo("vigencia_fim", "data"),
              _t("produto_external_id", True, 200), _t("unidade", True, 10, UNIDADE_VENDA),
              Campo("preco_cents", "inteiro", True, minimo_num=0), _t("filial_external_id", False, 200)],
    "estoque": [_t("deposito_external_id", True, 200), _t("deposito_nome", False, 120), _t("produto_external_id", True, 200),
                Campo("saldo", "numero", True), _t("filial_external_id", True, 200),
                Campo("previsao_chegada_em", "data"), _t("oc_numero", False, 60),
                Campo("oc_quantidade_escala4", "inteiro", False, minimo_num=0)],
    "cliente": [_t("razao_social", True, 160), _t("nome_fantasia", False, 160), _t("documento"), _t("inscricao_estadual"), _t("vendedor_external_id", False, 200),
                _t("filial_external_id", True, 200), _t("tabela_preco_external_id", False, 200),
                Campo("limite_credito_cents", "inteiro", True, minimo_num=0),
                Campo("credito_disponivel_cents", "inteiro", False, minimo_num=0),
                Campo("credito_devolucao_cents", "inteiro", False, minimo_num=0),
                _t("inscricao_suframa", False, 9, INSCRICAO_SUFRAMA_PADRAO),
                _t("telefone", False, 30), _t("email", False, 160),
                Campo("latitude", "numero", False, minimo_num=-90, maximo_num=90),
                Campo("longitude", "numero", False, minimo_num=-180, maximo_num=180),
                _t("observacao", False, 1000),
                Campo("formas_pagamento", "lista"),
                Campo("prazo_medio_max_dias", "inteiro", minimo_num=0),
                Campo("restringir_categorias", "booleano"),
                Campo("categorias_liberadas", "lista"),
                *_campos_endereco_cliente("principal"),
                *_campos_endereco_cliente("cobranca"),
                *_campos_endereco_cliente("entrega")],
}
COMUNS = ["external_id", "ativo", "alterado_em"]
COLUNAS_DATA_HORA = {"alterado_em", "atualizado_em", "emitida_em", "deletado_em"}
COLUNAS_MOEDA = {
    "total_cents",
    "valor_total_cents",
    "valor_cents",
    "saldo_cents",
    "preco_cents",
    "limite_credito_cents",
    "credito_disponivel_cents",
    "credito_devolucao_cents",
    "minimo_cif_cents",
    "minimo_faturamento_cents",
    "valor_minimo_cents",
}

_ROTULOS_TIPO_ENDERECO = {
    "principal": "End. principal",
    "cobranca": "End. cobrança",
    "entrega": "End. entrega",
}
_ROTULOS_SUBCAMPO_ENDERECO = {
    "codigo_uf": "Cód. UF",
    "uf": "UF",
    "codigo_municipio": "Cód. município",
    "municipio": "Município",
    "bairro": "Bairro",
    "cep": "CEP",
    "logradouro": "Logradouro",
    "numero": "Número",
    "complemento": "Complemento",
}

ROTULOS_COLUNAS: dict[str, str] = {
    "id": "ID",
    "external_id": "Código externo",
    "ativo": "Ativo",
    "alterado_em": "Alterado em",
    "atualizado_em": "Atualizado em",
    "deletado_em": "Excluído em",
    "emitida_em": "Emitida em",
    "codigo": "Código",
    "nome": "Nome",
    "razao_social": "Razão social",
    "nome_fantasia": "Nome fantasia",
    "cnpj": "CNPJ",
    "documento": "CPF/CNPJ",
    "documento_mascarado": "CPF/CNPJ",
    "inscricao_estadual": "Inscrição estadual",
    "inscricao_suframa": "Inscrição SUFRAMA",
    "crt": "CRT",
    "logradouro": "Logradouro",
    "numero": "Número",
    "complemento": "Complemento",
    "bairro": "Bairro",
    "cep": "CEP",
    "cidade": "Cidade",
    "uf": "UF",
    "telefone": "Telefone",
    "email": "E-mail",
    "regime_pis_cofins": "Regime PIS/COFINS",
    "minimo_cif_cents": "Mínimo CIF",
    "minimo_faturamento_cents": "Mínimo faturamento",
    "modalidade_frete_padrao": "Frete padrão",
    "filial_external_id": "Cód. filial",
    "vendedor_external_id": "Cód. vendedor",
    "cliente_external_id": "Cód. cliente",
    "forma_external_id": "Cód. forma",
    "parcelas_dias": "Parcelas (dias)",
    "descricao": "Descrição",
    "valor_minimo_cents": "Valor mínimo",
    "sku": "SKU",
    "unidade": "Unidade",
    "ean": "EAN",
    "caixa_master_unidade": "Unid. caixa master",
    "caixa_master_quantidade": "Qtd. caixa master",
    "caixa_master_ean": "EAN caixa master",
    "marca": "Marca",
    "ncm": "NCM",
    "cest": "CEST",
    "arvore_catalogo": "Árvore do catálogo",
    "categoria": "Categoria",
    "marca_codigo": "Cód. marca",
    "aplicacao": "Aplicação",
    "referencias_adicionais": "Referências adicionais",
    "referencia_1": "Referência 1",
    "referencia_2": "Referência 2",
    "referencia_3": "Referência 3",
    "marca_referencia_1": "Marca ref. 1",
    "marca_referencia_2": "Marca ref. 2",
    "marca_referencia_3": "Marca ref. 3",
    "oferece_junto": "Oferece junto",
    "desconto_maximo_pct": "Desconto máx. (%)",
    "etiquetas": "Etiquetas",
    "similares": "Similares",
    "tabela_external_id": "Cód. tabela",
    "tabela_nome": "Tabela de preço",
    "vigencia_inicio": "Início vigência",
    "vigencia_fim": "Fim vigência",
    "produto_external_id": "Cód. produto",
    "preco_cents": "Preço",
    "deposito_external_id": "Cód. depósito",
    "deposito_nome": "Depósito",
    "saldo": "Saldo",
    "previsao_chegada_em": "Previsão chegada",
    "oc_numero": "Nº OC",
    "oc_quantidade_escala4": "Qtd. OC",
    "tabela_preco_external_id": "Cód. tabela preço",
    "limite_credito_cents": "Limite de crédito",
    "credito_disponivel_cents": "Crédito disponível",
    "credito_devolucao_cents": "Crédito devolução",
    "latitude": "Latitude",
    "longitude": "Longitude",
    "observacao": "Observação",
    "formas_pagamento": "Formas de pagamento",
    "prazo_medio_max_dias": "Prazo médio máx. (dias)",
    "restringir_categorias": "Restringir categorias",
    "categorias_liberadas": "Categorias liberadas",
    "numero_erp": "Nº pedido ERP",
    "status": "Situação",
    "total_cents": "Total",
    "ambiente": "Ambiente",
    "motivo_codigo": "Motivo",
    "pedido_id": "ID pedido",
    "serie": "Série",
    "chave": "Chave NF-e",
    "conta_como_real": "Conta real",
    "valor_total_cents": "Valor total",
    "nota_id": "ID nota",
    "parcela": "Parcela",
    "total_parcelas": "Total parcelas",
    "vencimento": "Vencimento",
    "valor_cents": "Valor",
    "saldo_cents": "Saldo",
}
for _tipo_e, _rot_e in _ROTULOS_TIPO_ENDERECO.items():
    for _sub_e, _rot_sub in _ROTULOS_SUBCAMPO_ENDERECO.items():
        ROTULOS_COLUNAS[f"endereco_{_tipo_e}_{_sub_e}"] = f"{_rot_e} · {_rot_sub}"


def rotulo_coluna(coluna: str) -> str:
    """Devolve o rótulo amigável em pt-BR para exibição na interface (zero nome SQL cru)."""
    if coluna in ROTULOS_COLUNAS:
        return ROTULOS_COLUNAS[coluna]
    return coluna.replace("_", " ").strip().capitalize()


def formatar_centavos(valor: object) -> str:
    """Formata um inteiro em centavos no padrão monetário brasileiro (ex.: 248000 -> R$ 2.480,00)."""
    try:
        centavos = int(round(float(str(valor).strip().replace(",", "."))))
    except ValueError:
        return str(valor)
    sinal = "-" if centavos < 0 else ""
    reais, resto = divmod(abs(centavos), 100)
    reais_fmt = f"{reais:,}".replace(",", ".")
    return f"{sinal}R$ {reais_fmt},{resto:02d}"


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
    """Nome da entidade/recurso usado em GET /v1/cursores/:entidade."""
    return recurso_rest(cadastro)


def url_external_id(external_id: str) -> str:
    """Formata external_id com prefixo explícito `ext:` e URL-encoding seguro (RN-INF-24)."""
    ext = (external_id or "").strip()
    if not (1 <= len(ext) <= 200):
        raise ValueError("external_id deve ter entre 1 e 200 caracteres")
    return "ext:" + urllib.parse.quote(ext, safe="")


def caminho_unitario(cadastro: str, external_id: str | None = None) -> str:
    """Monta o caminho relativo sob `/v1` para operação unitária REST."""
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
    """Valor de uma célula da aba Endpoints: carimbos UTC na hora local, centavos em R$ e o resto igual."""
    if valor is None or valor == "":
        return ""
    if coluna == "referencias_adicionais":
        try:
            refs = ler_referencias_adicionais(str(valor))
        except ValueError:
            return "Revise as referências adicionais"
        return " · ".join(f"{r['marca_nome']} {r['codigo']}".strip() for r in refs)
    if coluna in COLUNAS_DATA_HORA:
        return data_hora_local(str(valor))
    if coluna in COLUNAS_MOEDA:
        return formatar_centavos(valor)
    return str(valor)


def _numero(s: str) -> float:
    s = s.strip()
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    return float(s)


def _extrair_campo_endereco(nome_campo: str) -> tuple[str, str] | None:
    for tipo in TIPOS_ENDERECO_CLIENTE:
        pref = f"endereco_{tipo}_"
        if nome_campo.startswith(pref):
            return tipo, nome_campo[len(pref):]
    return None


def codigo_referencia_valido(codigo: str) -> bool:
    texto = unicodedata.normalize("NFKD", codigo).encode("ascii", "ignore").decode()
    return bool(re.search("[a-zA-Z0-9]", texto))


def erro_referencia(codigo: str, marca: str, *, para_edicao: bool = False) -> tuple[str, str] | None:
    """Campo e orientação para corrigir um par, sem repetir o dado do usuário."""
    for campo, valor in (("codigo", codigo), ("marca_nome", marca)):
        if not isinstance(valor, str) or re.search(r"[\x00\ud800-\udfff]", valor):
            return campo, "corrija os caracteres inválidos no código ou na marca"
    if para_edicao:
        return None
    if not codigo_referencia_valido(codigo) or len(codigo.strip()) > 30:
        return "codigo", "informe um código com letras ou números e até 30 caracteres"
    if len(marca.strip()) > 120:
        return "marca_nome", "informe uma marca com até 120 caracteres"
    return None


def ler_referencias_adicionais(texto: str, *, para_edicao: bool = False) -> list[dict[str, str]]:
    """Somente a ficha pode ler pares fora dos limites para correção individual."""
    if not texto.strip():
        return []
    try:
        dados = json.loads(texto)
    except (ValueError, RecursionError) as exc:
        raise ValueError("lista de referências inválida") from exc
    maximo = MAX_REFERENCIAS - NUM_REFERENCIAS_FIXAS
    if not isinstance(dados, list) or len(dados) > maximo:
        raise ValueError(f"informe uma lista de até {maximo} referências adicionais")
    resultado = []
    for i, par in enumerate(dados, start=NUM_REFERENCIAS_FIXAS + 1):
        if not isinstance(par, dict) or set(par) - {"marca_nome", "codigo"}:
            raise ValueError(f"referência {i} inválida")
        codigo, marca = par.get("codigo", ""), par.get("marca_nome", "")
        if erro := erro_referencia(codigo, marca, para_edicao=para_edicao):
            raise ValueError(f"referência {i}, {erro[1]}")
        resultado.append({"marca_nome": marca.strip(), "codigo": codigo.strip()})
    return resultado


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
    enderecos_cli: dict[str, dict] = {tipo: {} for tipo in TIPOS_ENDERECO_CLIENTE}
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
                num = _numero(bruto)
                valor = int(num) if c.nome == "caixa_master_quantidade" and num.is_integer() else num
            elif c.tipo == "booleano":
                if bruto.lower() not in VERDADE | FALSO:
                    raise ValueError
                valor = bruto.lower() in VERDADE
            elif c.tipo == "data":
                valor = date.fromisoformat(bruto).isoformat()
            elif c.tipo == "lista":
                if c.nome == "arvore_catalogo":
                    valor = [] if bruto == "[]" else [p.strip() for p in re.split(r"[|>]", bruto)]
                else:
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
        end_info = _extrair_campo_endereco(c.nome) if cadastro == "cliente" else None
        if end_info is not None:
            tipo_end, subcampo = end_info
            enderecos_cli[tipo_end][subcampo] = valor
        elif c.nome == "referencias_adicionais" or c.nome.startswith(("referencia_", "marca_referencia_")):
            continue  # viram o array `referencias` logo abaixo
        else:
            reg[c.nome] = valor
    if cadastro == "cliente":
        for tipo_end in TIPOS_ENDERECO_CLIENTE:
            end = enderecos_cli[tipo_end]
            if not end:
                continue
            cod_uf = end.get("codigo_uf")
            uf = end.get("uf")
            cod_mun = end.get("codigo_municipio")
            if uf and uf not in CODIGO_UF:
                erros.append(f"endereco_{tipo_end}_uf: UF desconhecida")
            elif cod_uf and uf and CODIGO_UF.get(uf) != cod_uf:
                erros.append(f"endereco_{tipo_end}_codigo_uf: não corresponde à UF informada")
            if cod_mun and cod_uf and cod_mun[:2] != cod_uf:
                erros.append(f"endereco_{tipo_end}_codigo_municipio: não pertence ao codigo_uf informado")
            elif cod_mun and uf and uf in CODIGO_UF and cod_mun[:2] != CODIGO_UF[uf]:
                erros.append(f"endereco_{tipo_end}_codigo_municipio: não pertence à UF informada")
            reg[f"endereco_{tipo_end}"] = end
        # Espelho `endereco` (com `cidade`) para compatibilidade do worker de lotes (/v1/clientes/lotes).
        if "endereco_principal" in reg:
            ep = dict(reg["endereco_principal"])
            if "municipio" in ep and "cidade" not in ep:
                ep["cidade"] = ep["municipio"]
            reg["endereco"] = ep
    if cadastro == "produto":
        referencias = []
        for i in range(1, NUM_REFERENCIAS_FIXAS + 1):
            codigo = (linha.get(f"referencia_{i}") or "").strip()
            marca = (linha.get(f"marca_referencia_{i}") or "").strip()
            if codigo or marca:
                if not codigo_referencia_valido(codigo):
                    erros.append(f"referencia_{i}: informe um código com letras ou números")
                referencias.append({"marca_nome": marca, "codigo": codigo})
        try:
            referencias.extend(ler_referencias_adicionais(linha.get("referencias_adicionais") or ""))
        except ValueError as exc:
            erros.append(f"referencias_adicionais: {exc}")
        if referencias or (linha.get("referencias_adicionais") or "").strip() == "[]":
            reg["referencias"] = referencias
        # RN-CAD-24: coerência da Caixa Master embutida no produto.
        cm_un_bruto = (linha.get("caixa_master_unidade") or "").strip()
        cm_qtd_bruto = (linha.get("caixa_master_quantidade") or "").strip()
        cm_ean_bruto = (linha.get("caixa_master_ean") or "").strip()
        if cm_un_bruto or cm_qtd_bruto or cm_ean_bruto:
            if not cm_un_bruto:
                erros.append("caixa_master_unidade: obrigatório ao informar Caixa Master")
            elif reg.get("caixa_master_unidade") and reg.get("unidade") and reg["caixa_master_unidade"] == reg["unidade"]:
                erros.append("caixa_master_unidade: deve ser diferente da unidade base")
            if not cm_qtd_bruto:
                erros.append("caixa_master_quantidade: obrigatório ao informar Caixa Master")
        # ADR 0035: árvore do catálogo embutida no produto (até 8 níveis, cada segmento 1..120 chars; [] limpa)
        arvore = reg.get("arvore_catalogo")
        if arvore is not None:
            if len(arvore) > NIVEL_MAXIMO_CATALOGO:
                erros.append(f"arvore_catalogo: máximo de {NIVEL_MAXIMO_CATALOGO} níveis")
            elif any(not (1 <= len(seg) <= MAX_ARVORE_CATALOGO_CHARS) for seg in arvore):
                erros.append(f"arvore_catalogo: cada nível deve ter entre 1 e {MAX_ARVORE_CATALOGO_CHARS} caracteres")
        # T-0218 / T-0223: limites de formato de etiquetas e similares no OpenAPI v1
        etiquetas = reg.get("etiquetas")
        if etiquetas is not None:
            if len(etiquetas) > MAX_ETIQUETAS:
                erros.append(f"etiquetas: máximo de {MAX_ETIQUETAS} itens")
            elif any(len(item) > MAX_ETIQUETA_CHARS for item in etiquetas):
                erros.append(f"etiquetas: cada item deve ter até {MAX_ETIQUETA_CHARS} caracteres")
        similares = reg.get("similares")
        if similares is not None:
            if len(similares) > MAX_SIMILARES:
                erros.append(f"similares: máximo de {MAX_SIMILARES} itens")
            elif any(len(item) > 200 for item in similares):
                erros.append("similares: cada item deve ter até 200 caracteres")
    if cadastro == "estoque" and "oc_quantidade_escala4" in reg:
        # Espelho `oc_quantidade` (unidades) para compatibilidade com EstoqueHub no envio de lotes (/v1/estoque/lotes).
        qtd_escala4 = int(reg["oc_quantidade_escala4"])
        reg["oc_quantidade"] = qtd_escala4 // 10_000 if qtd_escala4 % 10_000 == 0 else round(qtd_escala4 / 10_000, 4)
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
        cats = reg.get("categorias_liberadas")
        if cats is not None:
            if len(cats) > MAX_CATEGORIAS_LIBERADAS:
                erros.append(f"categorias_liberadas: máximo de {MAX_CATEGORIAS_LIBERADAS} itens")
            elif any(len(item) > 200 for item in cats):
                erros.append("categorias_liberadas: cada item deve ter até 200 caracteres")
    return reg, erros


def para_payload_unitario(
    cadastro: str,
    linha: dict[str, str],
    campos_alterados: set[str] | list[str] | tuple[str, ...] | None = None,
) -> tuple[dict, list[str]]:
    """Monta o payload JSON limpo para POST/PUT (completo) ou PATCH (somente `campos_alterados`).

    Reaproveita `para_registro()` sem inventar campos nem regras de negócio e remove `alterado_em`.
    Em `cliente`, envia os 3 endereços IBGE canônicos (`endereco_principal`, `endereco_cobranca`, `endereco_entrega`).
    """
    reg, erros = para_registro(cadastro, linha)
    reg.pop("alterado_em", None)
    if cadastro == "cliente":
        reg.pop("endereco", None)
    if cadastro == "estoque":
        reg.pop("oc_quantidade", None)

    if campos_alterados is not None:
        alterados = {c for c in campos_alterados if c != "alterado_em"}
        # Em PATCH, campos obrigatórios não incluídos em campos_alterados podem não ter sido informados na linha parcial.
        erros = [
            e for e in erros
            if not (e.endswith(": obrigatório") or e.startswith("external_id: obrigatório"))
            or e.split(":", 1)[0] in alterados
        ]
        parcial: dict = {}
        ref_alterada = "referencias_adicionais" in alterados or any(c.startswith(("referencia_", "marca_referencia_")) for c in alterados)
        ends_alterados: dict[str, set[str]] = {}
        if cadastro == "cliente":
            for tipo in TIPOS_ENDERECO_CLIENTE:
                pref = f"endereco_{tipo}_"
                subs = {c[len(pref):] for c in alterados if c.startswith(pref)}
                if subs:
                    ends_alterados[f"endereco_{tipo}"] = subs
        for chave, valor in reg.items():
            if chave in ends_alterados:
                parcial[chave] = {k_e: v_e for k_e, v_e in valor.items() if k_e in ends_alterados[chave]}
            elif chave == "referencias" and ref_alterada:
                parcial["referencias"] = valor
            elif chave in alterados:
                parcial[chave] = valor
        if cadastro == "cliente":
            for chave_end in ends_alterados:
                if chave_end not in parcial and chave_end != "endereco_principal":
                    parcial[chave_end] = None
        if cadastro == "produto" and ref_alterada and "referencias" not in parcial:
            parcial["referencias"] = []
        if cadastro == "produto" and "arvore_catalogo" in alterados and "arvore_catalogo" not in parcial:
            parcial["arvore_catalogo"] = []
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
