"""Cliente HTTP da /v1/entrada do Macuxi ERP e o sincronizador (delta por cursor, um lote por vez).

A chave nunca vai a log nem a tela: só o prefixo (8 caracteres). As mensagens de erro do ERP não ecoam o corpo.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable
from uuid import uuid4

from . import contrato as k
from .banco import Banco, EnvioLote

VERSAO_SIMULADOR = "1.0.4"


@dataclass
class Resposta:
    status: int
    json: dict | None


class ErroRede(Exception):
    pass


class ClienteEntrada:
    def __init__(self, base_url: str, conector_id: str, chave: str, tempo_limite: int = 120):
        self.base = base_url.rstrip("/") + k.PREFIXO
        self.conector_id = conector_id
        self.chave = chave
        self.tempo_limite = tempo_limite
        # O ERP vincula o conector à empresa mesmo quando a credencial é trocada.
        self.destino = hashlib.sha256(json.dumps([self.base, conector_id]).encode()).hexdigest()

    def _chamar(self, metodo: str, caminho: str, corpo: dict | None = None, idem: str | None = None) -> Resposta:
        dados = json.dumps(corpo, ensure_ascii=False).encode("utf-8") if corpo is not None else None
        cab = {"Authorization": f"Bearer {self.chave}", "X-Macuxi-Conector-Id": self.conector_id,
               "Content-Type": "application/json", "User-Agent": f"macuxifdv-simulador/{VERSAO_SIMULADOR}"}
        if idem:
            cab["Idempotency-Key"] = idem
        for tentativa in range(1, 5):
            req = urllib.request.Request(self.base + caminho, data=dados, headers=cab, method=metodo)
            try:
                with urllib.request.urlopen(req, timeout=self.tempo_limite) as r:
                    texto = r.read().decode("utf-8") or "null"
                    return Resposta(r.status, json.loads(texto))
            except urllib.error.HTTPError as e:
                try:
                    return Resposta(e.code, json.loads(e.read().decode("utf-8") or "null"))
                except ValueError:
                    return Resposta(e.code, None)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if tentativa == 4:
                    raise ErroRede(f"sem conexão com o ERP ({type(e).__name__}: {getattr(e, 'reason', e)})") from None
                time.sleep(2 ** tentativa)
        raise ErroRede("sem conexão com o ERP")

    def sinal(self) -> Resposta:
        return self._chamar("POST", "/sinal", {"versao_contrato": k.VERSAO_CONTRATO, "conector_id": self.conector_id,
                                               "versao_conector": VERSAO_SIMULADOR, "em": k.agora_utc(), "fila": [], "entidades": []})

    def cursor(self, cadastro: str) -> Resposta:
        return self._chamar("GET", f"/cursores/{cadastro}")

    def enviar(self, corpo: dict, idem: str) -> Resposta:
        return self._chamar("POST", "/lotes", corpo, idem)

    def lote(self, lote_id: str, limite_erros: int = 100) -> Resposta:
        return self._chamar("GET", f"/lotes/{lote_id}?limite_erros={limite_erros}")


def explicar(r: Resposta) -> str:
    """Texto curto para a tela a partir do código HTTP (sem ecoar corpo nem chave)."""
    cod = (r.json or {}).get("codigo", "") if isinstance(r.json, dict) else ""
    msg = (r.json or {}).get("mensagem", "") if isinstance(r.json, dict) else ""
    dicas = {401: "chave ou código do conector errado (ou chave revogada)", 403: "empresa inativa ou módulo cadastros sem licença",
             404: "não encontrado", 409: "Idempotency-Key repetida com outro corpo", 422: "o ERP recusou o lote",
             429: "muitas tentativas: espere alguns minutos", 503: "a entrada do ERP está fora do ar"}
    return f"HTTP {r.status} {cod} {msg}".strip() + (f" — {dicas[r.status]}" if r.status in dicas else "")


@dataclass
class Sincronizador:
    """Envia o delta de cada cadastro, em ordem de dependência, esperando cada lote concluir."""
    banco: Banco
    cliente: ClienteEntrada
    aviso: Callable[[str], None] = print
    parar_acima_de: float = 0.10  # fração de linhas com erro que para o cadastro (e os que dependem dele)
    espera_lote_s: float = 3.0
    tempo_max_lote_s: float = 1200.0
    cancelado: bool = field(default=False)

    def _esperar(self, lote_id: str) -> dict:
        inicio = time.monotonic()
        while time.monotonic() - inicio < self.tempo_max_lote_s:
            if self.cancelado:
                return {"lote_id": lote_id, "status": "cancelado_no_simulador"}
            r = self.cliente.lote(lote_id)
            if r.status in (401, 403, 404):
                return {"lote_id": lote_id, "status": "consulta_recusada", "detalhe": explicar(r)}
            if r.status == 200 and isinstance(r.json, dict) and r.json.get("status") in ("concluido", "concluido_com_erros", "falhou"):
                return r.json
            time.sleep(self.espera_lote_s)
        return {"lote_id": lote_id, "status": "tempo_esgotado"}

    def _sincronizar(self, cad: str) -> tuple[int, bool]:
        enviados = 0
        destino = self.cliente.destino
        rotulo = k.ROTULOS[cad]
        while not self.cancelado:
            envio = self.banco.ler_envio(destino, cad)
            if envio is None or envio.corpo is None:
                r = self.cliente.cursor(cad)
                if r.status != 200:
                    self.aviso(f"{rotulo}: {explicar(r)}")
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
                corpo = k.envelope(cad, regs, cursor)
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
            lote_id = envio.lote_id
            if lote_id is None:
                p = self.cliente.enviar(corpo, envio.chave)
                if p.status != 202:
                    if p.status in (400, 409, 422):
                        self.banco.encerrar_envio(destino, cad, envio, recusado=p.status == 409)
                    self.aviso(f"{rotulo}: {explicar(p)}")
                    return enviados, True
                lote_id = p.json.get("lote_id") if isinstance(p.json, dict) else None
                if not isinstance(lote_id, str) or not lote_id:
                    raise ErroRede("O ERP aceitou o envio sem informar o ID do lote")
                self.banco.confirmar_envio(destino, cad, envio.chave, lote_id)

            res = self._esperar(lote_id)
            estado = res["status"]
            c = res.get("contagens") or {}
            quantidade = len(corpo["registros"])
            enviados += quantidade
            self.aviso(f"{rotulo}: lote {lote_id[:8]} {estado} · novas {c.get('novas', 0)} · atualizadas {c.get('atualizadas', 0)}"
                       f" · iguais {c.get('inalteradas', 0)} · antigas {c.get('obsoletas', 0)} · com erro {c.get('com_erro', 0)}")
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
            if not avancou:
                self.aviso(f"{rotulo}: o cursor não avançou; parado")
                return enviados, True
        return enviados, False

    def rodada(self, cadastros: list[str] | None = None) -> dict:
        parados: set[str] = set()
        resumo: dict[str, dict] = {}
        for cad in cadastros or k.ORDEM:
            if self.cancelado:
                break
            if any(d in parados for d in k.DEPENDE.get(cad, [])):
                parados.add(cad)
                self.aviso(f"{k.ROTULOS[cad]}: pulado (um cadastro de que ele depende parou)")
                continue
            enviados, parou = self._sincronizar(cad)
            if parou:
                parados.add(cad)
            resumo[cad] = {"enviados": enviados}
        return {"resumo": resumo, "parados": sorted(parados)}
