"""Catálogo oficial e gerador de exemplos dos endpoints da API REST Central (/v1) do Macuxi ERP.

Espelho fiel do contrato REST v1 do Macuxi ERP v0.3.58 (ADR 0027 + Frente B + Fases 1–3 + Benchmark Mercos):
- 9 cadastros × 7 operações = 63 operações (sem `/v1/enderecos` e sem `/v1/produtos/{id}/unidades`)
- `pedidos` = 9 operações (inclui `POST /v1/pedidos/{id}/retorno` e `POST /v1/pedidos/simular-impostos`)
- `pre-cadastros` = 5 operações
- `notas-fiscais` (somente leitura, RN-INF-19) = 5 operações
- `titulos` = 6 operações
- `lotes` e `cursores` = 3 operações
- `plataforma` (`/sinal`) e `documentacao` (`/openapi.json`) = 2 operações
Total: 93 operações em 47 caminhos únicos.

Todos os exemplos gerados utilizam exclusivamente registros fictícios (Regra 2).
"""
from __future__ import annotations

import hashlib
import re
import urllib.parse
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

from . import contrato as k

if TYPE_CHECKING:
    from .banco import Banco

RECURSO_PARA_CADASTRO_LOCAL: dict[str, str] = {
    "filiais": "filial",
    "vendedores": "vendedor",
    "formas-pagamento": "forma_pagamento",
    "prazos-pagamento": "prazo_pagamento",
    "catalogo": "catalogo_no",
    "produtos": "produto",
    "precos": "preco",
    "estoque": "estoque",
    "clientes": "cliente",
}

ROTULOS_GRUPOS_ENDPOINTS: dict[str, str] = {
    "documentacao": "Documentação (OpenAPI)",
    "plataforma": "Plataforma (Sinal)",
    "lotes": "Lotes e Cursores",
    "filiais": "Filiais",
    "vendedores": "Vendedores",
    "formas-pagamento": "Formas de pagamento",
    "prazos-pagamento": "Prazos de pagamento",
    "catalogo": "Catálogo (árvore)",
    "produtos": "Produtos",
    "precos": "Preços",
    "estoque": "Estoque",
    "clientes": "Clientes",
    "pedidos": "Pedidos (ERP)",
    "pre-cadastros": "Pré-cadastros (ERP)",
    "notas-fiscais": "Notas fiscais (ERP · somente leitura)",
    "titulos": "Títulos a receber (ERP)",
}

_UUID_PLACEHOLDER_NOTA = "00000000-0000-4000-8000-000000000101"
_UUID_PLACEHOLDER_CLIENTE = "00000000-0000-4000-8000-000000000201"
_UUID_PLACEHOLDER_FILIAL = "00000000-0000-4000-8000-000000000301"
_UUID_PLACEHOLDER_PEDIDO = "00000000-0000-4000-8000-000000000401"
_UUID_PLACEHOLDER_PRECAD = "00000000-0000-4000-8000-000000000501"
_UUID_PLACEHOLDER_TITULO = "00000000-0000-4000-8000-000000000601"
_UUID_PLACEHOLDER_LOTE = "00000000-0000-4000-8000-000000000701"
_UUID_PLACEHOLDER_PRODUTO = "00000000-0000-4000-8000-000000000801"


@dataclass(frozen=True)
class EspecificacaoEndpoint:
    metodo: str
    caminho: str  # sem o prefixo /v1 (ex.: "/titulos/{id}/baixas")
    recurso: str
    escopo: str
    modulo: str
    resumo: str
    idempotencia: str = "nenhuma"  # obrigatoria | opcional | nenhuma
    tem_corpo: bool = False
    parametros_caminho: tuple[str, ...] = ()
    query_padrao: str = ""
    somente_leitura: bool = False
    tipo_resposta: str = "json"  # json | xml | pdf
    publico: bool = False
    cadastro_local: str | None = None

    @property
    def caminho_completo(self) -> str:
        return f"{k.PREFIXO_REST}{self.caminho}"

    @property
    def id(self) -> str:
        return f"{self.metodo} {self.caminho_completo}"

    @property
    def eh_leitura(self) -> bool:
        return self.metodo == "GET"


