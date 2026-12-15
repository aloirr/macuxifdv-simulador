"""Identificação do saldo consolidado e reenvio das linhas recusadas pelo ERP."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Iterable


def par_estoque(linha: dict) -> tuple[str, str]:
    return ((linha.get("filial_external_id") or "").strip(), (linha.get("produto_external_id") or "").strip())


def identificador(cad: str, reg: dict) -> str:
    # O código de um depósito pode ter sido trocado entre montagens do mesmo saldo.
    return json.dumps(par_estoque(reg)) if cad == "estoque" else reg["external_id"]


def marco(reg: dict) -> tuple[str, str]:
    return reg["alterado_em"], reg["external_id"]


def depois_do_cursor(cursor: dict) -> str:
    data = datetime.fromisoformat(cursor["alterado_em"].replace("Z", "+00:00")).astimezone(timezone.utc)
    seguinte = (data + timedelta(milliseconds=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return seguinte


def recusas(registros: list[dict], resultado: dict) -> set[int]:
    """Uma linha pode ter vários erros. Não confundir a contagem de erros com a de linhas."""
    indices: set[int] = set()
    contagens = resultado.get("contagens", {})
    erros = resultado.get("erros", [])
    if not isinstance(contagens, dict) or not isinstance(erros, list):
        raise ValueError("O resultado do lote é inválido.")
    recebidas = contagens.get("recebidas", len(registros))
    if type(recebidas) is not int or recebidas != len(registros):
        raise ValueError("A quantidade recebida pelo ERP não confere com o lote.")
    por_id = {}
    for i, r in enumerate(registros):
        codigo = r["external_id"]
        por_id[codigo] = None if codigo in por_id else i
    for erro in erros:
        if not isinstance(erro, dict):
            raise ValueError("O ERP não identificou a linha recusada.")
        ext = erro.get("external_id")
        indice = erro.get("indice", por_id.get(ext) if isinstance(ext, str) else None)
        if type(indice) is not int or not 0 <= indice < len(registros):
            raise ValueError("O ERP não identificou a linha recusada.")
        if ext is not None and registros[indice]["external_id"] != ext:
            raise ValueError("O código da linha recusada não confere com o lote.")
        indices.add(indice)
    qtd = contagens.get("com_erro", 0)
    if type(qtd) is not int or len(indices) != qtd or (resultado["status"] == "concluido_com_erros" and not indices):
        raise ValueError("O resultado do lote não identifica todas as linhas recusadas.")
    return indices


def resolver_saldos(cliente, grupos: Iterable[list[dict]], vinculos: dict[tuple[str, str], str],
                    conferidos: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Na transição de uma base antiga, confere por filial e produto o ID já vinculado.

    Um GET paginado para os pares ambíguos, sem uma consulta por produto.
    O legado só admite carga e usa as vinculações locais já confirmadas.
    """
    consultar = getattr(cliente, "listar_delta", None)
    if not consultar:
        return {}
    procurar = {
        par_estoque(g[-1]): {l["external_id"].strip() for l in g}
        for g in grupos if len(g) > 1 and par_estoque(g[-1]) not in vinculos and par_estoque(g[-1]) not in conferidos
    }
    if not procurar:
        return {}
    confirmados = {}
    cursores: set[str] = set()
    cursor = None
    while True:
        res = consultar("estoque", cursor=cursor, incluir_inativos=True, limite=500)
        dados = res.json if isinstance(res.json, dict) else {}
        if res.status != 200 or not isinstance(dados.get("itens"), list):
            raise ValueError(f"Não foi possível conferir os saldos no ERP (HTTP {res.status}).")
        for item in dados["itens"]:
            if not isinstance(item, dict):
                raise ValueError("A resposta da consulta de saldos é inválida.")
            par = par_estoque(item)
            if par not in procurar:
                continue
            codigo = item.get("external_id")
            if codigo is None:
                continue
            if codigo not in procurar[par] or (par in confirmados and codigo != confirmados[par]):
                raise ValueError("O saldo do ERP tem um vínculo diferente. Confira a filial e o produto antes de enviar.")
            confirmados[par] = codigo
        if not dados.get("tem_mais"):
            conferidos.update(procurar)
            return confirmados
        cursor = dados.get("proximo_cursor")
        if not isinstance(cursor, str) or not cursor or cursor in cursores:
            raise ValueError("Não foi possível concluir a conferência dos saldos do ERP.")
        cursores.add(cursor)
