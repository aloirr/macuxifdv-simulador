"""Cliente HTTP da API REST central (/v1) e do modo legado (/v1/entrada) do Macuxi ERP (ADR 0027).

A chave nunca vai a log, arquivo, banco ou mensagem de erro: só o prefixo (8 caracteres). As mensagens de erro do ERP
não ecoam corpo nem credencial.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal
from math import isfinite
from typing import Callable
from uuid import UUID, uuid4

from . import config
from . import contrato as k
from . import endpoints as ep
from .banco import Banco, EnvioLote
from .saldos import identificador, marco, par_estoque, recusas, resolver_saldos

VERSAO_SIMULADOR = "1.0.27"

STATUS_FINAIS_LOTE = ("concluido", "concluido_com_erros", "falhou", "aguardando_confirmacao")


@dataclass
class Resposta:
    status: int
    json: dict | None
    cabecalhos: dict[str, str] = field(default_factory=dict)
    texto: str = ""
    conteudo_bytes: bytes = b""
    content_type: str = ""
    latencia_ms: int = 0


@dataclass(frozen=True)
class ErroAmigavel:
    status: int
    codigo: str
    mensagem: str
    endpoint: str = ""
    escopo_requerido: str = ""
    recurso: str = ""
    request_id: str = ""
    dica: str = ""
    passos: tuple[str, ...] = ()


class ErroRede(Exception):
    pass


class ErroModoApi(Exception):
    pass


class ErroLimiteCatalogo(ErroModoApi):
    """O simulador ainda não transmitiu o produto nesta tentativa."""


def _objeto_json(valor: object) -> dict:
    return valor if isinstance(valor, dict) else {}


def _cabecalho(r: Resposta, nome: str) -> str:
    alvo = nome.lower()
    for chave, valor in (r.cabecalhos or {}).items():
        if chave.lower() == alvo:
            return str(valor)
    return ""


def _acao_rotulo_pt(acao: str) -> str:
    mapa = {"ler": "Ler", "escrever": "Escrever", "lote": "Lote", "webhook": "Webhook"}
    return mapa.get(acao, acao or "Ler")


def explicar_resposta(
    r: Resposta,
    recurso: str = "",
    acao: str = "",
    endpoint: str = "",
    conector_id: str = "",
    chave_prefixo: str = "",
) -> ErroAmigavel:
    """Converte uma resposta HTTP da API REST em mensagem estruturada em pt-BR (sem ecoar corpo nem chave)."""
    corpo = _objeto_json(r.json)
    cod = str(corpo.get("codigo") or "").strip()
    msg_erp = str(corpo.get("mensagem") or "").strip()
    detalhes = _objeto_json(corpo.get("detalhes"))
    request_id = str(corpo.get("request_id") or _cabecalho(r, "X-Request-Id") or "").strip()

    if r.status == 403:
        if cod == "ESCOPO_INSUFICIENTE":
            escopo = str(detalhes.get("escopo_requerido") or "").strip()
            if not escopo and recurso and acao:
                escopo = f"{recurso}:{acao}"
            elif not escopo and recurso:
                escopo = recurso
            recurso_esc, acao_esc = (escopo.split(":", 1) + [""])[:2] if ":" in escopo else (recurso, acao)
            rot_rec = k.ROTULOS_RECURSOS_REST.get(recurso_esc, recurso_esc or "o recurso solicitado")
            rot_acao = _acao_rotulo_pt(acao_esc)
            conector_txt = conector_id or "configurado"
            if chave_prefixo:
                conector_txt = f"{conector_txt} ({chave_prefixo})"
            passos = (
                "1. Acesse Plataforma › Integração no Macuxi ERP.",
                f"2. Edite o conector {conector_txt}.",
                f"3. Marque a permissão {rot_acao} em {rot_rec} ({escopo or 'escopo exigido'}) e salve.",
                "4. Volte ao Simulador e repita a operação.",
            )
            mensagem = (
                f"Permissão bloqueada pelo Macuxi ERP (HTTP 403 · ESCOPO_INSUFICIENTE): "
                f"a chave não possui o escopo {escopo or 'requerido'}. "
                f"Habilite essa permissão em Plataforma › Integração no Macuxi ERP."
            )
            return ErroAmigavel(
                status=403, codigo=cod, mensagem=mensagem, endpoint=endpoint,
                escopo_requerido=escopo, recurso=recurso_esc or recurso,
                request_id=request_id, dica="habilite o escopo na chave em Plataforma › Integração",
                passos=passos,
            )
        if cod == "MODULO_INATIVO":
            mensagem = "Módulo sem licença ativa para a empresa (HTTP 403 · MODULO_INATIVO)."
            return ErroAmigavel(
                status=403, codigo=cod, mensagem=mensagem, endpoint=endpoint,
                recurso=recurso, request_id=request_id,
                dica="ative a licença do módulo da empresa no Macuxi ERP",
                passos=(
                    "1. Acesse Plataforma › Empresas no Macuxi ERP.",
                    "2. Verifique os módulos licenciados para a empresa ativa.",
                    "3. Ative a licença do módulo correspondente e tente novamente.",
                ),
            )
        if cod == "EMPRESA_INATIVA":
            mensagem = "Empresa suspensa ou inativa no Macuxi ERP (HTTP 403 · EMPRESA_INATIVA)."
            return ErroAmigavel(
                status=403, codigo=cod, mensagem=mensagem, endpoint=endpoint,
                recurso=recurso, request_id=request_id,
                dica="verifique a situação da empresa no Macuxi ERP",
                passos=(
                    "1. Acesse Plataforma › Empresas no Macuxi ERP.",
                    "2. Confirme que a situação da empresa está como ativa.",
                ),
            )
        dica = "empresa inativa, módulo sem licença ou chave sem permissão"
        mensagem = f"HTTP 403 {cod} {msg_erp}".strip() + f" — {dica}"
        return ErroAmigavel(
            status=403, codigo=cod or "ACESSO_NEGADO", mensagem=mensagem, endpoint=endpoint,
            recurso=recurso, request_id=request_id, dica=dica,
        )

    dicas = {
        400: "requisição inválida (verifique os campos obrigatórios ou o formato)",
        401: "chave ou código do conector errado (ou chave revogada)",
        404: "não encontrado",
        405: "operação não permitida neste recurso",
        409: "conflito de Idempotency-Key ou duplicidade no ERP",
        412: "pré-condição falhou (token expirado, já usado ou estado divergente)",
        413: "lote acima do limite de tamanho ou de 5.000 registros",
        422: "o ERP recusou por regra de negócio",
        429: "muitas tentativas: espere alguns minutos",
        500: "erro interno no Macuxi ERP",
        503: "a API do Macuxi ERP está indisponível no momento",
    }
    dica = dicas.get(r.status, "")
    if r.status == 429:
        retry = detalhes.get("retry_after_s") or _cabecalho(r, "Retry-After")
        if retry:
            dica = f"muitas tentativas: aguarde {retry}s antes de tentar novamente"
    base = f"HTTP {r.status} {cod} {msg_erp}".strip()
    if dica:
        base = f"{base} — {dica}"
    if request_id:
        base = f"{base} ({request_id})"
    return ErroAmigavel(
        status=r.status, codigo=cod, mensagem=base, endpoint=endpoint,
        recurso=recurso, request_id=request_id, dica=dica,
    )


def explicar(r: Resposta, recurso: str = "", acao: str = "", endpoint: str = "") -> str:
    """Texto curto para a tela a partir do código HTTP (sem ecoar corpo nem chave)."""
    erro = explicar_resposta(r, recurso=recurso, acao=acao, endpoint=endpoint)
    if r.status == 403 and erro.request_id and erro.request_id not in erro.mensagem:
        return f"{erro.mensagem} ({erro.request_id})"
    return erro.mensagem


def resumir_saude(r: Resposta, host: str = "") -> dict[str, object]:
    """Interpreta a saúde do servidor em texto acionável, sem jargão técnico nem eco de segredos."""
    dado = _objeto_json(r.json)
    versao = str(dado.get("versao") or "-")
    modo = str(dado.get("modo") or "")
    deps = _objeto_json(dado.get("dependencias"))
    banco = str(dado.get("banco") or deps.get("banco") or "")
    host_txt = f" ({host})" if host else ""

    if r.status == 200 and modo == "operacao" and banco == "ok":
        return {
            "nivel": "ok",
            "versao": versao,
            "modo": modo,
            "banco": banco,
            "host": host,
            "latencia_ms": r.latencia_ms,
            "resumo": f"Servidor online{host_txt} · {versao} ({r.latencia_ms} ms)",
        }
    if modo == "primeira_configuracao":
        return {
            "nivel": "aviso",
            "versao": versao,
            "modo": modo,
            "banco": banco or "pendente",
            "host": host,
            "latencia_ms": r.latencia_ms,
            "resumo": f"Servidor {versao} aguardando configuração inicial — abra o Macuxi ERP no navegador.",
        }
    if modo == "manutencao_banco" or (r.status in (200, 503) and banco and banco != "ok"):
        return {
            "nivel": "erro",
            "versao": versao,
            "modo": modo or "manutencao_banco",
            "banco": banco or "indisponível",
            "host": host,
            "latencia_ms": r.latencia_ms,
            "resumo": f"Banco indisponível no servidor ({versao}) — aguarde ou verifique o servidor.",
        }
    if r.status in (502, 503, 504, 530):
        return {
            "nivel": "erro",
            "versao": "-",
            "modo": "-",
            "banco": "-",
            "host": host,
            "latencia_ms": r.latencia_ms,
            "resumo": f"Servidor indisponível (HTTP {r.status}) — verifique o endereço do ERP na aba Empresa.",
        }
    return {
        "nivel": "erro",
        "versao": versao,
        "modo": modo or "-",
        "banco": banco or "-",
        "host": host,
        "latencia_ms": r.latencia_ms,
        "resumo": f"Resposta inesperada do servidor (HTTP {r.status}).",
    }


class ClienteApi:
    """Cliente HTTP unificado para API REST `/v1` (padrão) e modo legado `/v1/entrada`."""

    def __init__(
        self,
        base_url: str,
        conector_id: str,
        chave: str,
        modo_api: str = config.MODO_REST_V1,
        tempo_limite: int = 120,
    ):
        self.base_url = base_url.rstrip("/")
        self.modo_api = modo_api if modo_api in config.MODOS_API else config.MODO_REST_V1
        self.prefixo = k.PREFIXO_LEGADO if self.modo_api == config.MODO_ENTRADA_LEGADO else k.PREFIXO_REST
        self.base = self.base_url + self.prefixo
        self.conector_id = conector_id
        self.chave = chave
        self.tempo_limite = tempo_limite
        # Inclui modo_api para isolar pendências entre API REST (/v1) e legado (/v1/entrada).
        self.destino = config.destino_api(self.base_url, conector_id, self.modo_api)

    def _exigir_rest(self, operacao: str) -> None:
        if self.modo_api != config.MODO_REST_V1:
            raise ErroModoApi(
                f"{operacao} requer o modo API REST (/v1). Ative 'API REST (/v1)' na aba Empresa."
            )

    def _interpretar_resposta(
        self,
        status: int,
        bruto_bytes: bytes,
        cab_resp: dict[str, str],
        latencia_ms: int,
    ) -> Resposta:
        ct = ""
        for chave_h, val_h in cab_resp.items():
            if chave_h.lower() == "content-type":
                ct = str(val_h).split(";", 1)[0].strip().lower()
                break
        if "pdf" in ct or "octet-stream" in ct:
            return Resposta(status, None, cab_resp, texto="", conteudo_bytes=bruto_bytes, content_type=ct, latencia_ms=latencia_ms)
        texto = bruto_bytes.decode("utf-8", errors="replace").strip() if bruto_bytes else ""
        if "xml" in ct:
            return Resposta(status, None, cab_resp, texto=texto, conteudo_bytes=bruto_bytes, content_type=ct, latencia_ms=latencia_ms)
        if not texto:
            return Resposta(status, None, cab_resp, texto="", conteudo_bytes=bruto_bytes, content_type=ct, latencia_ms=latencia_ms)
        try:
            dado_json = json.loads(texto)
            return Resposta(status, dado_json, cab_resp, texto=texto, conteudo_bytes=bruto_bytes, content_type=ct or "application/json", latencia_ms=latencia_ms)
        except ValueError:
            return Resposta(status, None, cab_resp, texto=texto, conteudo_bytes=bruto_bytes, content_type=ct, latencia_ms=latencia_ms)

    def _conferir_limites_produto(self, caminho: str, corpo: dict) -> None:
        """ERP antigo aceita dados maiores que os que grava. Nunca reutilize a prova após uma atualização."""
        rota = caminho.partition("?")[0].rstrip("/")
        if rota in ("/produtos/lotes", "/lotes"):
            if rota == "/lotes" and corpo.get("entidade") != "produto":
                return
            registros = corpo.get("registros")
            if not isinstance(registros, list):
                return
        elif rota == "/produtos" or rota.startswith("/produtos/"):
            registros = [corpo]
        else:
            return

        tamanho = quantidade = 0
        exige_consulta = False
        for item in registros:
            if not isinstance(item, dict):
                continue
            refs, texto = item.get("referencias"), item.get("aplicacao")
            if isinstance(refs, list):
                quantidade = max(quantidade, len(refs))
            if isinstance(texto, str):
                tamanho = max(tamanho, len(texto))
                # O ERP anterior contava unidades UTF-16 e podia dividir um caractere.
                if len(texto) > 1000 and len(texto.encode("utf-16-le")) > 4000:
                    exige_consulta = True
        if not exige_consulta and quantidade <= 3:
            return

        try:
            resposta = self._consultar_publico("/v1/openapi.json")
            limites = _objeto_json(resposta.json)["components"]["schemas"]["ProdutoEntrada"]["x-macuxi-limites-catalogo"]
            if resposta.status == 200 and all(
                type(limites[campo]) is int and limites[campo] >= minimo
                for campo, minimo in (("aplicacao", tamanho), ("referencias", quantidade))
            ):
                return
        except (ErroRede, http.client.HTTPException, OSError, KeyError, TypeError):
            pass
        raise ErroLimiteCatalogo(
            "Envio interrompido para evitar perda de dados. Não foi possível confirmar se o ERP "
            "preserva todas as referências e aplicações. Confira a conexão e a versão do ERP."
        )

    def _chamar(
        self,
        metodo: str,
        caminho: str,
        corpo: dict | None = None,
        idem: str | None = None,
        cabecalhos_extras: dict[str, str] | None = None,
    ) -> Resposta:
        dados = json.dumps(corpo, ensure_ascii=False).encode("utf-8") if corpo is not None else None
        cab = {
            "X-Macuxi-Conector-Id": self.conector_id,
            "User-Agent": f"macuxifdv-simulador/{VERSAO_SIMULADOR}",
        }
        if dados is not None:
            cab["Content-Type"] = "application/json"
        if self.chave:
            cab["Authorization"] = f"Bearer {self.chave}"
        if idem:
            cab["Idempotency-Key"] = idem
        if cabecalhos_extras:
            cab.update(cabecalhos_extras)
        for tentativa in range(1, 5):
            if metodo in ("POST", "PUT", "PATCH") and isinstance(corpo, dict):
                self._conferir_limites_produto(caminho, corpo)
            inicio = time.monotonic()
            req = urllib.request.Request(self.base + caminho, data=dados, headers=cab, method=metodo)
            try:
                with urllib.request.urlopen(req, timeout=self.tempo_limite) as r:
                    bruto_bytes = r.read()
                    cab_resp = dict(r.headers.items()) if getattr(r, "headers", None) else {}
                    lat_ms = max(0, int(round((time.monotonic() - inicio) * 1000)))
                    return self._interpretar_resposta(r.status, bruto_bytes, cab_resp, lat_ms)
            except urllib.error.HTTPError as e:
                cab_resp = dict(e.headers.items()) if getattr(e, "headers", None) else {}
                bruto_bytes = e.read()
                lat_ms = max(0, int(round((time.monotonic() - inicio) * 1000)))
                return self._interpretar_resposta(e.code, bruto_bytes, cab_resp, lat_ms)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if tentativa == 4:
                    raise ErroRede(f"sem conexão com o ERP ({type(e).__name__}: {getattr(e, 'reason', e)})") from None
                time.sleep(2 ** tentativa)
        raise ErroRede("sem conexão com o ERP")

    # --------------------------------------------------------------------------------------------- Fluxo 1: Lotes
    def consultar_saude(self) -> Resposta:
        """Consulta GET <base_url>/v1/saude sem enviar credenciais para diagnosticar VM, modo, banco e SMTP."""
        return self._consultar_publico("/v1/saude")

    def _consultar_publico(self, caminho: str) -> Resposta:
        url = self.base_url + caminho
        cab = {"User-Agent": f"macuxifdv-simulador/{VERSAO_SIMULADOR}", "Accept": "application/json",
               "Cache-Control": "no-cache"}
        inicio = time.monotonic()
        req = urllib.request.Request(url, headers=cab, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=min(self.tempo_limite, 20)) as r:
                bruto_bytes = r.read()
                cab_resp = dict(r.headers.items()) if getattr(r, "headers", None) else {}
                lat_ms = max(0, int(round((time.monotonic() - inicio) * 1000)))
                return self._interpretar_resposta(r.status, bruto_bytes, cab_resp, lat_ms)
        except urllib.error.HTTPError as e:
            cab_resp = dict(e.headers.items()) if getattr(e, "headers", None) else {}
            bruto_bytes = e.read()
            lat_ms = max(0, int(round((time.monotonic() - inicio) * 1000)))
            return self._interpretar_resposta(e.code, bruto_bytes, cab_resp, lat_ms)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            raise ErroRede("Sem conexão com o servidor — verifique a internet e o endereço do ERP.") from None

    def sinal(self) -> Resposta:
        return self._chamar(
            "POST",
            "/sinal",
            {
                "versao_contrato": k.VERSAO_CONTRATO,
                "conector_id": self.conector_id,
                "versao_conector": VERSAO_SIMULADOR,
                "em": k.agora_utc(),
                "fila": [],
                "entidades": [],
            },
        )

    def cursor(self, cadastro: str) -> Resposta:
        if self.modo_api == config.MODO_ENTRADA_LEGADO:
            return self._chamar("GET", f"/cursores/{cadastro}")
        return self._chamar("GET", f"/cursores/{k.recurso_cursor(cadastro)}")

    def enviar_lote(self, cadastro: str, corpo: dict, idem: str) -> Resposta:
        if self.modo_api == config.MODO_ENTRADA_LEGADO:
            return self._chamar("POST", "/lotes", corpo, idem)
        recurso = k.recurso_rest(cadastro)
        return self._chamar("POST", f"/{recurso}/lotes", corpo, idem)

    def enviar(self, corpo: dict, idem: str) -> Resposta:
        """Compatível com o fluxo antigo: encaminha ao endpoint de lote do modo ativo."""
        entidade = str(corpo.get("entidade") or "")
        if self.modo_api == config.MODO_ENTRADA_LEGADO or not entidade:
            return self._chamar("POST", "/lotes", corpo, idem)
        return self.enviar_lote(entidade, corpo, idem)

    def lote(self, lote_id: str, limite_erros: int = 100) -> Resposta:
        return self._chamar("GET", f"/lotes/{lote_id}?limite_erros={limite_erros}")

    def confirmar_inativacao(self, lote_id: str, token_confirmacao: str, idem: str | None = None) -> Resposta:
        self._exigir_rest("Confirmação de inativação (trava 30%)")
        chave_idem = idem or f"sim-confirmar-{lote_id[:20]}-{uuid4().hex[:12]}"
        return self._chamar(
            "POST",
            f"/lotes/{lote_id}/confirmar-inativacao",
            {},
            idem=chave_idem,
            cabecalhos_extras={"X-Macuxi-Confirmar-Inativacao": token_confirmacao.strip()},
        )

    # --------------------------------------------------------------------------------------------- Fluxo 2: Unitário
    def _bloquear_escrita_fiscal(self, cadastro: str) -> None:
        if cadastro in ("notas-fiscais", "notas_fiscais_erp"):
            raise ValueError("Notas fiscais são estritamente somente leitura pela RN-INF-19 (escrita proibida).")

    def criar_unitario(
        self,
        cadastro: str,
        payload: dict,
        idem: str | None = None,
    ) -> Resposta:
        self._exigir_rest("Criação unitária (POST)")
        self._bloquear_escrita_fiscal(cadastro)
        caminho = k.caminho_unitario(cadastro, None)
        recurso = k.recurso_rest(cadastro)
        chave_idem = idem or f"sim-post-{recurso}-{uuid4().hex}"
        return self._chamar("POST", caminho, payload, idem=chave_idem)

    def consultar_saldo(self, filial_id: str, produto_id: str) -> Resposta:
        self._exigir_rest("Consulta do saldo de estoque (GET)")
        parametros = urllib.parse.urlencode({
            "filial_id": filial_id, "produto_id": produto_id, "incluir_inativos": "true", "limite": 2,
        })
        return self._chamar("GET", "/estoque?" + parametros)

    def atualizar_saldo(self, saldo_id: UUID, payload: dict) -> Resposta:
        self._exigir_rest("Atualização do saldo de estoque (PATCH)")
        return self._chamar("PATCH", f"/estoque/{saldo_id}", payload)

    def atualizar_parcial(
        self,
        cadastro: str,
        external_id: str,
        payload: dict,
    ) -> Resposta:
        self._exigir_rest("Atualização parcial (PATCH)")
        self._bloquear_escrita_fiscal(cadastro)
        caminho = k.caminho_unitario(cadastro, external_id)
        return self._chamar("PATCH", caminho, payload)

    def upsert_unitario(
        self,
        cadastro: str,
        external_id: str,
        payload: dict,
    ) -> Resposta:
        self._exigir_rest("Upsert unitário (PUT)")
        self._bloquear_escrita_fiscal(cadastro)
        caminho = k.caminho_unitario(cadastro, external_id)
        return self._chamar("PUT", caminho, payload)

    def inativar_unitario(
        self,
        cadastro: str,
        external_id: str,
    ) -> Resposta:
        self._exigir_rest("Inativação lógica (DELETE)")
        self._bloquear_escrita_fiscal(cadastro)
        caminho = k.caminho_unitario(cadastro, external_id)
        return self._chamar("DELETE", caminho)

    def atualizar_status_pedido(self, pedido_id: str, payload: dict, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Atualização de pedido (PATCH)")
        seg = k.url_external_id(pedido_id) if usar_ext else pedido_id.strip()
        return self._chamar("PATCH", f"/pedidos/{seg}", payload)

    def cancelar_pedido(
        self,
        pedido_id: str,
        motivo: str,
        idem: str | None = None,
        usar_ext: bool = False,
    ) -> Resposta:
        self._exigir_rest("Cancelamento de pedido (POST /cancelar)")
        seg = k.url_external_id(pedido_id) if usar_ext else pedido_id.strip()
        chave_idem = idem or f"sim-cancelar-pedido-{uuid4().hex}"
        return self._chamar("POST", f"/pedidos/{seg}/cancelar", {"motivo": motivo}, idem=chave_idem)

    # --------------------------------------------------------------------------------------------- Cobertura completa REST
    def openapi(self) -> Resposta:
        self._exigir_rest("Especificação OpenAPI (GET /v1/openapi.json)")
        return self._chamar("GET", "/openapi.json")

    def obter_unitario(
        self,
        cadastro: str,
        identificador: str,
        usar_ext: bool = True,
    ) -> Resposta:
        self._exigir_rest("Consulta unitária (GET)")
        rec = k.recurso_rest(cadastro)
        seg = k.url_external_id(identificador) if usar_ext else identificador.strip()
        return self._chamar("GET", f"/{rec}/{seg}")

    def criar_pedido(self, payload: dict, idem: str | None = None) -> Resposta:
        self._exigir_rest("Criação de pedido (POST /v1/pedidos)")
        chave_idem = idem or f"sim-post-pedidos-{uuid4().hex}"
        return self._chamar("POST", "/pedidos", payload, idem=chave_idem)

    def obter_pedido(self, pedido_id: str, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Consulta de pedido (GET /v1/pedidos/{id})")
        seg = k.url_external_id(pedido_id) if usar_ext else pedido_id.strip()
        return self._chamar("GET", f"/pedidos/{seg}")

    def inativar_pedido(self, pedido_id: str, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Inativação lógica de pedido (DELETE /v1/pedidos/{id})")
        seg = k.url_external_id(pedido_id) if usar_ext else pedido_id.strip()
        return self._chamar("DELETE", f"/pedidos/{seg}")

    def obter_retorno_pedido(self, pedido_id: str, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Retorno operacional e de faturamento do pedido (GET /v1/pedidos/{id}/retorno)")
        seg = k.url_external_id(pedido_id) if usar_ext else pedido_id.strip()
        return self._chamar("GET", f"/pedidos/{seg}/retorno")

    def registrar_retorno_pedido(
        self,
        pedido_id: str,
        payload: dict,
        idem: str | None = None,
        usar_ext: bool = False,
    ) -> Resposta:
        self._exigir_rest("Retorno operacional do pedido (POST /v1/pedidos/{id}/retorno)")
        seg = k.url_external_id(pedido_id) if usar_ext else pedido_id.strip()
        return self._chamar("POST", f"/pedidos/{seg}/retorno", payload, idem=idem)

    def simular_impostos_pedido(self, payload: dict) -> Resposta:
        self._exigir_rest("Simulação de impostos do pedido (POST /v1/pedidos/simular-impostos)")
        return self._chamar("POST", "/pedidos/simular-impostos", payload)

    def criar_pre_cadastro(self, payload: dict, idem: str | None = None) -> Resposta:
        self._exigir_rest("Criação de pré-cadastro (POST /v1/pre-cadastros)")
        chave_idem = idem or f"sim-post-pre-cadastros-{uuid4().hex}"
        return self._chamar("POST", "/pre-cadastros", payload, idem=chave_idem)

    def obter_pre_cadastro(self, pre_id: str, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Consulta de pré-cadastro (GET /v1/pre-cadastros/{id})")
        seg = k.url_external_id(pre_id) if usar_ext else pre_id.strip()
        return self._chamar("GET", f"/pre-cadastros/{seg}")

    def atualizar_pre_cadastro(self, pre_id: str, payload: dict, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Atualização parcial de pré-cadastro (PATCH /v1/pre-cadastros/{id})")
        seg = k.url_external_id(pre_id) if usar_ext else pre_id.strip()
        return self._chamar("PATCH", f"/pre-cadastros/{seg}", payload)

    def inativar_pre_cadastro(self, pre_id: str, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Inativação lógica de pré-cadastro (DELETE /v1/pre-cadastros/{id})")
        seg = k.url_external_id(pre_id) if usar_ext else pre_id.strip()
        return self._chamar("DELETE", f"/pre-cadastros/{seg}")

    def listar_notas_fiscais(
        self,
        alterado_desde: str | None = None,
        cursor: str | None = None,
        incluir_inativos: bool = True,
        limite: int = 500,
        incluir_itens: bool | None = None,
        dias: int | None = None,
        emitida_desde: str | None = None,
    ) -> Resposta:
        return self.listar_delta(
            "notas-fiscais",
            alterado_desde=alterado_desde,
            cursor=cursor,
            incluir_inativos=incluir_inativos,
            limite=limite,
            incluir_itens=incluir_itens,
            dias=dias,
            emitida_desde=emitida_desde,
        )

    def obter_nota_fiscal(self, nota_id: str, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Consulta de nota fiscal (GET /v1/notas-fiscais/{id})")
        seg = k.url_external_id(nota_id) if usar_ext else nota_id.strip()
        return self._chamar("GET", f"/notas-fiscais/{seg}")

    def listar_eventos_nota_fiscal(self, nota_id: str, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Eventos fiscais da NF-e (GET /v1/notas-fiscais/{id}/eventos)")
        seg = k.url_external_id(nota_id) if usar_ext else nota_id.strip()
        return self._chamar("GET", f"/notas-fiscais/{seg}/eventos")

    def baixar_xml_nota_fiscal(self, nota_id: str, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Download XML NF-e (GET /v1/notas-fiscais/{id}/xml)")
        seg = k.url_external_id(nota_id) if usar_ext else nota_id.strip()
        return self._chamar("GET", f"/notas-fiscais/{seg}/xml", cabecalhos_extras={"Accept": "application/xml"})

    def baixar_danfe_nota_fiscal(self, nota_id: str, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Download DANFE PDF (GET /v1/notas-fiscais/{id}/danfe)")
        seg = k.url_external_id(nota_id) if usar_ext else nota_id.strip()
        return self._chamar("GET", f"/notas-fiscais/{seg}/danfe", cabecalhos_extras={"Accept": "application/pdf"})

    def criar_titulo(self, payload: dict, idem: str | None = None) -> Resposta:
        self._exigir_rest("Criação/upsert de título (POST /v1/titulos)")
        chave_idem = idem or f"sim-post-titulos-{uuid4().hex}"
        return self._chamar("POST", "/titulos", payload, idem=chave_idem)

    def obter_titulo(self, titulo_id: str, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Consulta de título (GET /v1/titulos/{id})")
        seg = k.url_external_id(titulo_id) if usar_ext else titulo_id.strip()
        return self._chamar("GET", f"/titulos/{seg}")

    def atualizar_titulo(self, titulo_id: str, payload: dict, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Atualização parcial de título (PATCH /v1/titulos/{id})")
        seg = k.url_external_id(titulo_id) if usar_ext else titulo_id.strip()
        return self._chamar("PATCH", f"/titulos/{seg}", payload)

    def inativar_titulo(self, titulo_id: str, usar_ext: bool = False) -> Resposta:
        self._exigir_rest("Cancelamento lógico de título (DELETE /v1/titulos/{id})")
        seg = k.url_external_id(titulo_id) if usar_ext else titulo_id.strip()
        return self._chamar("DELETE", f"/titulos/{seg}")

    def registrar_baixa_titulo(
        self,
        titulo_id: str,
        payload: dict,
        idem: str | None = None,
        usar_ext: bool = False,
    ) -> Resposta:
        self._exigir_rest("Baixa externa de título (POST /v1/titulos/{id}/baixas)")
        seg = k.url_external_id(titulo_id) if usar_ext else titulo_id.strip()
        chave_idem = idem or f"sim-baixa-titulo-{uuid4().hex}"
        return self._chamar("POST", f"/titulos/{seg}/baixas", payload, idem=chave_idem)

    # --------------------------------------------------------------------------------------------- Fluxo 3: Mão dupla
    def listar_delta(
        self,
        recurso: str,
        alterado_desde: str | None = None,
        cursor: str | None = None,
        incluir_inativos: bool = True,
        limite: int = 500,
        incluir_itens: bool | None = None,
        dias: int | None = None,
        emitida_desde: str | None = None,
    ) -> Resposta:
        self._exigir_rest("Recebimento delta (GET)")
        params: list[tuple[str, str]] = [
            ("incluir_inativos", "true" if incluir_inativos else "false"),
            ("limite", str(max(1, min(500, int(limite))))),
        ]
        if alterado_desde:
            params.append(("alterado_desde", alterado_desde))
        if cursor:
            params.append(("cursor", cursor))
        if emitida_desde:
            params.append(("emitida_desde", str(emitida_desde).strip()))
        if dias is not None:
            dias_int = int(dias)
            if not (1 <= dias_int <= 3650):
                raise ValueError("dias deve estar entre 1 e 3650")
            params.append(("dias", str(dias_int)))
        if incluir_itens is not None:
            params.append(("incluir_itens", "true" if incluir_itens else "false"))
        qs = urllib.parse.urlencode(params)
        return self._chamar("GET", f"/{recurso}?{qs}")

    # --------------------------------------------------------------------------------------------- Diagnóstico
    def testar_permissoes(self) -> dict:
        """Valida sinal de vida e sonda permissões de leitura nos 8 cadastros + 4 recursos de retorno."""
        r_sinal = self.sinal()
        if self.modo_api != config.MODO_REST_V1 or r_sinal.status != 200:
            erro_sinal = None if r_sinal.status == 200 else explicar_resposta(
                r_sinal, endpoint=f"POST {self.prefixo}/sinal",
                conector_id=self.conector_id, chave_prefixo=config.prefixo(self.chave),
            )
            return {
                "sinal": r_sinal,
                "sinal_ok": r_sinal.status == 200,
                "modo_api": self.modo_api,
                "permissoes": [],
                "erros_403": [erro_sinal] if erro_sinal and erro_sinal.status == 403 else [],
                "erro_sinal": erro_sinal,
            }

        recursos = list(k.RECURSOS_CADASTROS_REST) + list(k.RECURSOS_RETORNO_ERP.keys())
        permissoes: list[dict] = []
        erros_403: list[ErroAmigavel] = []
        for recurso in recursos:
            endpoint = f"GET /v1/{recurso}"
            r = self._chamar("GET", f"/{recurso}?limite=1")
            tipo = "Cadastro" if recurso in k.RECURSOS_CADASTROS_REST else "Retorno ERP"
            if r.status == 200:
                permissoes.append({
                    "recurso": recurso,
                    "endpoint": f"/v1/{recurso}",
                    "tipo": tipo,
                    "status_http": 200,
                    "liberado": True,
                    "codigo": "",
                    "escopo_faltante": "",
                    "situacao": "200 OK · Liberado",
                    "erro": None,
                })
            else:
                erro = explicar_resposta(
                    r, recurso=recurso, acao="ler", endpoint=endpoint,
                    conector_id=self.conector_id, chave_prefixo=config.prefixo(self.chave),
                )
                if r.status == 403:
                    erros_403.append(erro)
                    if erro.codigo == "ESCOPO_INSUFICIENTE" and erro.escopo_requerido:
                        situacao = f"403 · Falta {erro.escopo_requerido}"
                    elif erro.codigo == "MODULO_INATIVO":
                        situacao = "403 · Módulo sem licença"
                    elif erro.codigo == "EMPRESA_INATIVA":
                        situacao = "403 · Empresa inativa"
                    else:
                        situacao = "403 · Sem permissão"
                else:
                    situacao = f"HTTP {r.status} · {erro.codigo or 'Falha'}"
                permissoes.append({
                    "recurso": recurso,
                    "endpoint": f"/v1/{recurso}",
                    "tipo": tipo,
                    "status_http": r.status,
                    "liberado": False,
                    "codigo": erro.codigo,
                    "escopo_faltante": erro.escopo_requerido,
                    "situacao": situacao,
                    "erro": erro,
                })

        return {
            "sinal": r_sinal,
            "sinal_ok": True,
            "modo_api": self.modo_api,
            "permissoes": permissoes,
            "erros_403": erros_403,
            "erro_sinal": None,
        }

    def consultar_empresa_conectada(self) -> dict:
        """Autentica a chave via POST /v1/sinal e extrai os dados da empresa (do /sinal ou GET /v1/filiais)."""
        r_sinal = self.sinal()
        if r_sinal.status != 200:
            erro = explicar_resposta(
                r_sinal,
                endpoint=f"POST {self.prefixo}/sinal",
                conector_id=self.conector_id,
                chave_prefixo=config.prefixo(self.chave),
            )
            return {
                "ok": False,
                "sinal": r_sinal,
                "empresa": None,
                "filiais_erp": 0,
                "erro": erro,
            }

        corpo_sinal = _objeto_json(r_sinal.json)
        emp_sinal = _objeto_json(corpo_sinal.get("empresa"))

        filiais_itens: list[dict] = []
        if self.modo_api == config.MODO_REST_V1:
            r_fil = self._chamar("GET", "/filiais?limite=20&incluir_inativos=false")
            if r_fil.status == 200 and isinstance(r_fil.json, dict):
                bruto_itens = r_fil.json.get("itens")
                if isinstance(bruto_itens, list):
                    filiais_itens = [f for f in bruto_itens if isinstance(f, dict)]

        ativas = [f for f in filiais_itens if f.get("ativo") is not False and f.get("deleted_at") is None]
        matriz = (
            next((f for f in ativas if f.get("padrao") is True), None)
            or next((f for f in ativas if f.get("emissora") is True), None)
            or (ativas[0] if ativas else None)
            or (filiais_itens[0] if filiais_itens else {})
        )

        razao = str(emp_sinal.get("razao_social") or matriz.get("razao_social") or matriz.get("nome") or "").strip()
        fantasia = str(emp_sinal.get("nome_fantasia") or matriz.get("nome_fantasia") or matriz.get("nome") or razao).strip()
        cnpj = str(emp_sinal.get("cnpj") or matriz.get("cnpj") or "").strip()
        cidade = str(emp_sinal.get("cidade") or emp_sinal.get("municipio") or matriz.get("cidade") or "").strip()
        uf = str(emp_sinal.get("uf") or matriz.get("uf") or "").strip().upper()
        sub = str(emp_sinal.get("subdominio") or emp_sinal.get("slug_subdominio") or "").strip()
        if not sub and (fantasia or razao):
            sub = config.normalizar_subdominio(fantasia or razao)

        empresa_info = {
            "razao_social": razao,
            "nome_fantasia": fantasia,
            "cnpj": cnpj,
            "cidade": cidade,
            "uf": uf,
            "subdominio_empresa": sub,
            "filiais_erp": len(ativas) if ativas else len(filiais_itens),
        }
        return {
            "ok": True,
            "sinal": r_sinal,
            "empresa": empresa_info,
            "filiais_erp": empresa_info["filiais_erp"],
            "erro": None,
        }


# Alias retrocompatível com o código e testes anteriores
ClienteEntrada = ClienteApi


def _foto_estoque(grupo: list[dict]) -> dict:
    """Um saldo por filial e produto. O último depósito define o cursor, inclusive no saldo zero."""
    depositos = []
    for linha in grupo:
        reg, erros = k.para_registro("estoque", linha)
        if erros or not isfinite(reg["saldo"]):
            raise ValueError("Depósito com formato ou saldo inválido.")
        depositos.append(reg)
    if not depositos:
        raise ValueError("Depósito não encontrado no banco local.")
    saldo = float(sum(Decimal(str(d["saldo"])) for d in depositos if d["ativo"]))
    if not isfinite(saldo):
        raise ValueError("Saldo total inválido.")
    return {**depositos[-1], "saldo": saldo, "ativo": True}


@dataclass
class OperadorUnitario:
    """Executa operações unitárias REST (POST/PATCH/PUT/DELETE) com validação e registro no Histórico."""
    banco: Banco
    cliente: ClienteApi
    ao_erro_403: Callable[[ErroAmigavel], None] | None = None

    def _registrar_resultado(
        self,
        cadastro: str,
        operacao: str,
        endpoint: str,
        r: Resposta,
        sucesso_statuses: tuple[int, ...],
        status_ok: str,
        acao_escopo: str = "escrever",
        novas: int = 0,
        atualizadas: int = 0,
    ) -> tuple[bool, Resposta, ErroAmigavel | None]:
        corpo = _objeto_json(r.json)
        recurso = k.recurso_rest(cadastro) if cadastro in k.RECURSO_REST or cadastro in k.ROTULOS_RECURSOS_REST else cadastro
        if r.status in sucesso_statuses:
            ref_id = str(corpo.get("id") or corpo.get("external_id") or "")
            self.banco.registrar_operacao_rest(
                cadastro=cadastro,
                operacao=operacao,
                recurso_rest=endpoint,
                status=status_ok,
                http_status=r.status,
                lote_id=ref_id,
                recebidas=1,
                novas=novas,
                atualizadas=atualizadas,
                com_erro=0,
            )
            return True, r, None

        erro = explicar_resposta(
            r, recurso=recurso, acao=acao_escopo, endpoint=endpoint,
            conector_id=self.cliente.conector_id, chave_prefixo=config.prefixo(self.cliente.chave),
        )
        if r.status == 403 and self.ao_erro_403:
            self.ao_erro_403(erro)
        self.banco.registrar_operacao_rest(
            cadastro=cadastro,
            operacao=operacao,
            recurso_rest=endpoint,
            status=(erro.codigo or f"http_{r.status}").lower(),
            http_status=r.status,
            lote_id=erro.request_id,
            recebidas=1,
            com_erro=1,
            detalhe=erro.mensagem,
        )
        return False, r, erro

    def _enviar_saldo(self, external_id: str) -> tuple[bool, Resposta, ErroAmigavel | None]:
        """A carga identifica o saldo pelo par, não pelo external_id de um dos depósitos."""
        grupo = self.banco.grupo_do_deposito(external_id)
        foto = _foto_estoque(grupo)
        ids = {}
        for cad in ("filial", "produto"):
            chave = foto[f"{cad}_external_id"]
            r = self.cliente.obter_unitario(cad, chave)
            if r.status != 200:
                return self._registrar_resultado("estoque", "unitario_get",
                    f"GET /v1{k.caminho_unitario(cad, chave)}", r, (), "", acao_escopo="ler")
            ids[f"{cad}_id"] = str(UUID(str((r.json or {}).get("id"))))
        r = self.cliente.consultar_saldo(**ids)
        if r.status != 200:
            return self._registrar_resultado("estoque", "unitario_get", "GET /v1/estoque", r, (), "", acao_escopo="ler")
        itens = (r.json or {}).get("itens")
        if not isinstance(itens, list) or len(itens) > 1 or (r.json or {}).get("tem_mais"):
            raise ValueError("A consulta de estoque não identificou um saldo único.")
        payload, erros = k.para_payload_unitario("estoque", next(l for l in grupo if l["external_id"] == external_id))
        if erros:
            raise ValueError("Depósito com formato inválido.")
        payload.update(ativo=True, saldo=foto["saldo"])
        par = par_estoque(foto)
        destino = self.cliente.destino
        vinculo = self.banco.vinculos_estoque(destino).get(par)
        if not itens:
            payload["external_id"] = vinculo or min(l["external_id"].strip() for l in grupo)
            r = self.cliente.criar_unitario("estoque", payload)
            if r.status in (200, 201):
                self.banco.confirmar_saldos(destino, {par: payload["external_id"]})
            return self._registrar_resultado("estoque", "unitario_post", "POST /v1/estoque", r, (200, 201), "criado", novas=1)
        item = itens[0]
        if not isinstance(item, dict) or any(item.get(k_id) != valor for k_id, valor in ids.items()):
            raise ValueError("Saldo de estoque não corresponde à filial e ao produto.")
        saldo_id = UUID(str(item.get("id")))
        if item.get("external_id"):
            codigos = {l["external_id"].strip() for l in grupo}
            if item["external_id"] != vinculo and item["external_id"] not in codigos:
                raise ValueError("O código deste saldo no ERP pertence a outra origem. Confira antes de enviar.")
            self.banco.confirmar_saldos(destino, {par: item["external_id"]})
        campos = ("saldo", "ativo", "previsao_chegada_em", "oc_numero", "oc_quantidade_escala4")
        r = self.cliente.atualizar_saldo(saldo_id, {c: payload[c] for c in campos if c in payload})
        return self._registrar_resultado("estoque", "unitario_patch", f"PATCH /v1/estoque/{saldo_id}",
                                         r, (200,), "atualizado", atualizadas=1)

    def criar(
        self,
        cadastro: str,
        linha: dict[str, str],
    ) -> tuple[bool, Resposta | None, ErroAmigavel | None, list[str]]:
        self.banco.exigir_formato_atual()
        if cadastro == "estoque":
            return (*self._enviar_saldo(linha["external_id"]), [])
        payload, erros = k.para_payload_unitario(cadastro, linha)
        if erros:
            return False, None, None, erros
        endpoint = f"POST /v1{k.caminho_unitario(cadastro, None)}"
        r = self.cliente.criar_unitario(cadastro, payload)
        ok, resp, err = self._registrar_resultado(cadastro, "unitario_post", endpoint, r, (200, 201), "criado", novas=1)
        return ok, resp, err, []

    def atualizar_parcial(
        self,
        cadastro: str,
        external_id: str,
        linha: dict[str, str],
        campos_alterados: set[str] | list[str] | tuple[str, ...],
    ) -> tuple[bool, Resposta | None, ErroAmigavel | None, list[str]]:
        self.banco.exigir_formato_atual()
        if cadastro == "estoque":
            return (*self._enviar_saldo(external_id), [])
        payload, erros = k.para_payload_unitario(cadastro, linha, campos_alterados=campos_alterados)
        if erros:
            return False, None, None, erros
        endpoint = f"PATCH /v1{k.caminho_unitario(cadastro, external_id)}"
        r = self.cliente.atualizar_parcial(cadastro, external_id, payload)
        ok, resp, err = self._registrar_resultado(cadastro, "unitario_patch", endpoint, r, (200,), "atualizado", atualizadas=1)
        return ok, resp, err, []

    def upsert(
        self,
        cadastro: str,
        linha: dict[str, str],
    ) -> tuple[bool, Resposta | None, ErroAmigavel | None, list[str]]:
        self.banco.exigir_formato_atual()
        if cadastro == "estoque":
            return (*self._enviar_saldo(linha["external_id"]), [])
        payload, erros = k.para_payload_unitario(cadastro, linha)
        if erros:
            return False, None, None, erros
        external_id = (linha.get("external_id") or "").strip()
        endpoint = f"PUT /v1{k.caminho_unitario(cadastro, external_id)}"
        r = self.cliente.upsert_unitario(cadastro, external_id, payload)
        status_ok = "criado" if r.status == 201 else "atualizado"
        ok, resp, err = self._registrar_resultado(
            cadastro, "unitario_put", endpoint, r, (200, 201), status_ok,
            novas=1 if r.status == 201 else 0, atualizadas=0 if r.status == 201 else 1,
        )
        return ok, resp, err, []

    def inativar(
        self,
        cadastro: str,
        external_id: str,
    ) -> tuple[bool, Resposta, ErroAmigavel | None]:
        self.banco.exigir_formato_atual()
        if cadastro == "estoque":
            return self._enviar_saldo(external_id)
        endpoint = f"DELETE /v1{k.caminho_unitario(cadastro, external_id)}"
        r = self.cliente.inativar_unitario(cadastro, external_id)
        return self._registrar_resultado(cadastro, "unitario_delete", endpoint, r, (200, 204), "inativado (lógico)", atualizadas=1)

    def cancelar_pedido(
        self,
        pedido_id: str,
        motivo: str,
        usar_ext: bool = False,
    ) -> tuple[bool, Resposta, ErroAmigavel | None]:
        seg = k.url_external_id(pedido_id) if usar_ext else pedido_id.strip()
        endpoint = f"POST /v1/pedidos/{seg}/cancelar"
        r = self.cliente.cancelar_pedido(pedido_id, motivo, usar_ext=usar_ext)
        return self._registrar_resultado("pedidos", "unitario_post", endpoint, r, (200, 201), "cancelado", atualizadas=1)


@dataclass
class Sincronizador:
    """Envia o delta (ou carga completa com trava 30%) de cada cadastro, em ordem de dependência."""
    banco: Banco
    cliente: ClienteApi
    aviso: Callable[[str], None] = print
    ao_erro_403: Callable[[ErroAmigavel], None] | None = None
    ao_progresso: Callable[[dict], None] | None = None
    parar_acima_de: float = 0.10  # fração de linhas com erro que para o cadastro (e os que dependem dele)
    espera_lote_s: float = 3.0
    tempo_max_lote_s: float = 1200.0
    cancelado: bool = field(default=False)

    def _emitir_progresso(self, dados: dict) -> None:
        if self.ao_progresso:
            try:
                self.ao_progresso(dados)
            except Exception:  # noqa: BLE001
                pass

    def _modo_cliente(self) -> str:
        return getattr(self.cliente, "modo_api", config.MODO_REST_V1)

    def _endpoint_lote(self, cad: str) -> str:
        if self._modo_cliente() == config.MODO_ENTRADA_LEGADO:
            return "POST /v1/entrada/lotes"
        return f"POST /v1/{k.recurso_rest(cad)}/lotes"

    def _operacao_lote(self, modo: str) -> str:
        if modo == "completo":
            return "lote_completo"
        if self._modo_cliente() == config.MODO_ENTRADA_LEGADO:
            return "lote_legado"
        return "lote"

    def _notificar_erro(self, r: Resposta, cad: str, acao: str, endpoint: str) -> ErroAmigavel:
        recurso = k.recurso_rest(cad)
        erro = explicar_resposta(
            r, recurso=recurso, acao=acao, endpoint=endpoint,
            conector_id=getattr(self.cliente, "conector_id", ""),
            chave_prefixo=config.prefixo(getattr(self.cliente, "chave", "")),
        )
        if r.status == 403 and self.ao_erro_403:
            self.ao_erro_403(erro)
        return erro

    def _esperar(self, lote_id: str, cad: str = "") -> dict:
        inicio = time.monotonic()
        while time.monotonic() - inicio < self.tempo_max_lote_s:
            if self.cancelado:
                return {"lote_id": lote_id, "status": "cancelado_no_simulador"}
            r = self.cliente.lote(lote_id)
            if r.status in (401, 403, 404):
                endpoint = f"GET {getattr(self.cliente, 'prefixo', '/v1')}/lotes/{lote_id}"
                erro = self._notificar_erro(r, cad, "lote", endpoint) if cad else explicar_resposta(r, endpoint=endpoint)
                return {"lote_id": lote_id, "status": "consulta_recusada", "detalhe": erro.mensagem, "http_status": r.status}
            if r.status == 200 and isinstance(r.json, dict) and r.json.get("status") in STATUS_FINAIS_LOTE:
                res = dict(r.json)
                if res.get("erros_omitidos"):
                    # O ERP guarda até 5.500 erros. A primeira página de 100 não basta para recuperar as linhas.
                    todos = self.cliente.lote(lote_id, limite_erros=5500)
                    if (todos.status != 200 or not isinstance(todos.json, dict)
                            or todos.json.get("lote_id") != lote_id or todos.json.get("status") != res.get("status")):
                        return {"lote_id": lote_id, "status": "consulta_recusada", "http_status": todos.status,
                                "detalhe": "Não foi possível conferir todos os erros do lote."}
                    res = dict(todos.json)
                res.setdefault("http_status", 200)
                return res
            time.sleep(self.espera_lote_s)
        return {"lote_id": lote_id, "status": "tempo_esgotado"}

    def _conferir_carga(self, lista: list[str]) -> str | None:
        """Apenas consulta. Nunca substitui um external_id local pelo retornado pelo servidor."""
        for cad, campo, remoto in (("filial", "cnpj", "cnpj"), ("forma_pagamento", "codigo", "codigo"),
                                   ("produto", "sku", "codigo")):
            if cad not in lista:
                continue
            rotulo = k.ROTULOS[cad]
            try:
                locais = self.banco.chaves_da_carga(cad, campo)
            except ValueError as exc:
                return str(exc)
            if not locais:
                continue
            por_id = {ext: codigo for codigo, ext in locais.items()}
            self.aviso(f"Conferindo {rotulo} no ERP antes de enviar…")
            recurso = k.recurso_rest(cad)
            cursor = None
            vistos: set[str] = set()
            invalida = f"O ERP não retornou uma lista válida de {rotulo}. Tente novamente."
            while not self.cancelado:
                try:
                    r = self.cliente.listar_delta(recurso, cursor=cursor, incluir_inativos=False)
                except ErroRede:
                    return f"Falha de conexão ao consultar {rotulo}. Confira a rede e tente novamente."
                if r.status != 200:
                    self._notificar_erro(r, cad, "ler", f"GET /v1/{recurso}")
                    return f"Não foi possível consultar {rotulo} no ERP (HTTP {r.status}). Confira o acesso de leitura."
                if not isinstance(r.json, dict) or not isinstance(r.json.get("itens"), list):
                    return invalida
                for ficha in r.json["itens"]:
                    if not isinstance(ficha, dict):
                        return invalida
                    if ficha.get("ativo") is False:
                        continue
                    codigo = str(ficha.get(remoto) or "").strip()
                    if cad == "produto" and not codigo:
                        codigo = str(ficha.get("sku") or "").strip()
                    if cad == "filial":
                        codigo = codigo.translate(str.maketrans("", "", "./- "))
                    ext = ficha.get("external_id")
                    if not isinstance(ext, (str, type(None))) or (not codigo and cad != "filial"):
                        return invalida
                    if ((codigo in locais and ext != locais[codigo])
                            or (ext in por_id and codigo != por_id[ext])):
                        return f"{rotulo} com códigos diferentes no ERP. Use uma empresa de simulação vazia."
                if r.json.get("tem_mais") is False:
                    break
                cursor = r.json.get("proximo_cursor")
                if r.json.get("tem_mais") is not True or not isinstance(cursor, str) or not cursor or cursor in vistos:
                    return invalida
                vistos.add(cursor)
            if self.cancelado:
                return "Conferência cancelada."
        return None

    def _sincronizar(
        self,
        cad: str,
        modo: str = "delta",
        sessao_id: str | None = None,
        indice: int = 1,
        total_cadastros: int = 1,
    ) -> tuple[int, bool]:
        enviados = 0
        destino = self.cliente.destino
        rotulo = k.ROTULOS[cad]
        endpoint_lote = self._endpoint_lote(cad)
        parte = 0
        lote_num = 0
        recusadas: set[str] = set()
        saldos_conferidos: set[tuple[str, str]] = set()
        ultimo_cursor_enviado: dict | None = None
        sessao_atual = sessao_id or (str(uuid4()) if modo == "completo" else None)
        total_local_cad = self.banco.contar(cad)
        lotes_est = max(1, (total_local_cad + k.LIMITE_REGISTROS_LOTE - 1) // k.LIMITE_REGISTROS_LOTE)

        while not self.cancelado:
            envio = self.banco.ler_envio(destino, cad)
            if envio and envio.corpo and envio.corpo.get("modo", "delta") != modo:
                rotulo_modo = "carga completa" if modo == "delta" else "sincronização de alterações"
                self.aviso(f"{rotulo}: há uma {rotulo_modo} em andamento. Retome esse envio antes de mudar de modo.")
                return enviados, True
            if envio is None or envio.corpo is None:
                if modo == "completo":
                    cursor = None if parte == 0 else ultimo_cursor_enviado
                else:
                    r = self.cliente.cursor(cad)
                    if r.status != 200:
                        endpoint_cur = f"GET {getattr(self.cliente, 'prefixo', '/v1')}/cursores/{k.recurso_cursor(cad)}"
                        erro = self._notificar_erro(r, cad, "ler", endpoint_cur)
                        self.aviso(f"{rotulo}: {erro.mensagem}")
                        self._emitir_progresso({
                            "fase": "envio", "cadastro": cad, "rotulo": rotulo, "endpoint": endpoint_lote,
                            "indice": indice, "total_cadastros": total_cadastros, "status": "erro",
                            "http_status": r.status, "texto": f"{rotulo}: erro ao consultar cursor (HTTP {r.status})",
                        })
                        return enviados, True
                    cursor = (r.json or {}).get("cursor")
                # O cursor do ERP pode parar antes da última recusa da parte.
                # Use o último item lido só para paginar localmente, sem forjar o cursor do envelope.
                leitura = cursor
                if modo == "delta" and recusadas and ultimo_cursor_enviado:
                    if not leitura or marco(leitura) < marco(ultimo_cursor_enviado):
                        leitura = ultimo_cursor_enviado
                if cad == "estoque":
                    grupos = self.banco.depositos_por_saldo()
                    vinculos = self.banco.vinculos_estoque(destino)
                    try:
                        if self._modo_cliente() == config.MODO_REST_V1:
                            confirmados = resolver_saldos(self.cliente, grupos, vinculos, saldos_conferidos)
                            self.banco.confirmar_saldos(destino, confirmados)
                            vinculos.update(confirmados)
                        grupos_estoque = self.banco.grupos_estoque(
                            leitura, destino=destino, grupos=grupos, vinculos=vinculos,
                            incluir_pendencias=modo == "delta", ja_recusadas=recusadas,
                        )
                    except ValueError as exc:
                        self.aviso(f"{rotulo}: {exc}")
                        return enviados, True
                    linhas = [grupo[-1] for grupo in grupos_estoque[:k.LIMITE_REGISTROS_LOTE]]
                else:
                    linhas = self.banco.delta(cad, leitura, k.LIMITE_REGISTROS_LOTE,
                                               destino=destino if modo == "delta" else "", ja_recusadas=recusadas)
                if not linhas:
                    break
                regs, invalidas = [], 0
                if cad == "estoque":
                    for grupo in grupos_estoque[:k.LIMITE_REGISTROS_LOTE]:
                        try:
                            regs.append(_foto_estoque(grupo))
                        except ValueError:
                            invalidas += 1
                else:
                    for ln in linhas:
                        reg, erros = k.para_registro(cad, ln)
                        if erros:
                            invalidas += 1
                        else:
                            regs.append(reg)
                if invalidas:
                    self.aviso(f"{rotulo}: {invalidas} linha(s) fora do formato; corrija na aba Endpoints (Ações › Conferir formato) e envie de novo")
                    self._emitir_progresso({
                        "fase": "envio", "cadastro": cad, "rotulo": rotulo, "endpoint": endpoint_lote,
                        "indice": indice, "total_cadastros": total_cadastros, "status": "erro",
                        "http_status": 0, "texto": f"{rotulo}: {invalidas} linha(s) fora do formato",
                    })
                    return enviados, True
                sessao = None
                if modo == "completo":
                    parte += 1
                    ultimo_cursor_enviado = {"alterado_em": linhas[-1]["alterado_em"], "external_id": linhas[-1]["external_id"]}
                    restantes = (
                        len(grupos_estoque) - len(linhas) if cad == "estoque"
                        else self.banco.pendentes(cad, ultimo_cursor_enviado)
                    )
                    sessao = {"id": sessao_atual, "parte": parte, "ultimo": restantes == 0}
                corpo = k.envelope(cad, regs, cursor, modo=modo, sessao=sessao)
                # A hora muda a cada rodada. Para reconhecer um delta já recusado, compare os demais campos.
                dados_delta = {campo: valor for campo, valor in corpo.items() if campo != "enviado_em"}
                impressao = hashlib.sha256(json.dumps(dados_delta, sort_keys=True).encode()).hexdigest()
                if envio is not None and envio.recusado and envio.impressao == impressao:
                    self.aviso(f"{rotulo}: o mesmo delta já foi recusado; confira o erro anterior e corrija os registros antes de reenviar")
                    self._emitir_progresso({
                        "fase": "envio", "cadastro": cad, "rotulo": rotulo, "endpoint": endpoint_lote,
                        "indice": indice, "total_cadastros": total_cadastros, "status": "parado",
                        "http_status": 0, "texto": f"{rotulo}: delta já recusado anteriormente",
                    })
                    return enviados, True
                novo_envio = EnvioLote(f"sim-{cad}-{uuid4().hex}", impressao, corpo)
                if not self.banco.preparar_envio(destino, cad, novo_envio, envio):
                    continue
                envio = novo_envio

            if self.cancelado:
                break
            assert envio.corpo is not None
            corpo = envio.corpo
            # Inclusive na retomada após fechar o programa ou perder a resposta do POST.
            ultimo_cursor_enviado = {c: corpo["registros"][-1][c] for c in ("alterado_em", "external_id")}
            if modo == "completo":
                sessao_atual = corpo["sessao"]["id"]
                parte = corpo["sessao"]["parte"]
            lote_num += 1
            qtd_lote = len(corpo["registros"])
            self._emitir_progresso({
                "fase": "envio", "cadastro": cad, "rotulo": rotulo, "endpoint": endpoint_lote,
                "indice": indice, "total_cadastros": total_cadastros,
                "lote_num": lote_num, "lotes_est": max(lotes_est, lote_num),
                "enviados_cad": enviados, "qtd_lote": qtd_lote, "total_cad": total_local_cad,
                "status": "enviando", "http_status": 202,
                "texto": f"Enviando {rotulo} ({indice}/{total_cadastros}) · lote {lote_num}/{max(lotes_est, lote_num)} ({qtd_lote} reg.)",
            })
            operacao = self._operacao_lote(str(corpo.get("modo") or "delta"))
            lote_id = envio.lote_id
            if lote_id is None:
                try:
                    p = self.cliente.enviar(corpo, envio.chave)
                except ErroLimiteCatalogo as exc:
                    # Outra instância pode ter enviado o lote enquanto consultávamos o ERP.
                    # Preserve o corpo e a chave para consultar ou retomar o mesmo envio.
                    self.aviso(f"{rotulo}: {exc}")
                    self._emitir_progresso({
                        "fase": "envio", "cadastro": cad, "rotulo": rotulo, "endpoint": endpoint_lote,
                        "indice": indice, "total_cadastros": total_cadastros,
                        "status": "parado", "http_status": 0, "texto": str(exc),
                    })
                    return enviados, True
                if p.status != 202:
                    if p.status in (400, 409, 422):
                        self.banco.encerrar_envio(destino, cad, envio, recusado=p.status == 409)
                    erro = self._notificar_erro(p, cad, "lote", endpoint_lote)
                    self.aviso(f"{rotulo}: {erro.mensagem}")
                    self._emitir_progresso({
                        "fase": "envio", "cadastro": cad, "rotulo": rotulo, "endpoint": endpoint_lote,
                        "indice": indice, "total_cadastros": total_cadastros, "status": "erro",
                        "http_status": p.status, "texto": f"{rotulo}: HTTP {p.status}",
                    })
                    return enviados, True
                lote_id = p.json.get("lote_id") if isinstance(p.json, dict) else None
                if not isinstance(lote_id, str) or not lote_id:
                    raise ErroRede("O ERP aceitou o envio sem informar o ID do lote")
                self.banco.confirmar_envio(destino, cad, envio.chave, lote_id)

            res = self._esperar(lote_id, cad)
            res = dict(res)
            res["operacao"] = operacao
            res["recurso_rest"] = endpoint_lote
            res.setdefault("http_status", 200)
            estado = res["status"]
            if estado in ("concluido", "concluido_com_erros", "aguardando_confirmacao"):
                try:
                    if res.get("lote_id") != lote_id:
                        raise ValueError("O resultado pertence a outro lote.")
                    indices_recusados = recusas(corpo["registros"], res)
                except ValueError as exc:
                    # O corpo e a chave ficam em voo. A retomada é por GET do mesmo lote, sem novo POST.
                    self.aviso(f"{rotulo}: {exc} Aguardando conferência do lote.")
                    return enviados, True
            c = res.get("contagens") or {}
            quantidade = len(corpo["registros"])
            enviados += quantidade

            if estado == "aguardando_confirmacao":
                inat = res.get("inativacao") or {}
                candidatos = inat.get("candidatos", 0)
                percentual = inat.get("percentual", 0)
                expira_em = inat.get("expira_em", "")
                res["detalhe"] = json.dumps(
                    {"inativacao": {"candidatos": candidatos, "percentual": percentual, "expira_em": expira_em}},
                    ensure_ascii=False,
                )
                self.banco.encerrar_envio(destino, cad, envio, recusado=False, resultado=res)
                if indices_recusados:
                    texto = f"{rotulo}: {len(indices_recusados)} linha(s) recusada(s). Corrija a carga antes de inativar."
                    self.aviso(texto)
                else:
                    texto = f"{rotulo}: aguardando confirmação (30%)"
                    perc = percentual * 100 if isinstance(percentual, (int, float)) and 0 <= percentual <= 1 else percentual
                    self.aviso(
                        f"{rotulo}: lote {lote_id[:8]} aguardando_confirmacao (trava 30% · "
                        f"{candidatos} candidatos · {perc}% · expira em {expira_em}). "
                        "Revise os dados antes de confirmar a inativação."
                    )
                self._emitir_progresso({
                    "fase": "envio", "cadastro": cad, "rotulo": rotulo, "endpoint": endpoint_lote,
                    "indice": indice, "total_cadastros": total_cadastros, "status": "erro" if indices_recusados else "aviso",
                    "estado_lote": estado, "com_erro": len(indices_recusados),
                    "http_status": 200, "enviados_cad": enviados, "texto": texto,
                })
                return enviados, True

            self.aviso(
                f"{rotulo}: lote {lote_id[:8]} {estado} · novas {c.get('novas', 0)} · atualizadas {c.get('atualizadas', 0)}"
                f" · iguais {c.get('inalteradas', 0)} · antigas {c.get('obsoletas', 0)} · com erro {c.get('com_erro', 0)}"
            )
            if estado in ("cancelado_no_simulador", "tempo_esgotado", "consulta_recusada"):
                self.banco.registrar_lote(cad, res)
                if estado == "consulta_recusada":
                    self.aviso(f"{rotulo}: {res['detalhe']}")
                self._emitir_progresso({
                    "fase": "envio", "cadastro": cad, "rotulo": rotulo, "endpoint": endpoint_lote,
                    "indice": indice, "total_cadastros": total_cadastros, "status": "parado",
                    "http_status": res.get("http_status") or 0, "texto": f"{rotulo}: {estado}",
                })
                return enviados, True

            novo_cursor = res.get("cursor")
            avancou = bool(novo_cursor and novo_cursor != corpo["cursor"])
            muitos_erros = (c.get("com_erro") or 0) / quantidade >= self.parar_acima_de
            permanente = any(not erro.get("reprocessavel") for erro in res.get("erros", []))
            recusado = estado != "falhou" and (permanente or estado == "concluido") and (muitos_erros or not avancou)
            try:
                self.banco.encerrar_envio(destino, cad, envio, recusado, res)
            except ValueError as exc:
                self.aviso(f"{rotulo}: {exc}")
                return enviados, True
            if c.get("obsoletas") or c.get("duplicadas_no_lote"):
                self.aviso(f"{rotulo}: o lote contém versões antigas ou repetidas. Confira o resultado antes de continuar.")
                return enviados, True
            if estado == "falhou" or muitos_erros or (modo == "completo" and c.get("com_erro")):
                self.aviso(f"{rotulo}: parado (veja os erros no Log)")
                self._emitir_progresso({
                    "fase": "envio", "cadastro": cad, "rotulo": rotulo, "endpoint": endpoint_lote,
                    "indice": indice, "total_cadastros": total_cadastros, "status": "erro",
                    "http_status": 200, "enviados_cad": enviados, "com_erro": c.get("com_erro", 0),
                    "texto": f"{rotulo}: {c.get('com_erro', 0)} erro(s)",
                })
                return enviados, True
            if c.get("com_erro"):
                recusadas.update(identificador(cad, corpo["registros"][i]) for i in indices_recusados)
                self.aviso(f"{rotulo}: as linhas recusadas ficaram pendentes para a próxima sincronização.")
                # Apenas um delta pode continuar após recusas parciais.
                if quantidade < k.LIMITE_REGISTROS_LOTE:
                    break
            if not avancou and modo != "completo":
                self.aviso(f"{rotulo}: o cursor não avançou; parado")
                return enviados, True
            if modo == "completo" and (corpo.get("sessao") or {}).get("ultimo"):
                break
        if recusadas:
            self._emitir_progresso({
                "fase": "envio", "cadastro": cad, "rotulo": rotulo, "endpoint": endpoint_lote,
                "indice": indice, "total_cadastros": total_cadastros, "status": "aviso",
                "http_status": 200, "enviados_cad": enviados, "texto": f"{rotulo}: há pendências. Confira o Log.",
            })
            return enviados, True
        self._emitir_progresso({
            "fase": "envio", "cadastro": cad, "rotulo": rotulo, "endpoint": endpoint_lote,
            "indice": indice, "total_cadastros": total_cadastros, "status": "concluido",
            "http_status": 200, "enviados_cad": enviados,
            "texto": f"{rotulo}: {enviados} enviado(s)" if enviados else f"{rotulo}: em dia",
        })
        return enviados, False

    def confirmar_inativacao_lote(self, lote_id: str, cadastro: str, token_confirmacao: str) -> tuple[bool, Resposta, ErroAmigavel | None]:
        """Confirma inativação suspensa pela trava de 30% (RN-INF-22)."""
        endpoint = f"POST /v1/lotes/{lote_id}/confirmar-inativacao"
        if self.banco.lote_com_recusas(lote_id):
            msg = "Há linhas recusadas. A inativação foi bloqueada no simulador."
            return False, Resposta(0, {"mensagem": msg}), ErroAmigavel(0, "linhas_recusadas", msg, endpoint)
        r = self.cliente.confirmar_inativacao(lote_id, token_confirmacao)
        if r.status in (200, 202):
            corpo = _objeto_json(r.json)
            inativadas = corpo.get("inativadas") or (corpo.get("contagens") or {}).get("inativadas") or 0
            self.banco.registrar_operacao_rest(
                cadastro=cadastro,
                operacao="lote_completo",
                recurso_rest=endpoint,
                status="inativacao_confirmada",
                http_status=r.status,
                lote_id=lote_id,
                atualizadas=int(inativadas),
                detalhe=f"Inativação confirmada ({inativadas} registro(s))",
            )
            self.aviso(f"{k.ROTULOS.get(cadastro, cadastro)}: inativação do lote {lote_id[:8]} confirmada ({inativadas} registro(s)).")
            return True, r, None

        erro = self._notificar_erro(r, cadastro, "lote", endpoint)
        self.banco.registrar_operacao_rest(
            cadastro=cadastro,
            operacao="lote_completo",
            recurso_rest=endpoint,
            status=(erro.codigo or f"http_{r.status}").lower(),
            http_status=r.status,
            lote_id=lote_id,
            com_erro=1,
            detalhe=erro.mensagem,
        )
        self.aviso(f"{k.ROTULOS.get(cadastro, cadastro)}: falha ao confirmar inativação — {erro.mensagem}")
        return False, r, erro

    def rodada(self, cadastros: list[str] | None = None, modo: str = "delta", sessao_id: str | None = None) -> dict:
        parados: set[str] = set()
        resumo: dict[str, dict] = {}
        lista = list(cadastros or k.ORDEM)
        total_cads = len(lista)
        if not self.cancelado:
            try:
                self.banco.exigir_formato_atual()
            except ValueError as exc:
                return {"resumo": {}, "parados": sorted(lista), "motivo": f"Envio bloqueado. {exc}"}
            if (self._modo_cliente() == config.MODO_REST_V1
                    and (modo == "completo" or self.banco.primeira_carga(self.cliente.destino))):
                motivo = self._conferir_carga(lista)
                if motivo:
                    return {"resumo": {}, "parados": sorted(lista), "motivo": f"Carga não enviada. {motivo}"}
        for idx, cad in enumerate(lista, start=1):
            if self.cancelado:
                break
            if any(d in parados for d in k.DEPENDE.get(cad, [])):
                parados.add(cad)
                self.aviso(f"{k.ROTULOS[cad]}: pulado (um cadastro de que ele depende parou)")
                self._emitir_progresso({
                    "fase": "envio", "cadastro": cad, "rotulo": k.ROTULOS[cad],
                    "endpoint": self._endpoint_lote(cad), "indice": idx, "total_cadastros": total_cads,
                    "status": "parado", "http_status": 0, "texto": f"{k.ROTULOS[cad]}: pulado (dependência parada)",
                })
                continue
            enviados, parou = self._sincronizar(cad, modo=modo, sessao_id=sessao_id, indice=idx, total_cadastros=total_cads)
            if parou:
                parados.add(cad)
            resumo[cad] = {"enviados": enviados}
        return {"resumo": resumo, "parados": sorted(parados)}


@dataclass
class SincronizadorRecebimento:
    """Recebe pedidos, pré-cadastros e notas fiscais do Macuxi ERP por cursor delta (mão dupla, ADR 0027)."""
    banco: Banco
    cliente: ClienteApi
    aviso: Callable[[str], None] = print
    ao_erro_403: Callable[[ErroAmigavel], None] | None = None
    ao_progresso: Callable[[dict], None] | None = None
    limite_pagina: int = 500
    cancelado: bool = field(default=False)

    def _emitir_progresso(self, dados: dict) -> None:
        if self.ao_progresso:
            try:
                self.ao_progresso(dados)
            except Exception:  # noqa: BLE001
                pass

    def receber_recurso(
        self,
        recurso: str,
        incluir_itens: bool | None = None,
        dias: int | None = None,
        emitida_desde: str | None = None,
        indice: int = 1,
        total_recursos: int = 1,
    ) -> dict:
        if recurso not in k.RECURSOS_RETORNO_ERP:
            raise ValueError(f"Recurso de retorno desconhecido: {recurso}")
        info = k.RECURSOS_RETORNO_ERP[recurso]
        tabela = str(info["tabela"])
        rotulo = str(info["rotulo"])
        endpoint = f"GET /v1/{recurso}"
        self._emitir_progresso({
            "fase": "recebimento", "recurso": recurso, "rotulo": rotulo, "endpoint": endpoint,
            "indice": indice, "total_cadastros": total_recursos, "status": "enviando",
            "http_status": 0, "texto": f"Recebendo {rotulo} ({indice}/{total_recursos})…",
        })

        cursor_salvo = self.banco.ler_cursor_recebimento(self.cliente.destino, recurso)
        watermark_anterior = cursor_salvo["watermark"] if cursor_salvo else None
        cursor_pag: str | None = None
        servidor_em: str | None = None
        total = 0
        novas = 0
        atualizadas = 0
        pagina = 0

        while not self.cancelado:
            r = self.cliente.listar_delta(
                recurso,
                alterado_desde=watermark_anterior if pagina == 0 else None,
                cursor=cursor_pag,
                incluir_inativos=True,
                limite=self.limite_pagina,
                incluir_itens=incluir_itens if recurso == "notas-fiscais" else None,
                dias=dias if recurso == "notas-fiscais" else None,
                emitida_desde=emitida_desde if recurso == "notas-fiscais" else None,
            )
            if r.status != 200 or not isinstance(r.json, dict):
                erro = explicar_resposta(
                    r, recurso=recurso, acao="ler", endpoint=endpoint,
                    conector_id=self.cliente.conector_id,
                    chave_prefixo=config.prefixo(self.cliente.chave),
                )
                if r.status == 403 and self.ao_erro_403:
                    self.ao_erro_403(erro)
                self.banco.registrar_operacao_rest(
                    cadastro=recurso,
                    operacao="recebimento_get",
                    recurso_rest=endpoint,
                    status=(erro.codigo or f"http_{r.status}").lower(),
                    http_status=r.status,
                    lote_id=erro.request_id,
                    recebidas=total,
                    novas=novas,
                    atualizadas=atualizadas,
                    com_erro=1 if r.status != 403 else 0,
                    detalhe=erro.mensagem,
                )
                self.aviso(f"{rotulo}: {erro.mensagem}")
                self._emitir_progresso({
                    "fase": "recebimento", "recurso": recurso, "rotulo": rotulo, "endpoint": endpoint,
                    "indice": indice, "total_cadastros": total_recursos, "status": "erro",
                    "http_status": r.status, "texto": f"{rotulo}: HTTP {r.status}",
                })
                return {
                    "recurso": recurso,
                    "ok": False,
                    "http_status": r.status,
                    "recebidos": total,
                    "novas": novas,
                    "atualizadas": atualizadas,
                    "erro": erro,
                }

            corpo = r.json
            if pagina == 0 and corpo.get("servidor_em"):
                servidor_em = str(corpo["servidor_em"])
            itens = corpo.get("itens") or []
            if itens:
                cont = self.banco.gravar_recebidos(tabela, itens)
                total += len(itens)
                novas += cont["novas"]
                atualizadas += cont["atualizadas"]
            pagina += 1
            proximo = corpo.get("proximo_cursor")
            tem_mais = bool(corpo.get("tem_mais"))
            if not tem_mais or not proximo:
                cursor_pag = proximo
                break
            cursor_pag = str(proximo)

        if self.cancelado:
            return {"recurso": recurso, "ok": False, "http_status": 0, "recebidos": total, "novas": novas, "atualizadas": atualizadas, "erro": None}

        novo_watermark = servidor_em or watermark_anterior
        self.banco.salvar_cursor_recebimento(
            self.cliente.destino, recurso, watermark=novo_watermark, ultimo_cursor=cursor_pag, total_recebidos=total
        )
        lote_ref = f"delta-{time.strftime('%H%M')}"
        self.banco.registrar_operacao_rest(
            cadastro=recurso,
            operacao="recebimento_get",
            recurso_rest=endpoint,
            status="recebido",
            http_status=200,
            lote_id=lote_ref,
            recebidas=total,
            novas=novas,
            atualizadas=atualizadas,
            detalhe=f"watermark {novo_watermark or ''}".strip(),
        )
        self.aviso(
            f"Buscar ({rotulo}): {endpoint} → {total} registro(s) sincronizado(s)"
            + (f" (watermark {novo_watermark})" if novo_watermark else "")
            + "."
        )
        self._emitir_progresso({
            "fase": "recebimento", "recurso": recurso, "rotulo": rotulo, "endpoint": endpoint,
            "indice": indice, "total_cadastros": total_recursos, "status": "concluido",
            "http_status": 200, "enviados_cad": total, "texto": f"{rotulo}: {total} recebido(s)",
        })
        return {
            "recurso": recurso,
            "ok": True,
            "http_status": 200,
            "recebidos": total,
            "novas": novas,
            "atualizadas": atualizadas,
            "watermark": novo_watermark,
            "erro": None,
        }

    def rodada(self, recursos: list[str] | None = None) -> dict:
        resumo: dict[str, dict] = {}
        bloqueados: list[str] = []
        erros: list[ErroAmigavel] = []
        lista = list(recursos or list(k.RECURSOS_RETORNO_ERP.keys()))
        total_rec = len(lista)
        for idx, rec in enumerate(lista, start=1):
            if self.cancelado:
                break
            r = self.receber_recurso(rec, indice=idx, total_recursos=total_rec)
            resumo[rec] = r
            if not r["ok"]:
                bloqueados.append(rec)
                if r.get("erro") is not None:
                    erros.append(r["erro"])
        return {"resumo": resumo, "bloqueados": bloqueados, "erros": erros}


@dataclass(frozen=True)
class ResultadoSimulacaoEndpoint:
    spec: ep.EspecificacaoEndpoint
    caminho_resolvido: str
    url_final: str
    resposta: Resposta
    ok: bool
    latencia_ms: int
    request_id: str = ""
    erro: ErroAmigavel | None = None
    resumo_conteudo: str = ""


@dataclass
class SimuladorEndpoints:
    """Executa qualquer endpoint oficial da API REST v1 (individual ou bateria completa)."""
    banco: Banco
    cliente: ClienteApi
    ao_erro_403: Callable[[ErroAmigavel], None] | None = None
    cancelado: bool = field(default=False)

    def _acao_escopo(self, spec: ep.EspecificacaoEndpoint) -> str:
        if ":" in spec.escopo:
            return spec.escopo.split(":", 1)[1]
        return "ler" if spec.metodo == "GET" else "escrever"

    def executar(
        self,
        spec: ep.EspecificacaoEndpoint,
        params: dict[str, str] | None = None,
        query: str = "",
        corpo: dict | None = None,
        cabecalhos_extras: dict[str, str] | None = None,
        idem: str | None = None,
        gravar_historico: bool = True,
    ) -> ResultadoSimulacaoEndpoint:
        if spec.recurso == "notas-fiscais" and spec.metodo != "GET":
            raise ValueError("Notas fiscais são estritamente somente leitura pela RN-INF-19 (escrita proibida).")
        if not spec.publico:
            self.cliente._exigir_rest(f"Simulação de endpoint ({spec.id})")

        caminho_rel = ep.montar_caminho_endpoint(spec, params=params, query=query)
        chave_idem = idem
        if not chave_idem and spec.idempotencia == "obrigatoria":
            chave_idem = f"sim-ep-{spec.recurso}-{uuid4().hex}"
        extras = dict(cabecalhos_extras or {})
        if spec.tipo_resposta == "xml":
            extras.setdefault("Accept", "application/xml")
        elif spec.tipo_resposta == "pdf":
            extras.setdefault("Accept", "application/pdf")
        if spec.caminho == "/lotes/{id}/confirmar-inativacao":
            if self.banco.lote_com_recusas((params or {})["id"].strip()):
                raise ValueError("Há linhas recusadas. A inativação foi bloqueada no simulador.")
            if not any(h.lower() == "x-macuxi-confirmar-inativacao" for h in extras):
                token_corpo = str(corpo.get("token_confirmacao") or "").strip() if isinstance(corpo, dict) else ""
                extras["X-Macuxi-Confirmar-Inativacao"] = token_corpo or "sim-token-confirmacao-teste"

        inicio = time.monotonic()
        r = self.cliente._chamar(
            spec.metodo,
            caminho_rel,
            corpo if spec.tem_corpo else None,
            idem=chave_idem,
            cabecalhos_extras=extras or None,
        )
        lat_ms = r.latencia_ms if r.latencia_ms > 0 else max(0, int(round((time.monotonic() - inicio) * 1000)))
        endpoint_txt = f"{spec.metodo} {k.PREFIXO_REST}{caminho_rel.split('?', 1)[0]}"
        url_final = f"{self.cliente.base_url}{k.PREFIXO_REST}{caminho_rel}"
        req_id = ""
        if isinstance(r.json, dict) and r.json.get("request_id"):
            req_id = str(r.json["request_id"])
        else:
            req_id = _cabecalho(r, "X-Request-Id")

        ok = 200 <= r.status < 300
        erro: ErroAmigavel | None = None
        if not ok:
            erro = explicar_resposta(
                r,
                recurso=spec.recurso,
                acao=self._acao_escopo(spec),
                endpoint=endpoint_txt,
                conector_id=self.cliente.conector_id,
                chave_prefixo=config.prefixo(self.cliente.chave),
            )
            if r.status == 403 and self.ao_erro_403:
                self.ao_erro_403(erro)

        lote_com_erro = False
        recusadas = 0
        recebidas = 1
        if ok and spec.caminho == "/lotes/{id}" and isinstance(r.json, dict):
            situacao_lote = str(r.json.get("status") or "")
            contagens = _objeto_json(r.json.get("contagens"))
            qtd = contagens.get("com_erro")
            erros = r.json.get("erros")
            if type(qtd) is int and qtd > 0:
                recusadas = qtd
            elif isinstance(erros, list):
                recusadas = len(erros)
            total = contagens.get("recebidas")
            recebidas = total if type(total) is int and total >= 0 else 0
            lote_com_erro = recusadas > 0 or situacao_lote in ("falhou", "concluido_com_erros")
            if lote_com_erro:
                ok = False
                texto = "O lote tem recusas. Confira as linhas no ERP." if recusadas else "Houve uma falha no lote. Confira o ERP."
                erro = ErroAmigavel(r.status, "linhas_recusadas" if recusadas else "falhou", texto, endpoint_txt)

        resumo = ""
        if spec.tipo_resposta == "pdf" and ok:
            resumo = f"PDF DANFE ({len(r.conteudo_bytes)} bytes)"
        elif spec.tipo_resposta == "xml" and ok:
            resumo = f"XML NF-e ({len(r.conteudo_bytes) or len(r.texto.encode('utf-8'))} bytes)"
        elif isinstance(r.json, dict):
            if "itens" in r.json and isinstance(r.json["itens"], list):
                resumo = f"{len(r.json['itens'])} item(ns)"
            elif r.json.get("lote_id"):
                resumo = f"lote {str(r.json['lote_id'])[:12]}"
            elif r.json.get("id"):
                resumo = f"id {str(r.json['id'])[:16]}"
            elif r.json.get("openapi"):
                resumo = f"OpenAPI {r.json['openapi']}"

        if gravar_historico:
            ref_id = req_id
            if isinstance(r.json, dict):
                ref_id = str(r.json.get("lote_id") or r.json.get("id") or req_id)
            precond = None if ok else self._classificar_precondicao_esperada(spec, params, corpo, r, erro)
            if lote_com_erro:
                ref_id = str((params or {}).get("id") or ref_id)
                status_hist = situacao_lote if situacao_lote in ("aguardando_confirmacao", "falhou") else "concluido_com_erros"
                detalhe_hist = erro.mensagem
                com_erro_hist = recusadas
            elif precond is not None:
                status_hist, detalhe_hist = precond
                com_erro_hist = 0
            else:
                status_hist = (
                    "ok"
                    if ok
                    else ((erro.codigo if erro and erro.codigo else f"http_{r.status}").lower())
                )
                detalhe_hist = f"{lat_ms} ms" + (f" · {resumo}" if resumo else "")
                if erro:
                    detalhe_hist = erro.mensagem
                com_erro_hist = 0 if ok else 1
            self.banco.registrar_operacao_rest(
                cadastro=spec.recurso,
                operacao=f"simulacao_{spec.metodo.lower()}",
                recurso_rest=endpoint_txt,
                status=status_hist,
                http_status=r.status,
                lote_id=ref_id,
                recebidas=recebidas,
                novas=1 if r.status == 201 else 0,
                atualizadas=1 if ok and spec.metodo in ("PATCH", "PUT", "DELETE") else 0,
                com_erro=com_erro_hist,
                detalhe=detalhe_hist,
            )

        return ResultadoSimulacaoEndpoint(
            spec=spec,
            caminho_resolvido=f"{k.PREFIXO_REST}{caminho_rel}",
            url_final=url_final,
            resposta=r,
            ok=ok,
            latencia_ms=lat_ms,
            request_id=req_id,
            erro=erro,
            resumo_conteudo=resumo,
        )

    def _classificar_precondicao_esperada(
        self,
        spec: ep.EspecificacaoEndpoint,
        params: dict[str, str] | None,
        corpo: dict | None,
        r: Resposta,
        erro: ErroAmigavel | None,
    ) -> tuple[str, str] | None:
        """Identifica pré-condições de domínio esperadas na bateria (não são defeitos de payload)."""
        if spec.caminho == "/lotes/{id}/confirmar-inativacao" and r.status == 412:
            return (
                "pre_condicao (trava 30%)",
                "Pré-condição esperada (RN-INF-22): lote delta não aguarda confirmação de inativação acima de 30% (HTTP 412 confirmado).",
            )
        if spec.recurso == "titulos" and r.status == 404:
            if spec.caminho == "/titulos" and isinstance(corpo, dict) and corpo.get("nota_id") == ep._UUID_PLACEHOLDER_NOTA:
                return (
                    "pre_condicao (sem NF-e)",
                    "Pré-condição (RN-FAT-03): nenhuma NF-e autorizada disponível na empresa/escopo para vincular título (NF-e é somente leitura via API, RN-INF-19).",
                )
            if "id" in spec.parametros_caminho and (params or {}).get("id") == ep._UUID_PLACEHOLDER_TITULO:
                return (
                    "pre_condicao (sem NF-e)",
                    "Pré-condição (RN-FAT-03): sem título criado na simulação porque não há NF-e autorizada vinculável.",
                )
        if spec.recurso == "notas-fiscais" and r.status == 404:
            if "id" in spec.parametros_caminho and (params or {}).get("id") == ep._UUID_PLACEHOLDER_NOTA:
                return (
                    "pre_condicao (sem NF-e)",
                    "Pré-condição: nenhuma NF-e emitida disponível na empresa para consulta por ID.",
                )
        if spec.caminho == "/titulos/{id}" and spec.metodo == "DELETE" and r.status == 422:
            cod = (erro.codigo if erro else "").upper()
            if cod == "RN-FAT-06":
                return (
                    "pre_condicao (RN-FAT-06)",
                    "Pré-condição esperada (RN-FAT-06): título já recebeu baixa no passo anterior e não pode ser cancelado sem estorno.",
                )
        return None

    def _ordem_bateria(self, somente_leitura: bool) -> list[ep.EspecificacaoEndpoint]:
        if somente_leitura:
            # Garante que os GETs de listagem rodem antes dos GETs por /{id} para descobrir IDs reais.
            gets = [e for e in ep.CATALOGO_ENDPOINTS_REST if e.eh_leitura]
            gets.sort(key=lambda e: (1 if e.parametros_caminho else 0, ep.CATALOGO_ENDPOINTS_REST.index(e)))
            return gets

        # Ciclo completo de todos os endpoints ativos em ordem segura (cria TST-* -> consulta -> edita -> lote -> limpa com DELETE).
        ordem: list[ep.EspecificacaoEndpoint] = [
            ep.buscar_endpoint("GET", "/v1/openapi.json"),
            ep.buscar_endpoint("POST", "/v1/sinal"),
        ]
        # A forma pode afetar prazos já vinculados. Consulte ambos antes da primeira escrita.
        deletes_finais: list[ep.EspecificacaoEndpoint] = []
        for rec in k.RECURSOS_CADASTROS_REST:
            if rec == "formas-pagamento":
                ordem.extend([
                    ep.buscar_endpoint("GET", "/v1/formas-pagamento"),
                    ep.buscar_endpoint("GET", "/v1/prazos-pagamento"),
                ])
            ordem.append(ep.buscar_endpoint("POST", f"/v1/{rec}"))
            if rec not in ("formas-pagamento", "prazos-pagamento"):
                ordem.append(ep.buscar_endpoint("GET", f"/v1/{rec}"))
            ordem.extend([
                ep.buscar_endpoint("GET", f"/v1/{rec}/{{id}}"),
                ep.buscar_endpoint("PATCH", f"/v1/{rec}/{{id}}"),
                ep.buscar_endpoint("PUT", f"/v1/{rec}/{{id}}"),
                ep.buscar_endpoint("POST", f"/v1/{rec}/lotes"),
            ])
            deletes_finais.append(ep.buscar_endpoint("DELETE", f"/v1/{rec}/{{id}}"))

        # Lotes e Cursores
        ordem.extend([
            ep.buscar_endpoint("GET", "/v1/cursores/{entidade}"),
            ep.buscar_endpoint("GET", "/v1/lotes/{id}"),
            ep.buscar_endpoint("POST", "/v1/lotes/{id}/confirmar-inativacao"),
        ])

        # Pedidos (9)
        ordem.extend([
            ep.buscar_endpoint("GET", "/v1/pedidos"),
            ep.buscar_endpoint("POST", "/v1/pedidos/simular-impostos"),
            ep.buscar_endpoint("POST", "/v1/pedidos"),
            ep.buscar_endpoint("GET", "/v1/pedidos/{id}"),
            ep.buscar_endpoint("POST", "/v1/pedidos/{id}/retorno"),
            ep.buscar_endpoint("GET", "/v1/pedidos/{id}/retorno"),
            ep.buscar_endpoint("PATCH", "/v1/pedidos/{id}"),
            ep.buscar_endpoint("POST", "/v1/pedidos/{id}/cancelar"),
            ep.buscar_endpoint("DELETE", "/v1/pedidos/{id}"),
        ])

        # Pré-cadastros (5)
        ordem.extend([
            ep.buscar_endpoint("GET", "/v1/pre-cadastros"),
            ep.buscar_endpoint("POST", "/v1/pre-cadastros"),
            ep.buscar_endpoint("GET", "/v1/pre-cadastros/{id}"),
            ep.buscar_endpoint("PATCH", "/v1/pre-cadastros/{id}"),
            ep.buscar_endpoint("DELETE", "/v1/pre-cadastros/{id}"),
        ])

        # Notas fiscais (5 — somente leitura RN-INF-19)
        ordem.extend([
            ep.buscar_endpoint("GET", "/v1/notas-fiscais"),
            ep.buscar_endpoint("GET", "/v1/notas-fiscais/{id}"),
            ep.buscar_endpoint("GET", "/v1/notas-fiscais/{id}/eventos"),
            ep.buscar_endpoint("GET", "/v1/notas-fiscais/{id}/xml"),
            ep.buscar_endpoint("GET", "/v1/notas-fiscais/{id}/danfe"),
        ])

        # Títulos a receber (6)
        ordem.extend([
            ep.buscar_endpoint("GET", "/v1/titulos"),
            ep.buscar_endpoint("POST", "/v1/titulos"),
            ep.buscar_endpoint("GET", "/v1/titulos/{id}"),
            ep.buscar_endpoint("PATCH", "/v1/titulos/{id}"),
            ep.buscar_endpoint("POST", "/v1/titulos/{id}/baixas"),
            ep.buscar_endpoint("DELETE", "/v1/titulos/{id}"),
        ])

        # Limpeza dos cadastros de teste na ordem reversa de dependência
        ordem.extend(reversed(deletes_finais))
        return ordem

    def _atualizar_contexto(
        self,
        ctx: dict[str, str],
        spec: ep.EspecificacaoEndpoint,
        corpo: dict,
        status: int,
    ) -> None:
        if not 200 <= status < 300 or not corpo:
            return
        if spec.caminho.endswith("/lotes"):
            if status == 202 and corpo.get("lote_id"):
                ctx["lote_id"] = str(corpo["lote_id"])
            return
        itens = [i for i in (corpo.get("itens") or []) if isinstance(i, dict)] if isinstance(corpo.get("itens"), list) else []
        primeiro = itens[0] if itens else {}

        # A baixa e o retorno podem trazer um id próprio, diferente do título ou pedido.
        criacao = spec.metodo == "POST" and spec.caminho == f"/{spec.recurso}"

        def definir(chave: str, valor: object) -> None:
            if not valor:
                return
            if criacao:
                ctx[chave] = str(valor)
            else:
                ctx.setdefault(chave, str(valor))

        if spec.cadastro_local and spec.cadastro_local in ep.RECURSO_PARA_CADASTRO_LOCAL.values():
            cad = spec.cadastro_local
            if corpo.get("external_id"):
                definir(f"{cad}_external_id", corpo["external_id"])
            elif primeiro.get("external_id"):
                ctx.setdefault(f"{cad}_external_id", str(primeiro["external_id"]))

        if spec.recurso == "filiais":
            definir("filial_id", corpo.get("id") or primeiro.get("id"))
            if (
                corpo.get("emissora") is True
                and corpo.get("ativo") is not False
                and corpo.get("deleted_at") is None
                and corpo.get("id")
            ):
                ctx["filial_emissora_id"] = str(corpo["id"])
            else:
                emissora = next(
                    (
                        i for i in itens
                        if i.get("emissora") is True
                        and i.get("ativo") is not False
                        and i.get("deleted_at") is None
                        and i.get("id")
                    ),
                    None,
                )
                if emissora:
                    ctx["filial_emissora_id"] = str(emissora["id"])
        elif spec.recurso == "prazos-pagamento":
            definir("prazo_pagamento_id", corpo.get("id") or primeiro.get("id"))
        elif spec.recurso == "precos":
            definir("tabela_preco_id", corpo.get("tabela_preco_id") or primeiro.get("tabela_preco_id"))
            definir("tabela_preco_external_id", corpo.get("tabela_external_id") or primeiro.get("tabela_external_id"))
        elif spec.recurso == "produtos":
            definir("produto_id", corpo.get("id") or primeiro.get("id"))
        elif spec.recurso == "clientes":
            definir("cliente_id", corpo.get("id") or primeiro.get("id"))
        elif spec.recurso == "pedidos":
            if spec.caminho == "/pedidos/simular-impostos":
                return
            definir("pedido_id", corpo.get("id") or primeiro.get("id"))
            if corpo.get("status"):
                ctx["pedido_status"] = str(corpo["status"])
            if "pendencias" in corpo and isinstance(corpo.get("pendencias"), list):
                tem_bloq = any(isinstance(p, dict) and p.get("bloqueante") is True for p in corpo["pendencias"])
                ctx["pedido_tem_bloqueante"] = "1" if tem_bloq else "0"
        elif spec.recurso == "pre-cadastros":
            definir("pre_cadastro_id", corpo.get("id") or primeiro.get("id"))
        elif spec.recurso == "notas-fiscais":
            autorizada = next((i for i in itens if i.get("status") == "autorizada" and i.get("id")), None)
            if autorizada:
                ctx["nota_id"] = str(autorizada["id"])
            elif primeiro.get("id"):
                ctx.setdefault("nota_id", str(primeiro["id"]))
        elif spec.recurso == "titulos":
            definir("titulo_id", corpo.get("id") or primeiro.get("id"))
            if itens:
                if "nota_id" not in ctx:
                    nota_fallback = next((str(i["nota_id"]) for i in itens if i.get("nota_id")), "")
                    if nota_fallback:
                        ctx["nota_id"] = nota_fallback
                nota_alvo = ctx.get("nota_id")
                if nota_alvo:
                    parcelas_usadas = [
                        int(i["parcela"])
                        for i in itens
                        if i.get("nota_id") == nota_alvo and isinstance(i.get("parcela"), int)
                    ]
                    if parcelas_usadas:
                        ctx["titulo_parcela_livre"] = str(min(999, max(parcelas_usadas) + 1))

    @staticmethod
    def _impedimento_exemplo(
        spec: ep.EspecificacaoEndpoint,
        ctx: dict[str, str],
        criados: set[str],
        impedimentos: dict[str, str],
    ) -> str:
        cad = spec.cadastro_local
        rec = spec.recurso
        if spec.eh_leitura:
            chave = f"{cad}_external_id" if cad else {
                "pedidos": "pedido_id", "pre-cadastros": "pre_cadastro_id", "titulos": "titulo_id",
            }.get(rec)
            if chave and spec.parametros_caminho and not ctx.get(chave):
                return "Nenhum registro confirmado para consultar por ID."
            return ""
        if rec == "lotes":
            return "" if ctx.get("lote_id") else "Nenhum lote da simulação foi aceito pelo ERP."
        if impedimentos.get(rec):
            return impedimentos[rec]
        if spec.parametros_caminho or spec.caminho.endswith("/lotes"):
            # PUT e lote podem criar ou reativar. Uma consulta nunca autoriza escrita.
            return "" if rec in criados else "O ERP não confirmou a criação do registro de teste nesta simulação."
        if cad == "prazo_pagamento":
            return "" if ctx.get("forma_pagamento_external_id") else "Nenhuma forma ativa confirmada para vincular o prazo de teste."
        # Estes modelos incluem vínculos opcionais além das dependências do CSV.
        dependencias = {
            "/clientes": ("filial", "vendedor", "preco"),
            "/pedidos": ("cliente", "produto"),
            "/pre-cadastros": ("filial", "vendedor"),
        }.get(spec.caminho, k.DEPENDE.get(cad or "", ()))
        if any(k.RECURSO_REST[dep] not in criados for dep in dependencias):
            return "O ERP não confirmou um cadastro necessário para criar este exemplo."
        return ""

    def _paginar_consulta(
        self, primeira: ResultadoSimulacaoEndpoint, query: str,
    ) -> tuple[dict, list[ResultadoSimulacaoEndpoint]]:
        """Só permite planejar escritas depois de ler todas as páginas da consulta."""
        adicionais: list[ResultadoSimulacaoEndpoint] = []
        cursores: set[str] = set()
        itens: list[dict] = []
        pagina = primeira
        while pagina.ok and isinstance(pagina.resposta.json, dict):
            dados = pagina.resposta.json
            linhas = dados.get("itens")
            if not isinstance(linhas, list) or not all(isinstance(i, dict) for i in linhas):
                break
            itens.extend(linhas)
            if not dados.get("tem_mais"):
                if dados.get("proximo_cursor"):
                    break  # A listagem não comprova o fim das páginas.
                return {"itens": itens}, adicionais
            cursor = dados.get("proximo_cursor")
            if self.cancelado or not linhas or not isinstance(cursor, str) or not cursor or cursor in cursores:
                break
            cursores.add(cursor)
            pagina = self.executar(primeira.spec, query=query + "&" + urllib.parse.urlencode({"cursor": cursor}))
            adicionais.append(pagina)
        return {}, adicionais

    def simular_todos(
        self,
        somente_leitura: bool = True,
        ao_progresso: Callable[[ResultadoSimulacaoEndpoint, int, int], None] | None = None,
    ) -> dict:
        """O total conta requisições reais, incluindo páginas adicionais. Esperado e progresso contam rotas."""
        inicio = time.monotonic()
        fila_specs = self._ordem_bateria(somente_leitura)
        total = len(fila_specs)
        sufixo = uuid4().hex[:12].upper()
        ctx: dict[str, str] = {}
        formas: dict = {}
        criados: set[str] = set()
        paginas_adicionais = 0
        impedimentos: dict[str, str] = {}
        nao_aplicaveis: dict[str, str] = {}
        resultados: list[ResultadoSimulacaoEndpoint] = []

        for idx, spec in enumerate(fila_specs, start=1):
            if self.cancelado:
                break
            motivo = "" if somente_leitura else self._impedimento_exemplo(spec, ctx, criados, impedimentos)
            if motivo:
                nao_aplicaveis[spec.id] = motivo
                self.banco.registrar_operacao_rest(
                    cadastro=spec.recurso, operacao=f"simulacao_{spec.metodo.lower()}",
                    recurso_rest=spec.id, status="nao_aplicavel", detalhe=motivo,
                )
                continue

            params, query, corpo = ep.gerar_exemplo_endpoint(
                spec,
                banco=self.banco,
                conector_id=self.cliente.conector_id,
                versao_simulador=VERSAO_SIMULADOR,
                sufixo_sim=None if somente_leitura else sufixo,
                contexto=ctx,
            )
            extras_ep: dict[str, str] | None = None
            if spec.caminho == "/lotes/{id}/confirmar-inativacao":
                extras_ep = {"X-Macuxi-Confirmar-Inativacao": ctx.get("token_confirmacao") or f"sim-token-{sufixo}"}

            res = self.executar(spec, params=params, query=query, corpo=corpo, cabecalhos_extras=extras_ep)
            resultados.append(res)
            dados = res.resposta.json if res.ok and isinstance(res.resposta.json, dict) else {}
            if not somente_leitura and spec.eh_leitura and spec.caminho in ("/formas-pagamento", "/prazos-pagamento", "/titulos"):
                dados, adicionais = self._paginar_consulta(res, query)
                resultados.extend(adicionais)
                paginas_adicionais += len(adicionais)
                if spec.caminho == "/formas-pagamento":
                    formas = dados
                elif spec.caminho == "/prazos-pagamento":
                    plano = ep.planejar_pagamento(formas, dados, sufixo)
                    ctx["forma_pagamento_codigo"] = plano.codigo_livre
                    ctx["forma_pagamento_external_id"] = plano.forma_referencia
                    ctx["prazo_pagamento_external_id"] = plano.prazo_referencia
                    impedimentos["formas-pagamento"] = plano.impedimento_forma
                    impedimentos["prazos-pagamento"] = plano.impedimento_prazo
                else:
                    # O próprio POST de título pode alterar o vencimento de um external_id existente.
                    if not dados:
                        impedimentos["titulos"] = "Consulta de títulos incompleta. Não é seguro criar exemplos."
                    elif any(str(i.get("external_id") or "").startswith(f"TST-{sufixo}-") for i in dados["itens"]):
                        impedimentos["titulos"] = "O identificador de teste já pertence a um título."
                    self._atualizar_contexto(ctx, spec, dados, res.resposta.status)
            elif spec.metodo == "POST" and spec.caminho == f"/{spec.recurso}":
                if (
                    res.resposta.status == 201
                    and dados.get("external_id")
                    and dados["external_id"] == (corpo or {}).get("external_id")
                    and (spec.cadastro_local or dados.get("id"))
                    and dados.get("ativo", True) is True
                    and dados.get("deleted_at") is None
                ):
                    criados.add(spec.recurso)
                    self._atualizar_contexto(ctx, spec, dados, res.resposta.status)
            elif somente_leitura or spec.recurso != "prazos-pagamento" or spec.recurso in criados:
                # Consultar um prazo anterior não o transforma na condição do pedido simulado.
                self._atualizar_contexto(ctx, spec, dados, res.resposta.status)

            if ao_progresso:
                ao_progresso(res, idx, total)

        sucesso = sum(r.ok for r in resultados)
        erros_403 = [r.erro for r in resultados if r.resposta.status == 403 and r.erro]
        pre_condicao = sum(r.resposta.status in (404, 409, 412, 422) for r in resultados)
        falhas = len(resultados) - sucesso - len(erros_403) - pre_condicao
        duracao_ms = max(0, int(round((time.monotonic() - inicio) * 1000)))
        return {
            "modo": "leitura" if somente_leitura else "completo",
            "total": len(resultados),
            "esperado": total,
            "paginas_adicionais": paginas_adicionais,
            "nao_aplicavel": len(nao_aplicaveis),
            "nao_aplicaveis": nao_aplicaveis,
            "sucesso_2xx": sucesso,
            "bloqueado_403": len(erros_403),
            "pre_condicao": pre_condicao,
            "erros": falhas,
            "duracao_ms": duracao_ms,
            "resultados": resultados,
            "erros_403": erros_403,
        }