def _endpoints_cadastro(recurso: str) -> list[EspecificacaoEndpoint]:
    cad = RECURSO_PARA_CADASTRO_LOCAL[recurso]
    return [
        EspecificacaoEndpoint(
            metodo="GET",
            caminho=f"/{recurso}",
            recurso=recurso,
            escopo=f"{recurso}:ler",
            modulo="cadastros",
            resumo=f"Listar {recurso} (paginação delta por cursor)",
            query_padrao="limite=50&incluir_inativos=true" if recurso == "filiais" else "limite=10&incluir_inativos=true",
            cadastro_local=cad,
        ),
        EspecificacaoEndpoint(
            metodo="POST",
            caminho=f"/{recurso}",
            recurso=recurso,
            escopo=f"{recurso}:escrever",
            modulo="cadastros",
            resumo=f"Criar registro em {recurso}",
            idempotencia="obrigatoria",
            tem_corpo=True,
            cadastro_local=cad,
        ),
        EspecificacaoEndpoint(
            metodo="POST",
            caminho=f"/{recurso}/lotes",
            recurso=recurso,
            escopo=f"{recurso}:lote",
            modulo="cadastros",
            resumo=f"Enviar lote assíncrono de {recurso}",
            idempotencia="obrigatoria",
            tem_corpo=True,
            cadastro_local=cad,
        ),
        EspecificacaoEndpoint(
            metodo="GET",
            caminho=f"/{recurso}/{{id}}",
            recurso=recurso,
            escopo=f"{recurso}:ler",
            modulo="cadastros",
            resumo=f"Consultar {recurso} por UUID ou ext:<external_id>",
            parametros_caminho=("id",),
            cadastro_local=cad,
        ),
        EspecificacaoEndpoint(
            metodo="PATCH",
            caminho=f"/{recurso}/{{id}}",
            recurso=recurso,
            escopo=f"{recurso}:escrever",
            modulo="cadastros",
            resumo=f"Atualização parcial em {recurso}",
            tem_corpo=True,
            parametros_caminho=("id",),
            cadastro_local=cad,
        ),
        EspecificacaoEndpoint(
            metodo="PUT",
            caminho=f"/{recurso}/{{id}}",
            recurso=recurso,
            escopo=f"{recurso}:escrever",
            modulo="cadastros",
            resumo=f"Substituir ou fazer upsert em {recurso}",
            tem_corpo=True,
            parametros_caminho=("id",),
            cadastro_local=cad,
        ),
        EspecificacaoEndpoint(
            metodo="DELETE",
            caminho=f"/{recurso}/{{id}}",
            recurso=recurso,
            escopo=f"{recurso}:escrever",
            modulo="cadastros",
            resumo=f"Exclusão lógica (inativação) em {recurso}",
            parametros_caminho=("id",),
            cadastro_local=cad,
        ),
    ]


