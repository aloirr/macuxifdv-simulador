"""Cliente HTTP da API REST central (/v1) e do modo legado (/v1/entrada) do Macuxi ERP (ADR 0027).

A chave nunca vai a log, arquivo, banco ou mensagem de erro: só o prefixo (8 caracteres). As mensagens de erro do ERP
não ecoam corpo nem credencial.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable
from uuid import uuid4

from . import config
from . import contrato as k
from .banco import Banco, EnvioLote

VERSAO_SIMULADOR = "1.0.7"

STATUS_FINAIS_LOTE = ("concluido", "concluido_com_erros", "falhou", "aguardando_confirmacao")


@dataclass
class Resposta:
    status: int
    json: dict | None
    cabecalhos: dict[str, str] = field(default_factory=dict)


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
    corpo = r.json if isinstance(r.json, dict) else {}
    cod = str(corpo.get("codigo") or "").strip()
    msg_erp = str(corpo.get("mensagem") or "").strip()
    detalhes = corpo.get("detalhes") if isinstance(corpo.get("detalhes"), dict) else {}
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
        self.destino = hashlib.sha256(json.dumps([self.base_url, conector_id, self.modo_api]).encode()).hexdigest()

    def _exigir_rest(self, operacao: str) -> None:
        if self.modo_api != config.MODO_REST_V1:
            raise ErroModoApi(
                f"{operacao} requer o modo API REST (/v1). Ative 'API REST (/v1)' na aba Empresa."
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
            "Authorization": f"Bearer {self.chave}",
            "X-Macuxi-Conector-Id": self.conector_id,
            "Content-Type": "application/json",
            "User-Agent": f"macuxifdv-simulador/{VERSAO_SIMULADOR}",
        }
        if idem:
            cab["Idempotency-Key"] = idem
        if cabecalhos_extras:
            cab.update(cabecalhos_extras)
        for tentativa in range(1, 5):
            req = urllib.request.Request(self.base + caminho, data=dados, headers=cab, method=metodo)
            try:
                with urllib.request.urlopen(req, timeout=self.tempo_limite) as r:
                    bruto = r.read().decode("utf-8").strip()
                    cab_resp = dict(r.headers.items()) if getattr(r, "headers", None) else {}
                    return Resposta(r.status, json.loads(bruto) if bruto else None, cab_resp)
            except urllib.error.HTTPError as e:
                cab_resp = dict(e.headers.items()) if getattr(e, "headers", None) else {}
                try:
                    bruto = e.read().decode("utf-8").strip()
                    return Resposta(e.code, json.loads(bruto) if bruto else None, cab_resp)
                except ValueError:
                    return Resposta(e.code, None, cab_resp)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if tentativa == 4:
                    raise ErroRede(f"sem conexão com o ERP ({type(e).__name__}: {getattr(e, 'reason', e)})") from None
                time.sleep(2 ** tentativa)
        raise ErroRede("sem conexão com o ERP")

    # --------------------------------------------------------------------------------------------- Fluxo 1: Lotes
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
        produto_external_id: str | None = None,
    ) -> Resposta:
        self._exigir_rest("Criação unitária (POST)")
        self._bloquear_escrita_fiscal(cadastro)
        prod_ext = produto_external_id or (str(payload.get("produto_external_id") or "") if cadastro == "produto_unidade" else None)
        caminho = k.caminho_unitario(cadastro, None, produto_external_id=prod_ext)
        recurso = k.recurso_rest(cadastro)
        chave_idem = idem or f"sim-post-{recurso}-{uuid4().hex}"
        return self._chamar("POST", caminho, payload, idem=chave_idem)

    def atualizar_parcial(
        self,
        cadastro: str,
        external_id: str,
        payload: dict,
        produto_external_id: str | None = None,
    ) -> Resposta:
        self._exigir_rest("Atualização parcial (PATCH)")
        self._bloquear_escrita_fiscal(cadastro)
        caminho = k.caminho_unitario(cadastro, external_id, produto_external_id=produto_external_id)
        return self._chamar("PATCH", caminho, payload)

    def upsert_unitario(
        self,
        cadastro: str,
        external_id: str,
        payload: dict,
        produto_external_id: str | None = None,
    ) -> Resposta:
        self._exigir_rest("Upsert unitário (PUT)")
        self._bloquear_escrita_fiscal(cadastro)
        caminho = k.caminho_unitario(cadastro, external_id, produto_external_id=produto_external_id)
        return self._chamar("PUT", caminho, payload)

    def inativar_unitario(
        self,
        cadastro: str,
        external_id: str,
        produto_external_id: str | None = None,
    ) -> Resposta:
        self._exigir_rest("Inativação lógica (DELETE)")
        self._bloquear_escrita_fiscal(cadastro)
        caminho = k.caminho_unitario(cadastro, external_id, produto_external_id=produto_external_id)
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

    # --------------------------------------------------------------------------------------------- Fluxo 3: Mão dupla
    def listar_delta(
        self,
        recurso: str,
        alterado_desde: str | None = None,
        cursor: str | None = None,
        incluir_inativos: bool = True,
        limite: int = 500,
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
        qs = urllib.parse.urlencode(params)
        return self._chamar("GET", f"/{recurso}?{qs}")

    # --------------------------------------------------------------------------------------------- Diagnóstico
    def testar_permissoes(self) -> dict:
        """Valida sinal de vida e sonda permissões de leitura nos 10 cadastros + 3 recursos de retorno."""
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

    testar_conexao_e_permissoes = testar_permissoes


# Alias retrocompatível com o código e testes anteriores
ClienteEntrada = ClienteApi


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
        corpo = r.json if isinstance(r.json, dict) else {}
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

    def criar(
        self,
        cadastro: str,
        linha: dict[str, str],
        unidades: list[dict[str, str]] | None = None,
    ) -> tuple[bool, Resposta | None, ErroAmigavel | None, list[str]]:
        payload, erros = k.para_payload_unitario(cadastro, linha, unidades=unidades)
        if erros:
            return False, None, None, erros
        prod_ext = linha.get("produto_external_id") if cadastro == "produto_unidade" else None
        endpoint = f"POST /v1{k.caminho_unitario(cadastro, None, produto_external_id=prod_ext)}"
        r = self.cliente.criar_unitario(cadastro, payload, produto_external_id=prod_ext)
        ok, resp, err = self._registrar_resultado(cadastro, "unitario_post", endpoint, r, (200, 201), "criado", novas=1)
        return ok, resp, err, []

    def atualizar_parcial(
        self,
        cadastro: str,
        external_id: str,
        linha: dict[str, str],
        campos_alterados: set[str] | list[str] | tuple[str, ...],
        unidades: list[dict[str, str]] | None = None,
    ) -> tuple[bool, Resposta | None, ErroAmigavel | None, list[str]]:
        payload, erros = k.para_payload_unitario(cadastro, linha, campos_alterados=campos_alterados, unidades=unidades)
        if erros:
            return False, None, None, erros
        prod_ext = linha.get("produto_external_id") if cadastro == "produto_unidade" else None
        endpoint = f"PATCH /v1{k.caminho_unitario(cadastro, external_id, produto_external_id=prod_ext)}"
        r = self.cliente.atualizar_parcial(cadastro, external_id, payload, produto_external_id=prod_ext)
        ok, resp, err = self._registrar_resultado(cadastro, "unitario_patch", endpoint, r, (200,), "atualizado", atualizadas=1)
        return ok, resp, err, []

    def upsert(
        self,
        cadastro: str,
        linha: dict[str, str],
        unidades: list[dict[str, str]] | None = None,
    ) -> tuple[bool, Resposta | None, ErroAmigavel | None, list[str]]:
        payload, erros = k.para_payload_unitario(cadastro, linha, unidades=unidades)
        if erros:
            return False, None, None, erros
        external_id = (linha.get("external_id") or "").strip()
        prod_ext = linha.get("produto_external_id") if cadastro == "produto_unidade" else None
        endpoint = f"PUT /v1{k.caminho_unitario(cadastro, external_id, produto_external_id=prod_ext)}"
        r = self.cliente.upsert_unitario(cadastro, external_id, payload, produto_external_id=prod_ext)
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
        produto_external_id: str | None = None,
    ) -> tuple[bool, Resposta, ErroAmigavel | None]:
        endpoint = f"DELETE /v1{k.caminho_unitario(cadastro, external_id, produto_external_id=produto_external_id)}"
        r = self.cliente.inativar_unitario(cadastro, external_id, produto_external_id=produto_external_id)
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
    parar_acima_de: float = 0.10  # fração de linhas com erro que para o cadastro (e os que dependem dele)
    espera_lote_s: float = 3.0
    tempo_max_lote_s: float = 1200.0
    cancelado: bool = field(default=False)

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
                endpoint = f"GET /v1/lotes/{lote_id}"
                erro = self._notificar_erro(r, cad, "lote", endpoint) if cad else explicar_resposta(r, endpoint=endpoint)
                return {"lote_id": lote_id, "status": "consulta_recusada", "detalhe": erro.mensagem, "http_status": r.status}
            if r.status == 200 and isinstance(r.json, dict) and r.json.get("status") in STATUS_FINAIS_LOTE:
                res = dict(r.json)
                res.setdefault("http_status", 200)
                return res
            time.sleep(self.espera_lote_s)
        return {"lote_id": lote_id, "status": "tempo_esgotado"}

    def _sincronizar(self, cad: str, modo: str = "delta", sessao_id: str | None = None) -> tuple[int, bool]:
        enviados = 0
        destino = self.cliente.destino
        rotulo = k.ROTULOS[cad]
        endpoint_lote = self._endpoint_lote(cad)
        parte = 0
        sessao_atual = sessao_id or (str(uuid4()) if modo == "completo" else None)

        while not self.cancelado:
            envio = self.banco.ler_envio(destino, cad)
            if envio is None or envio.corpo is None:
                if modo == "completo":
                    cursor = None if parte == 0 else self._ultimo_cursor_enviado
                else:
                    r = self.cliente.cursor(cad)
                    if r.status != 200:
                        endpoint_cur = f"GET {getattr(self.cliente, 'prefixo', '/v1')}/cursores/{k.recurso_cursor(cad)}"
                        erro = self._notificar_erro(r, cad, "ler", endpoint_cur)
                        self.aviso(f"{rotulo}: {erro.mensagem}")
                        return enviados, True
                    cursor = (r.json or {}).get("cursor")
                linhas = self.banco.delta(cad, cursor)
                if not linhas:
                    break
                regs, invalidas = [], 0
                for ln in linhas:
                    reg, erros = k.para_registro(cad, ln)
                    if erros:
                        invalidas += 1
                    else:
                        regs.append(reg)
                if invalidas:
                    self.aviso(f"{rotulo}: {invalidas} linha(s) fora do formato; corrija na aba Dados (botão Conferir) e envie de novo")
                    return enviados, True
                sessao = None
                if modo == "completo":
                    parte += 1
                    restantes = self.banco.pendentes(cad, {"alterado_em": linhas[-1]["alterado_em"], "external_id": linhas[-1]["external_id"]})
                    sessao = {"id": sessao_atual, "parte": parte, "ultimo": restantes == 0}
                    self._ultimo_cursor_enviado = {"alterado_em": linhas[-1]["alterado_em"], "external_id": linhas[-1]["external_id"]}
                corpo = k.envelope(cad, regs, cursor, modo=modo, sessao=sessao)
                # A hora muda a cada rodada. Para reconhecer um delta já recusado, compare os demais campos.
                dados_delta = {campo: valor for campo, valor in corpo.items() if campo != "enviado_em"}
                impressao = hashlib.sha256(json.dumps(dados_delta, sort_keys=True).encode()).hexdigest()
                if envio is not None and envio.recusado and envio.impressao == impressao:
                    self.aviso(f"{rotulo}: o mesmo delta já foi recusado; confira o erro anterior e corrija os registros antes de reenviar")
                    return enviados, True
                novo_envio = EnvioLote(f"sim-{cad}-{uuid4().hex}", impressao, corpo)
                if not self.banco.preparar_envio(destino, cad, novo_envio, envio):
                    continue
                envio = novo_envio

            if self.cancelado:
                break
            corpo = envio.corpo
            assert corpo is not None
            operacao = self._operacao_lote(str(corpo.get("modo") or "delta"))
            lote_id = envio.lote_id
            if lote_id is None:
                p = self.cliente.enviar(corpo, envio.chave)
                if p.status != 202:
                    if p.status in (400, 409, 422):
                        self.banco.encerrar_envio(destino, cad, envio, recusado=p.status == 409)
                    erro = self._notificar_erro(p, cad, "lote", endpoint_lote)
                    self.aviso(f"{rotulo}: {erro.mensagem}")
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
                self.aviso(
                    f"{rotulo}: lote {lote_id[:8]} aguardando_confirmacao (trava 30% · "
                    f"{candidatos} candidatos · {percentual}% · expira em {expira_em}). "
                    f"Confirme na aba Histórico ou em Plataforma › Integração."
                )
                return enviados, True

            self.aviso(
                f"{rotulo}: lote {lote_id[:8]} {estado} · novas {c.get('novas', 0)} · atualizadas {c.get('atualizadas', 0)}"
                f" · iguais {c.get('inalteradas', 0)} · antigas {c.get('obsoletas', 0)} · com erro {c.get('com_erro', 0)}"
            )
            if estado in ("cancelado_no_simulador", "tempo_esgotado", "consulta_recusada"):
                self.banco.registrar_lote(cad, res)
                if estado == "consulta_recusada":
                    self.aviso(f"{rotulo}: {res['detalhe']}")
                return enviados, True

            novo_cursor = res.get("cursor")
            avancou = bool(novo_cursor and novo_cursor != corpo["cursor"])
            muitos_erros = (c.get("com_erro") or 0) / quantidade >= self.parar_acima_de
            permanente = any(not erro.get("reprocessavel") for erro in res.get("erros", []))
            recusado = estado != "falhou" and (permanente or estado == "concluido") and (muitos_erros or not avancou)
            self.banco.encerrar_envio(destino, cad, envio, recusado, res)
            if estado == "falhou" or muitos_erros:
                self.aviso(f"{rotulo}: parado (veja os erros na aba Histórico)")
                return enviados, True
            if not avancou and modo != "completo":
                self.aviso(f"{rotulo}: o cursor não avançou; parado")
                return enviados, True
            if modo == "completo" and (corpo.get("sessao") or {}).get("ultimo"):
                break
        return enviados, False

    def confirmar_inativacao_lote(self, lote_id: str, cadastro: str, token_confirmacao: str) -> tuple[bool, Resposta, ErroAmigavel | None]:
        """Confirma inativação suspensa pela trava de 30% (RN-INF-22)."""
        endpoint = f"POST /v1/lotes/{lote_id}/confirmar-inativacao"
        r = self.cliente.confirmar_inativacao(lote_id, token_confirmacao)
        if r.status in (200, 202):
            corpo = r.json if isinstance(r.json, dict) else {}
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
        for cad in cadastros or k.ORDEM:
            if self.cancelado:
                break
            if any(d in parados for d in k.DEPENDE.get(cad, [])):
                parados.add(cad)
                self.aviso(f"{k.ROTULOS[cad]}: pulado (um cadastro de que ele depende parou)")
                continue
            enviados, parou = self._sincronizar(cad, modo=modo, sessao_id=sessao_id)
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
    limite_pagina: int = 500
    cancelado: bool = field(default=False)

    def receber_recurso(self, recurso: str) -> dict:
        if recurso not in k.RECURSOS_RETORNO_ERP:
            raise ValueError(f"Recurso de retorno desconhecido: {recurso}")
        info = k.RECURSOS_RETORNO_ERP[recurso]
        tabela = str(info["tabela"])
        rotulo = str(info["rotulo"])
        endpoint = f"GET /v1/{recurso}"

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
        for rec in recursos or list(k.RECURSOS_RETORNO_ERP.keys()):
            if self.cancelado:
                break
            r = self.receber_recurso(rec)
            resumo[rec] = r
            if not r["ok"]:
                bloqueados.append(rec)
                if r.get("erro") is not None:
                    erros.append(r["erro"])
        return {"resumo": resumo, "bloqueados": bloqueados, "erros": erros}
