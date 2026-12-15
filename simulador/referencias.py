"""Leitura compartilhada da coluna de referências do catálogo e da massa de demonstração."""
from __future__ import annotations

import json
import re
import unicodedata

from . import contrato as k

_PREFIXO = re.compile(
    r"^(?:ANTERIOR\s*:\s*)?(?:(?:REFER[EÊ]NCIAS? CRUZADAS?|REF\. CRUZADA|CROSS REFER(?:ENCES|[EÊ]NCIAS))\s*[-:]\s*)?",
    re.IGNORECASE,
)
_ORIGINAL = re.compile(r"^(?:C[ÓO]D\.? ORIGINAL|OEM|ORIGINAL)$", re.IGNORECASE)
# No formato sem dois-pontos só são marcas os nomes inequívocos desta fonte. Um
# pedaço de código sem marca não deve virar uma associação inventada.
_MARCA_SEM_SEPARADOR = re.compile(
    r"^(3-RHO|Fras-le|Perfect|Original|Sachs|Cofap|Nakata|NGK|Denso|Champion|Bosch|Knorr-Bremse|Wabco|Varga|Radnaq|Tirreno|Expedibor|Valeo|SKF|FAG|Monroe)\s+(.+)$",
    re.IGNORECASE,
)


_CODIGO_ISOLADO = re.compile(r"(?=.{3,30}$)(?=.*\d)[\w.-]+(?:/[\w.-]+)*")
_COM_MARCA_ENTRE_PARENTESES = re.compile(r"([^()]+?)\s*\(([^()]+)\)")


def _codigos(marca: str, valor: str) -> list[str]:
    """Distingue listas de códigos de prefixos, sufixos e barras da própria peça."""
    partes = re.split(r"\s+/\s+", valor)
    if len(partes) > 1 and any(len(x) == 1 for x in partes):
        # Não transformar um dígito isolado em nova referência.
        partes = [x for x in partes if len(x) > 1]
    # DS: 30046TD / .TE não atribui um segundo código chamado .TE.
    if len(partes) > 1 and not any(c.isdigit() for c in partes[-1]) and len(partes[-1]) <= 4:
        partes = [valor]
    if marca.upper() in ("WABCO", "WABCO PN") and len(valor) > 30:
        # Blocos do fabricante têm dez dígitos. Não atribuir um número solto entre eles.
        return re.findall(r"(?<!\S)\d{3} \d{3} \d{3} ?\d(?!\S)", valor)
    if not _ORIGINAL.fullmatch(marca):
        return partes
    codigos = []
    for parte in partes:
        segmentos = [x.strip() for x in parte.rstrip("/").split("/")]
        if len(segmentos) > 1 and all(len(x) >= 5 and re.search(r"\d", x) for x in segmentos):
            codigos.extend(segmentos)
        elif all(len(x) >= 6 and re.search(r"\d", x) for x in parte.split()):
            codigos.extend(parte.split())
        else:
            codigos.append(parte)
    return codigos


def _chave(valor: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", valor.casefold()) if not unicodedata.combining(c))


def parse_referencias(texto: object) -> list[tuple[str, str]]:
    """Mantém a primeira grafia de cada par, inclusive os zeros iniciais."""
    pares: list[tuple[str, str]] = []
    vistas: set[tuple[str, str]] = set()

    def incluir(marca: str, codigo: str) -> None:
        codigo = codigo.strip()
        marca = re.sub(r"\s+PN$", "", marca.strip(), flags=re.IGNORECASE)
        # Nesta fonte '0' avulso ocupa o lugar de uma referência ausente.
        if codigo == "0" or k.erro_referencia(codigo, marca):
            return
        chave = _chave(marca), re.sub("[^a-z0-9]", "", _chave(codigo))
        if chave not in vistas:
            pares.append((marca, codigo))
            vistas.add(chave)

    for grupo in re.split(r"[|;]", " ".join(str(texto or "").split())):
        anterior = ""
        for trecho in grupo.split(","):
            bruto = trecho.strip()
            item = _PREFIXO.sub("", bruto)
            if item.upper().startswith("CADASTRO MASTER "):
                item = item.rsplit(" - ", 1)[-1]
            herdar, anterior = anterior if item == bruto else "", ""
            if item.upper().startswith(("DESCRIÇÃO DO PRODUTO ", "DESCRICAO DO PRODUTO ")):
                continue
            marca, sep, valor = item.partition(":")
            if not sep:
                for parte in re.split(r"\s+/\s+", item):
                    encontrado = _MARCA_SEM_SEPARADOR.fullmatch(parte)
                    if encontrado:
                        incluir(*encontrado.groups())
                    elif herdar and re.fullmatch(r"\d[\w-]+ [A-Za-z](?:/\w+(?: [A-Za-z])?)*", parte):
                        incluir(herdar, parte)
                        anterior = herdar
                    elif (herdar or bruto != item) and _CODIGO_ISOLADO.fullmatch(parte):
                        incluir(herdar, parte)
                        anterior = herdar
                continue
            marca, valor = marca.strip(), valor.strip()
            if not marca or not valor:
                continue
            if marca.upper() == "FORD" and valor.upper().startswith("ORIGINAL MOTORCRAFT "):
                valor = valor[len("ORIGINAL MOTORCRAFT "):]
            # Nesta lista o texto entre parênteses é o fabricante. Em outros
            # formatos, como rolamentos, os parênteses fazem parte da descrição.
            if (marca.upper() in ("REFERENCIAS CROSS FARJ", "WABCO PN")
                    and not _COM_MARCA_ENTRE_PARENTESES.sub("", valor).strip()):
                for codigo, fabricante in _COM_MARCA_ENTRE_PARENTESES.findall(valor):
                    incluir(fabricante, codigo)
                continue
            for codigo in _codigos(marca, valor):
                incluir(marca, codigo)
            anterior = marca
    if len(pares) > k.MAX_REFERENCIAS:
        raise ValueError(f"Referências cruzadas acima do limite de {k.MAX_REFERENCIAS}. Revise o produto.")
    return pares


def colunas_referencias(pares: list[tuple[str, str]]) -> dict[str, str]:
    """As colunas do arquivo original continuam legíveis. As demais cabem em uma única coluna opcional."""
    campos = {}
    for i, (marca, codigo) in enumerate(pares[:k.NUM_REFERENCIAS_FIXAS], start=1):
        campos[f"referencia_{i}"], campos[f"marca_referencia_{i}"] = codigo, marca
    extras = [{"marca_nome": m, "codigo": c} for m, c in pares[k.NUM_REFERENCIAS_FIXAS:]]
    if extras:
        campos["referencias_adicionais"] = json.dumps(extras, ensure_ascii=False, separators=(",", ":"))
    return campos