def _construir_catalogo() -> tuple[EspecificacaoEndpoint, ...]:
    lista: list[EspecificacaoEndpoint] = [
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/openapi.json",
            recurso="documentacao",
            escopo="",
            modulo="",
            resumo="Especificação OpenAPI 3.1.0 da API REST Central (pública)",
            publico=True,
        ),
        EspecificacaoEndpoint(
            metodo="POST",
            caminho="/sinal",
            recurso="plataforma",
            escopo="",
            modulo="cadastros",
            resumo="Registrar sinal de vida (heartbeat) do conector ou integrador",
            tem_corpo=True,
        ),
    ]

    for rec in k.RECURSOS_CADASTROS_REST:
        lista.extend(_endpoints_cadastro(rec))

    # Pedidos (9)
    lista.extend([
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/pedidos",
            recurso="pedidos",
            escopo="pedidos:ler",
            modulo="pedido",
            resumo="Listar pedidos (paginação delta por cursor)",
            query_padrao="limite=10&incluir_inativos=true",
        ),
        EspecificacaoEndpoint(
            metodo="POST",
            caminho="/pedidos",
            recurso="pedidos",
            escopo="pedidos:escrever",
            modulo="pedido",
            resumo="Criar registro em pedidos",
            idempotencia="obrigatoria",
            tem_corpo=True,
        ),
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/pedidos/{id}",
            recurso="pedidos",
            escopo="pedidos:ler",
            modulo="pedido",
            resumo="Consultar pedidos por UUID ou ext:<external_id>",
            parametros_caminho=("id",),
        ),
        EspecificacaoEndpoint(
            metodo="PATCH",
            caminho="/pedidos/{id}",
            recurso="pedidos",
            escopo="pedidos:escrever",
            modulo="pedido",
            resumo="Atualização parcial em pedidos (status/observação, RN-PED-02)",
            tem_corpo=True,
            parametros_caminho=("id",),
        ),
        EspecificacaoEndpoint(
            metodo="DELETE",
            caminho="/pedidos/{id}",
            recurso="pedidos",
            escopo="pedidos:escrever",
            modulo="pedido",
            resumo="Exclusão lógica (inativação) em pedidos",
            parametros_caminho=("id",),
        ),
        EspecificacaoEndpoint(
            metodo="POST",
            caminho="/pedidos/{id}/cancelar",
            recurso="pedidos",
            escopo="pedidos:escrever",
            modulo="pedido",
            resumo="Cancelar pedido quando permitido pela RN-PED-02",
            idempotencia="obrigatoria",
            tem_corpo=True,
            parametros_caminho=("id",),
        ),
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/pedidos/{id}/retorno",
            recurso="pedidos",
            escopo="pedidos:ler",
            modulo="pedido",
            resumo="Consultar retorno operacional e de faturamento do pedido",
            parametros_caminho=("id",),
        ),
        EspecificacaoEndpoint(
            metodo="POST",
            caminho="/pedidos/{id}/retorno",
            recurso="pedidos",
            escopo="pedidos:escrever",
            modulo="pedido",
            resumo="Registrar retorno operacional do pedido (estágio, críticas e cortes)",
            idempotencia="opcional",
            tem_corpo=True,
            parametros_caminho=("id",),
        ),
        EspecificacaoEndpoint(
            metodo="POST",
            caminho="/pedidos/simular-impostos",
            recurso="pedidos",
            escopo="pedidos:ler",
            modulo="pedido",
            resumo="Simular impostos por fora do pedido (ICMS-ST, IPI e Desconto SUFRAMA)",
            idempotencia="nenhuma",
            tem_corpo=True,
            somente_leitura=True,
        ),
    ])

    # Pré-cadastros (5)
    lista.extend([
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/pre-cadastros",
            recurso="pre-cadastros",
            escopo="pre-cadastros:ler",
            modulo="cadastros",
            resumo="Listar pre-cadastros (paginação delta por cursor)",
            query_padrao="limite=10&incluir_inativos=true",
        ),
        EspecificacaoEndpoint(
            metodo="POST",
            caminho="/pre-cadastros",
            recurso="pre-cadastros",
            escopo="pre-cadastros:escrever",
            modulo="cadastros",
            resumo="Criar registro em pre-cadastros",
            idempotencia="obrigatoria",
            tem_corpo=True,
        ),
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/pre-cadastros/{id}",
            recurso="pre-cadastros",
            escopo="pre-cadastros:ler",
            modulo="cadastros",
            resumo="Consultar pre-cadastros por UUID ou ext:<external_id>",
            parametros_caminho=("id",),
        ),
        EspecificacaoEndpoint(
            metodo="PATCH",
            caminho="/pre-cadastros/{id}",
            recurso="pre-cadastros",
            escopo="pre-cadastros:escrever",
            modulo="cadastros",
            resumo="Atualização parcial em pre-cadastros (aprovar/recusar)",
            tem_corpo=True,
            parametros_caminho=("id",),
        ),
        EspecificacaoEndpoint(
            metodo="DELETE",
            caminho="/pre-cadastros/{id}",
            recurso="pre-cadastros",
            escopo="pre-cadastros:escrever",
            modulo="cadastros",
            resumo="Exclusão lógica (inativação) em pre-cadastros",
            parametros_caminho=("id",),
        ),
    ])

    # Notas fiscais (5 — 100% somente leitura, RN-INF-19)
    lista.extend([
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/notas-fiscais",
            recurso="notas-fiscais",
            escopo="notas-fiscais:ler",
            modulo="faturamento",
            resumo="Listar notas-fiscais (paginação delta por cursor; filtros incluir_itens, dias e emitida_desde)",
            query_padrao="limite=50&incluir_inativos=true",
            somente_leitura=True,
        ),
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/notas-fiscais/{id}",
            recurso="notas-fiscais",
            escopo="notas-fiscais:ler",
            modulo="faturamento",
            resumo="Consultar notas-fiscais por UUID ou ext:<external_id>",
            parametros_caminho=("id",),
            somente_leitura=True,
        ),
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/notas-fiscais/{id}/eventos",
            recurso="notas-fiscais",
            escopo="notas-fiscais:ler",
            modulo="faturamento",
            resumo="Listar histórico de eventos fiscais da NF-e (somente leitura)",
            parametros_caminho=("id",),
            somente_leitura=True,
        ),
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/notas-fiscais/{id}/xml",
            recurso="notas-fiscais",
            escopo="notas-fiscais:ler",
            modulo="faturamento",
            resumo="Baixar XML autorizado da NF-e (RN-FAT-03)",
            parametros_caminho=("id",),
            somente_leitura=True,
            tipo_resposta="xml",
        ),
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/notas-fiscais/{id}/danfe",
            recurso="notas-fiscais",
            escopo="notas-fiscais:ler",
            modulo="faturamento",
            resumo="Baixar DANFE PDF da NF-e autorizada",
            parametros_caminho=("id",),
            somente_leitura=True,
            tipo_resposta="pdf",
        ),
    ])

    # Títulos a receber (6)
    lista.extend([
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/titulos",
            recurso="titulos",
            escopo="titulos:ler",
            modulo="faturamento",
            resumo="Listar titulos (paginação delta por cursor)",
            query_padrao="limite=50&incluir_inativos=true",
        ),
        EspecificacaoEndpoint(
            metodo="POST",
            caminho="/titulos",
            recurso="titulos",
            escopo="titulos:escrever",
            modulo="faturamento",
            resumo="Criar ou atualizar (upsert) título a receber (RN-FAT-06)",
            idempotencia="obrigatoria",
            tem_corpo=True,
        ),
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/titulos/{id}",
            recurso="titulos",
            escopo="titulos:ler",
            modulo="faturamento",
            resumo="Consultar titulos por UUID ou ext:<external_id>",
            parametros_caminho=("id",),
        ),
        EspecificacaoEndpoint(
            metodo="PATCH",
            caminho="/titulos/{id}",
            recurso="titulos",
            escopo="titulos:escrever",
            modulo="faturamento",
            resumo="Atualização parcial em titulos (vencimento/status)",
            tem_corpo=True,
            parametros_caminho=("id",),
        ),
        EspecificacaoEndpoint(
            metodo="DELETE",
            caminho="/titulos/{id}",
            recurso="titulos",
            escopo="titulos:escrever",
            modulo="faturamento",
            resumo="Cancelar logicamente título a receber",
            parametros_caminho=("id",),
        ),
        EspecificacaoEndpoint(
            metodo="POST",
            caminho="/titulos/{id}/baixas",
            recurso="titulos",
            escopo="titulos:escrever",
            modulo="faturamento",
            resumo="Registrar baixa externa de título a receber (RN-FAT-06)",
            idempotencia="obrigatoria",
            tem_corpo=True,
            parametros_caminho=("id",),
        ),
    ])

    # Lotes e Cursores (3)
    lista.extend([
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/cursores/{entidade}",
            recurso="lotes",
            escopo="",
            modulo="cadastros",
            resumo="Consultar último cursor de entrada gravado para o conector e entidade/recurso",
            parametros_caminho=("entidade",),
        ),
        EspecificacaoEndpoint(
            metodo="GET",
            caminho="/lotes/{id}",
            recurso="lotes",
            escopo="",
            modulo="cadastros",
            resumo="Consultar situação e erros por linha de um lote assíncrono",
            parametros_caminho=("id",),
            query_padrao="limite_erros=50",
        ),
        EspecificacaoEndpoint(
            metodo="POST",
            caminho="/lotes/{id}/confirmar-inativacao",
            recurso="lotes",
            escopo="",
            modulo="cadastros",
            resumo="Confirmar inativação de carga completa acima da trava de 30% (RN-INF-22)",
            idempotencia="obrigatoria",
            tem_corpo=True,
            parametros_caminho=("id",),
        ),
    ])

    return tuple(lista)


CATALOGO_ENDPOINTS_REST: tuple[EspecificacaoEndpoint, ...] = _construir_catalogo()
ENDPOINTS_POR_ID: dict[str, EspecificacaoEndpoint] = {e.id: e for e in CATALOGO_ENDPOINTS_REST}
GRUPOS_ENDPOINTS: tuple[str, ...] = tuple(dict.fromkeys(e.recurso for e in CATALOGO_ENDPOINTS_REST))


def buscar_endpoint(metodo: str, caminho: str) -> EspecificacaoEndpoint:
    """Localiza uma especificação pelo método HTTP e caminho (com ou sem `/v1`)."""
    cam = caminho.strip()
    if not cam.startswith(k.PREFIXO_REST):
        cam = k.PREFIXO_REST + (cam if cam.startswith("/") else "/" + cam)
    chave = f"{metodo.upper()} {cam}"
    if chave not in ENDPOINTS_POR_ID:
        raise KeyError(f"Endpoint não encontrado no catálogo oficial: {chave}")
    return ENDPOINTS_POR_ID[chave]


def _codificar_segmento_caminho(valor: str) -> str:
    txt = (valor or "").strip()
    if not txt:
        raise ValueError("Parâmetro de caminho obrigatório não informado.")
    if txt.startswith("ext:"):
        bruto = txt[4:]
        if "%" in bruto:
            return txt
        return k.url_external_id(bruto)
    return urllib.parse.quote(txt, safe="")


def montar_caminho_endpoint(
    spec: EspecificacaoEndpoint,
    params: dict[str, str] | None = None,
    query: str = "",
) -> str:
    """Resolve os placeholders `{id}` ou `{entidade}` e anexa query string opcional."""
    mapa = params or {}
    caminho = spec.caminho
    for nome in spec.parametros_caminho:
        val = (mapa.get(nome) or "").strip()
        if not val:
            raise ValueError(f"Informe o parâmetro de caminho '{{{nome}}}' para {spec.id}.")
        caminho = caminho.replace(f"{{{nome}}}", _codificar_segmento_caminho(val))
    restante = re.findall(r"\{[^}]+\}", caminho)
    if restante:
        raise ValueError(f"Parâmetros não resolvidos no caminho: {', '.join(restante)}")
    qs = (query or "").strip().lstrip("?")
    return f"{caminho}?{qs}" if qs else caminho


def _primeira_linha(banco: Banco | None, cad: str) -> dict | None:
    if banco is None:
        return None
    linhas = banco.linhas(cad, "", 1)
    return linhas[0] if linhas else None


def _primeiro_recebido(banco: Banco | None, tabela: str) -> dict | None:
    if banco is None:
        return None
    linhas = banco.listar_recebidos(tabela, "", 1)
    return linhas[0] if linhas else None


def _nota_autorizada_local(banco: Banco | None) -> dict | None:
    if banco is None:
        return None
    linhas = banco.listar_recebidos("notas_fiscais_erp", "", 50)
    autorizada = next((nf for nf in linhas if nf.get("status") == "autorizada" and nf.get("id")), None)
    if autorizada:
        return autorizada
    return linhas[0] if linhas else None


def _digito_verificador(base: str, pesos: list[int]) -> str:
    soma = sum(int(d) * p for d, p in zip(base, pesos)) % 11
    return "0" if soma < 2 else str(11 - soma)


def _gerar_cnpj_ficticio(semente: str) -> str:
    """Gera CNPJ fictício (14 dígitos) válido e determinístico a partir da semente para evitar conflito 409."""
    digest = hashlib.sha256(f"sim-cnpj:{semente}".encode("utf-8")).digest()
    num = int.from_bytes(digest[:6], "big") % 10_000_000
    base8 = f"9{num:07d}"  # prefixo 9 para afastar de CNPJs do mockup (11222333 / 70000001)
    base12 = base8 + "0001"
    p1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    d1 = _digito_verificador(base12, p1)
    d2 = _digito_verificador(base12 + d1, [6] + p1)
    return base12 + d1 + d2


def _gerar_cpf_ficticio(semente: str) -> str:
    """Gera CPF fictício (11 dígitos) válido e determinístico a partir da semente para evitar conflito 409."""
    digest = hashlib.sha256(f"sim-cpf:{semente}".encode("utf-8")).digest()
    num = int.from_bytes(digest[:6], "big") % 100_000_000
    base9 = f"9{num:08d}"
    if len(set(base9)) == 1:
        base9 = "900000001"
    d1 = str((sum(int(base9[i]) * (10 - i) for i in range(9)) * 10 % 11) % 10)
    base10 = base9 + d1
    d2 = str((sum(int(base10[i]) * (11 - i) for i in range(10)) * 10 % 11) % 10)
    return base10 + d2


def _linha_exemplo_cadastro(
    cad: str,
    banco: Banco | None,
    sufixo_sim: str | None = None,
    contexto: dict[str, str] | None = None,
) -> dict[str, str]:
    """Monta uma linha de cadastro fictícia válida (priorizando IDs criados no contexto da simulação)."""
    ctx = contexto or {}
    filial = _primeira_linha(banco, "filial")
    fil_ext = ctx.get("filial_external_id") or (filial or {}).get("external_id") or "SIM-FIL-01"
    vendedor = _primeira_linha(banco, "vendedor")
    ven_ext = ctx.get("vendedor_external_id") or (vendedor or {}).get("external_id") or "SIM-VEN-01"
    forma = _primeira_linha(banco, "forma_pagamento")
    for_ext = ctx.get("forma_pagamento_external_id") or (forma or {}).get("external_id") or "SIM-FOR-PIX"
    prod = _primeira_linha(banco, "produto")
    pro_ext = ctx.get("produto_external_id") or (prod or {}).get("external_id") or "SIM-PRO-01"

    existente = _primeira_linha(banco, cad) if sufixo_sim is None else None
    if existente:
        return dict(existente)

    tag = sufixo_sim or "001"
    hoje = date.today().isoformat()
    modelos: dict[str, dict[str, str]] = {
        "filial": {
            "external_id": f"SIM-FIL-{tag}", "ativo": "1", "codigo": f"S{tag[:8]}",
            "nome": f"Filial Simulada {tag}", "cnpj": _gerar_cnpj_ficticio(tag), "crt": "3",
            "logradouro": "Av. Simulada", "numero": "100", "bairro": "Centro",
            "cidade": "Manaus", "uf": "AM", "cep": "69000000", "regime_pis_cofins": "nao_cumulativo",
        },
        "vendedor": {
            "external_id": f"SIM-VEN-{tag}", "ativo": "1",
            "nome": f"Vendedor Simulado {tag}", "filial_external_id": fil_ext,
        },
        "forma_pagamento": {
            "external_id": f"SIM-FOR-{tag}", "ativo": "1", "codigo": "PIX", "nome": f"PIX Simulado {tag}",
        },
        "prazo_pagamento": {
            # RN-CAD-15: forma à vista (PIX/Dinheiro/Débito) exige parcelas [0] (e [0] também é aceito em boleto/cartão).
            "external_id": f"SIM-PRA-{tag}", "ativo": "1", "forma_external_id": for_ext,
            "codigo": f"P{tag[:8]}", "parcelas_dias": "0", "descricao": f"Prazo Simulado {tag}",
        },
        "catalogo_no": {
            "external_id": f"SIM-CAT-{tag}", "ativo": "1", "codigo": f"CAT-{tag}",
            "nome": f"Categoria Simulada {tag}", "pai_external_id": "", "nivel": "1", "ordem": "1",
        },
        "produto": {
            "external_id": f"SIM-PRO-{tag}", "ativo": "1", "sku": f"SIM-SKU-{tag}",
            "nome": f"Filtro de Óleo Simulado {tag}", "unidade": "UN",
            "caixa_master_unidade": "CX", "caixa_master_quantidade": "12", "caixa_master_ean": "7891234567895",
            "marca": "BAP SIM", "ncm": "84212300", "cest": "0103700",
        },
        "preco": {
            "external_id": f"SIM-PRC-{tag}", "ativo": "1", "tabela_external_id": f"TAB-SIM-{tag}",
            "tabela_nome": f"Tabela Simulada {tag}", "vigencia_inicio": hoje,
            "produto_external_id": pro_ext, "unidade": "UN", "preco_cents": "4990", "filial_external_id": fil_ext,
        },
        "estoque": {
            "external_id": f"SIM-EST-{tag}", "ativo": "1", "deposito_external_id": "DEP-SIM-01",
            "deposito_nome": "Depósito Central Simulado", "produto_external_id": pro_ext,
            "saldo": "25", "filial_external_id": fil_ext,
        },
        "cliente": {
            "external_id": f"SIM-CLI-{tag}", "ativo": "1", "razao_social": f"Oficina Simulada {tag} Ltda",
            "nome_fantasia": f"Oficina Simulada {tag}", "documento": _gerar_cpf_ficticio(tag),
            "vendedor_external_id": ven_ext, "filial_external_id": fil_ext,
            "limite_credito_cents": "250000", "formas_pagamento": "PIX|BOLETO",
            "endereco_principal_codigo_uf": "13", "endereco_principal_uf": "AM",
            "endereco_principal_codigo_municipio": "1302603", "endereco_principal_municipio": "Manaus",
            "endereco_principal_bairro": "Flores", "endereco_principal_cep": "69058795",
            "endereco_principal_logradouro": "Av. Constantino Nery", "endereco_principal_numero": "200",
            "endereco_principal_complemento": "Sala 1",
            "endereco_cobranca_codigo_uf": "13", "endereco_cobranca_uf": "AM",
            "endereco_cobranca_codigo_municipio": "1302603", "endereco_cobranca_municipio": "Manaus",
            "endereco_cobranca_bairro": "Centro", "endereco_cobranca_cep": "69010001",
            "endereco_cobranca_logradouro": "Av. Eduardo Ribeiro", "endereco_cobranca_numero": "120",
            "endereco_cobranca_complemento": "Conj. 3",
            "endereco_entrega_codigo_uf": "13", "endereco_entrega_uf": "AM",
            "endereco_entrega_codigo_municipio": "1302603", "endereco_entrega_municipio": "Manaus",
            "endereco_entrega_bairro": "Aleixo", "endereco_entrega_cep": "69060000",
            "endereco_entrega_logradouro": "Rua das Flores", "endereco_entrega_numero": "88",
            "endereco_entrega_complemento": "Galpão B",
        },
    }
    return modelos[cad]


def _campo_patch_cadastro(cad: str, payload_completo: dict) -> dict:
    candidatos = {
        "filial": ("nome", "Filial Simulada (PATCH)"),
        "vendedor": ("nome", "Vendedor Simulado (PATCH)"),
        "forma_pagamento": ("nome", "Forma Simulada (PATCH)"),
        "prazo_pagamento": ("descricao", "Prazo Simulado (PATCH)"),
        "catalogo_no": ("nome", "Categoria Simulada (PATCH)"),
        "produto": ("nome", "Produto Simulado (PATCH)"),
        "preco": ("preco_cents", int(payload_completo.get("preco_cents") or 4990) + 100),
        "estoque": ("saldo", int(float(payload_completo.get("saldo") or 10)) + 1),
        "cliente": ("nome_fantasia", "Oficina Simulada (PATCH)"),
    }
    campo, valor = candidatos.get(cad, ("ativo", True))
    return {campo: valor}


def gerar_exemplo_endpoint(
    spec: EspecificacaoEndpoint,
    banco: Banco | None = None,
    conector_id: str = "bancocliente",
    versao_simulador: str = "1.0.13",
    sufixo_sim: str | None = None,
    contexto: dict[str, str] | None = None,
) -> tuple[dict[str, str], str, dict | None]:
    """Gera `(params_caminho, query_string, corpo_json)` válidos para qualquer endpoint do catálogo oficial."""
    ctx = contexto or {}
    params: dict[str, str] = {}
    query = spec.query_padrao
    corpo: dict | None = None
    tag = sufixo_sim or "001"

    # Documentação e Plataforma
    if spec.caminho == "/openapi.json":
        return {}, "", None

    if spec.caminho == "/sinal":
        return {}, "", {
            "versao_contrato": k.VERSAO_CONTRATO,
            "conector_id": conector_id,
            "versao_conector": versao_simulador,
            "em": k.agora_utc(),
            "fila": [],
            "entidades": [],
        }

    # Lotes e Cursores
    if spec.caminho == "/cursores/{entidade}":
        return {"entidade": ctx.get("entidade") or "produtos"}, "", None

    if spec.caminho == "/lotes/{id}":
        lote_id = ctx.get("lote_id")
        if not lote_id and banco is not None:
            hist = banco.historico(limite=20, operacao="lote")
            lote_id = next((h["lote_id"] for h in hist if h.get("lote_id")), None)
        return {"id": lote_id or _UUID_PLACEHOLDER_LOTE}, query, None

    if spec.caminho == "/lotes/{id}/confirmar-inativacao":
        lote_id = ctx.get("lote_id") or _UUID_PLACEHOLDER_LOTE
        return {"id": lote_id}, "", {}

    # Os 9 cadastros padrão
    if spec.cadastro_local and spec.cadastro_local in RECURSO_PARA_CADASTRO_LOCAL.values():
        cad = spec.cadastro_local
        if spec.metodo == "GET" and not spec.parametros_caminho:
            return {}, query, None
        linha = _linha_exemplo_cadastro(cad, banco, sufixo_sim=sufixo_sim, contexto=ctx)
        ext = ctx.get(f"{cad}_external_id") or linha["external_id"]
        linha["external_id"] = ext
        if "id" in spec.parametros_caminho:
            params["id"] = k.url_external_id(ext)
        if spec.metodo == "GET":
            return params, "", None
        if spec.metodo == "DELETE":
            return params, "", None
        if spec.caminho.endswith("/lotes"):
            reg, _ = k.para_registro(cad, linha)
            return {}, "", k.envelope(cad, [reg], cursor=None, modo="delta")
        payload, _ = k.para_payload_unitario(cad, linha)
        if spec.metodo == "PATCH":
            return params, "", _campo_patch_cadastro(cad, payload)
        return params, "", payload

    # Pedidos
    if spec.recurso == "pedidos":
        ped = _primeiro_recebido(banco, "pedidos_erp")
        ped_id = ctx.get("pedido_id") or (ped or {}).get("id") or _UUID_PLACEHOLDER_PEDIDO
        if "id" in spec.parametros_caminho:
            params["id"] = ped_id
        if spec.metodo == "GET":
            return params, query if not params else "", None
        if spec.metodo == "POST" and spec.caminho == "/pedidos/simular-impostos":
            item_sim: dict = {
                "sequencia": 1,
                "codigo": f"SIM-SKU-{tag}",
                "quantidade_escala4": 20000,  # Qtd4 (× 10^4): 2 UN (RN-PED-12)
                "valor_unitario_cents": 4990,
                "desconto_cents": 0,
                "mva_bp": 4000,
                "aliquota_icms_proprio_bp": 1200,
                "aliquota_icms_st_bp": 2000,
                "aliquota_ipi_bp": 300,
                "desconto_suframa_bp": 700,
            }
            if ctx.get("produto_id"):
                item_sim["produto_id"] = ctx["produto_id"]
            corpo_sim: dict = {
                "uf_destino": "AM",
                "suframa_ativo": True,
                "itens": [item_sim],
            }
            if ctx.get("filial_emissora_id") or ctx.get("filial_id"):
                corpo_sim["filial_id"] = ctx.get("filial_emissora_id") or ctx["filial_id"]
            if ctx.get("cliente_id"):
                corpo_sim["cliente_id"] = ctx["cliente_id"]
            return {}, "", corpo_sim
        if spec.metodo == "POST" and spec.caminho == "/pedidos":
            corpo_ped: dict = {
                "origem": "bko",
                "external_id": f"SIM-PED-{tag}",
                # RN-PED-03: filial não emissora gera pendência bloqueante; prioriza filial emissora ativa da empresa.
                "filial_id": ctx.get("filial_emissora_id") or ctx.get("filial_id") or _UUID_PLACEHOLDER_FILIAL,
                "cliente_id": ctx.get("cliente_id") or _UUID_PLACEHOLDER_CLIENTE,
                "observacao": f"Pedido simulado {tag} via Macuxi Simulador",
                "itens": [
                    {
                        "produto_id": ctx.get("produto_id") or _UUID_PLACEHOLDER_PRODUTO,
                        "quantidade": 20000,  # Qtd4 (× 10^4): 2 UN (RN-CAD-17)
                        "preco_unitario_centavos": 4990,
                    }
                ],
            }
            if ctx.get("prazo_pagamento_id"):
                corpo_ped["condicao_pagamento_id"] = ctx["prazo_pagamento_id"]
            if ctx.get("tabela_preco_id"):
                corpo_ped["tabela_preco_id"] = ctx["tabela_preco_id"]
            return {}, "", corpo_ped
        if spec.metodo == "POST" and spec.caminho == "/pedidos/{id}/retorno":
            prod_local = _primeira_linha(banco, "produto")
            prod_ext = ctx.get("produto_external_id") or (prod_local or {}).get("external_id") or f"SIM-PRO-{tag}"
            return params, "", {
                "posicao_operacional": "em_separacao",
                "criticas": [
                    {
                        "codigo": "SIM_AVISO_ESTOQUE",
                        "severidade": "aviso",
                        "mensagem": f"Validação operacional simulada via API REST ({tag})",
                        "sequencia_item": 1,
                        "registrado_em": k.agora_utc(),
                    }
                ],
                "itens_cortados": [
                    {
                        "sequencia": 1,
                        "produto_external_id": prod_ext,
                        "quantidade_pedida": 2,
                        "quantidade_atendida": 1,
                        "quantidade_cortada": 1,
                        "motivo": "Corte parcial simulado via API REST",
                    }
                ],
            }
        if spec.metodo == "PATCH":
            # RN-PED-02 / RN-PED-03: aprova apenas quando em análise sem pendência bloqueante; senão atualiza observação.
            if ctx.get("pedido_status") == "em_analise" and ctx.get("pedido_tem_bloqueante") != "1":
                return params, "", {
                    "observacao": f"Observação atualizada pelo Simulador ({tag})",
                    "status": "aprovado",
                    "justificativa": "Aprovação simulada via API REST",
                }
            return params, "", {"observacao": f"Observação atualizada pelo Simulador ({tag})"}
        if spec.caminho.endswith("/cancelar"):
            return params, "", {"motivo": "Cancelamento simulado via API REST"}
        return params, "", None

    # Pré-cadastros
    if spec.recurso == "pre-cadastros":
        pre = _primeiro_recebido(banco, "pre_cadastros_erp")
        pre_id = ctx.get("pre_cadastro_id") or (pre or {}).get("id") or _UUID_PLACEHOLDER_PRECAD
        if "id" in spec.parametros_caminho:
            params["id"] = pre_id
        if spec.metodo == "GET":
            return params, query if not params else "", None
        if spec.metodo == "POST":
            fil = _primeira_linha(banco, "filial")
            ven = _primeira_linha(banco, "vendedor")
            return {}, "", {
                "external_id": f"SIM-PRE-{tag}",
                "cliente_uuid": str(uuid4()),
                "razao_social": f"Auto Center Simulado {tag} Ltda",
                "documento": _gerar_cnpj_ficticio(f"pre:{tag}"),
                "nome_fantasia": f"Auto Center Simulado {tag}",
                "cidade": "Manaus",
                "uf": "AM",
                "cep": "69000000",
                "filial_external_id": ctx.get("filial_external_id") or (fil or {}).get("external_id") or "SIM-FIL-01",
                "vendedor_external_id": ctx.get("vendedor_external_id") or (ven or {}).get("external_id") or "SIM-VEN-01",
            }
        if spec.metodo == "PATCH":
            return params, "", {
                "status": "recusado",
                "motivo": "Recusa de validação simulada via API REST",
            }
        return params, "", None

    # Notas fiscais (somente leitura, RN-INF-19)
    if spec.recurso == "notas-fiscais":
        nf = _nota_autorizada_local(banco)
        nf_id = ctx.get("nota_id") or (nf or {}).get("id") or _UUID_PLACEHOLDER_NOTA
        if "id" in spec.parametros_caminho:
            params["id"] = nf_id
        return params, query if not params else "", None

    # Títulos a receber
    if spec.recurso == "titulos":
        tit = _primeiro_recebido(banco, "titulos_erp")
        nf = _nota_autorizada_local(banco)
        tit_id = ctx.get("titulo_id") or (tit or {}).get("id") or _UUID_PLACEHOLDER_TITULO
        nf_id = ctx.get("nota_id") or (nf or {}).get("id") or (tit or {}).get("nota_id") or _UUID_PLACEHOLDER_NOTA
        if "id" in spec.parametros_caminho:
            params["id"] = tit_id
        if spec.metodo == "GET":
            return params, query if not params else "", None
        venc = (date.today() + timedelta(days=30)).isoformat()
        if spec.metodo == "POST" and spec.caminho == "/titulos":
            parcela = max(1, min(999, int(ctx.get("titulo_parcela_livre") or 1)))
            return {}, "", {
                "external_id": f"SIM-TIT-{tag}",
                "nota_id": nf_id,
                "parcela": parcela,
                "total_parcelas": parcela,
                "valor_cents": 12500,
                "vencimento": venc,
            }
        if spec.metodo == "PATCH":
            return params, "", {"vencimento": (date.today() + timedelta(days=45)).isoformat()}
        if spec.caminho.endswith("/baixas"):
            return params, "", {
                "external_id": f"SIM-BX-{tag}",
                "valor_cents": 12500,
                "forma": "PIX",
                "data_baixa": date.today().isoformat(),
            }
        return params, "", None

    return params, query, corpo
