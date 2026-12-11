"""Configuração do simulador: dados da empresa e da integração (em `empresa.json`) e a chave da API (no cofre do Windows).

A chave nunca vai para o `empresa.json`: fica no Gerenciador de Credenciais do Windows (biblioteca `keyring`). Sem o
`keyring`, a chave vale só enquanto o programa estiver aberto.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlparse

SERVICO_COFRE = "MacuxiFDV-Simulador"
MODO_REST_V1 = "rest_v1"
MODO_ENTRADA_LEGADO = "entrada_legado"
MODOS_API = (MODO_REST_V1, MODO_ENTRADA_LEGADO)
PASTA_BAP_CENTRAL_PADRAO = ""
REPO_BAP_CENTRAL_PADRAO = ""
SUBDOMINIO_PADRAO = "thathyany"
DOMINIO_BASE_PADRAO = "macuxifdv.com.br"

try:  # pragma: no cover - depende do sistema
    import keyring  # type: ignore
except Exception:  # noqa: BLE001
    keyring = None


def normalizar_subdominio(texto: str, padrao: str = SUBDOMINIO_PADRAO) -> str:
    """Normaliza o slug de subdomínio da empresa (ex.: 'Thathyany Auto Peças' -> 'thathyany-auto-pecas')."""
    sem_acento = "".join(
        ch for ch in unicodedata.normalize("NFKD", texto or "") if not unicodedata.combining(ch)
    )
    bruto = sem_acento.strip().lower()
    slug = re.sub(r"[^a-z0-9-]+", "-", bruto)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")[:32].strip("-")
    return slug or padrao


def formatar_cnpj(valor: str) -> str:
    """Formata 14 dígitos em 00.000.000/0000-00 (devolve o original se não tiver 14 dígitos)."""
    d = re.sub(r"\D", "", valor or "")
    if len(d) != 14:
        return (valor or "").strip()
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"


def host_erp(erp_url: str) -> str:
    """Retorna o hostname limpo da URL do ERP (ex.: erp.macuxifdv.com.br)."""
    alvo = (erp_url or "").strip()
    if alvo and "://" not in alvo:
        alvo = f"https://{alvo}"
    return (urlparse(alvo).hostname or "").strip().lower() or f"erp.{DOMINIO_BASE_PADRAO}"


def dominio_base_ambiente(erp_url: str) -> str:
    """Extrai o domínio raiz do ambiente (ex.: https://erp.macuxifdv.com.br -> macuxifdv.com.br)."""
    alvo = (erp_url or "").strip()
    if alvo and "://" not in alvo:
        alvo = f"https://{alvo}"
    host = (urlparse(alvo).hostname or "").strip().lower()
    if not host:
        return DOMINIO_BASE_PADRAO
    for pref in ("erp.", "fdv.", "api.", "bko.", "mail.", "biblioteca."):
        if host.startswith(pref) and len(host) > len(pref):
            return host[len(pref):]
    return host


def dominio_empresa(subdominio: str, erp_url: str = "") -> str:
    """Monta o domínio de login/e-mail da empresa (<subdominio>.macuxifdv.com.br)."""
    return f"{normalizar_subdominio(subdominio)}.{dominio_base_ambiente(erp_url)}"


def links_ambiente(erp_url: str) -> dict[str, str]:
    """Deriva os 4 endereços oficiais do ambiente atual a partir da URL do ERP."""
    alvo = (erp_url or "").strip().rstrip("/")
    parsed = urlparse(alvo if "://" in alvo else f"https://{alvo}") if alvo else None
    esquema = (parsed.scheme if parsed and parsed.scheme in ("http", "https") else "https")
    base = dominio_base_ambiente(erp_url)
    url_erp = alvo if (parsed and parsed.hostname) else f"{esquema}://erp.{base}"
    return {
        "erp": url_erp,
        "fdv": f"{esquema}://fdv.{base}",
        "biblioteca": f"{esquema}://biblioteca.{base}",
        "mail": f"{esquema}://mail.{base}",
    }


def pasta_programa() -> Path:
    """Pasta do .exe (instalado) ou a raiz do repositório (rodando pelo Python)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def pasta_dados() -> Path:
    base = Path(os.environ.get("APPDATA") or Path.home() / ".config")
    p = base / "MacuxiFDV-Simulador"
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass
class Empresa:
    # empresa conectada (puxada automaticamente do ERP pela chave da API)
    razao_social: str = ""
    nome_fantasia: str = ""
    cnpj: str = ""
    subdominio_empresa: str = ""
    codigo_empresa_erp: str = ""
    cidade: str = ""
    uf: str = ""
    filiais_erp: int = 0
    empresa_conectada: bool = False
    # integração (sempre API REST /v1 na interface; modo_api mantido só por retrocompatibilidade)
    erp_url: str = "https://erp.macuxifdv.com.br"
    conector_id: str = "bancocliente"
    modo_api: str = MODO_REST_V1
    envio_automatico: bool = False
    intervalo_min: int = 15
    pasta_mockup: str = ""
    pasta_bap_central: str = PASTA_BAP_CENTRAL_PADRAO
    repo_bap_central: str = REPO_BAP_CENTRAL_PADRAO
    empresas_salvas: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.modo_api not in MODOS_API:
            self.modo_api = MODO_REST_V1
        self.envio_automatico = bool(self.envio_automatico)
        self.empresa_conectada = bool(self.empresa_conectada)
        try:
            self.filiais_erp = max(0, int(self.filiais_erp or 0))
        except (TypeError, ValueError):
            self.filiais_erp = 0
        if self.subdominio_empresa or self.nome_fantasia or self.razao_social:
            self.subdominio_empresa = normalizar_subdominio(
                self.subdominio_empresa or self.nome_fantasia or self.razao_social
            )
        if not isinstance(self.empresas_salvas, list):
            self.empresas_salvas = []

    @property
    def pasta_csv(self) -> Path:
        return Path(self.pasta_mockup) if self.pasta_mockup else pasta_programa() / "mockup-data"


def chave_perfil_empresa(erp_url: str, conector_id: str, cnpj: str = "") -> str:
    """Identificador estável do perfil salvo no cofre local (sem conter segredos)."""
    cnpj_limpo = re.sub(r"\D", "", cnpj or "")
    host = host_erp(erp_url)
    con = (conector_id or "bancocliente").strip()
    return f"{con}@{host}#{cnpj_limpo}" if cnpj_limpo else f"{con}@{host}"


def destino_api(erp_url: str, conector_id: str, modo_api: str) -> str:
    return hashlib.sha256(json.dumps([erp_url.rstrip("/"), conector_id, modo_api]).encode()).hexdigest()


def chave_banco_perfil(empresa: Empresa) -> str:
    """O destino inclui a URL completa e distingue perfis confirmados de rascunhos."""
    identidade = (re.sub(r"\D", "", empresa.cnpj) or "confirmado") if empresa.empresa_conectada else "rascunho"
    return destino_api(empresa.erp_url, empresa.conector_id, identidade)


def chave_perfil_salvo(item: dict) -> str:
    identidade = re.sub(r"\D", "", str(item.get("cnpj") or "")) or "confirmado"
    return destino_api(str(item.get("erp_url") or ""), str(item.get("conector_id") or ""), identidade)


def destino_legado_atribuivel(empresa: Empresa) -> str | None:
    # Configuração com mais de uma empresa nunca comprova a origem de um SQLite compartilhado.
    if not empresa.empresa_conectada or not empresa.cnpj or len(empresa.empresas_salvas) != 1:
        return None
    salvo = empresa.empresas_salvas[0]
    if not isinstance(salvo, dict):
        return None
    perfil = (empresa.erp_url.rstrip("/"), empresa.conector_id, re.sub(r"\D", "", empresa.cnpj))
    if perfil != (
        str(salvo.get("erp_url") or "").rstrip("/"),
        salvo.get("conector_id"),
        re.sub(r"\D", "", str(salvo.get("cnpj") or "")),
    ):
        return None
    return destino_api(empresa.erp_url, empresa.conector_id, MODO_REST_V1)


def registrar_empresa_salva(e: Empresa) -> str:
    """Salva/atualiza a empresa conectada atual na lista local `empresas_salvas` (sem gravar chave da API)."""
    item = {
        "razao_social": e.razao_social,
        "nome_fantasia": e.nome_fantasia,
        "cnpj": re.sub(r"\D", "", e.cnpj or ""),
        "subdominio_empresa": e.subdominio_empresa,
        "cidade": e.cidade,
        "uf": e.uf,
        "filiais_erp": int(e.filiais_erp or 0),
        "erp_url": e.erp_url,
        "conector_id": e.conector_id,
        "pasta_mockup": e.pasta_mockup,
    }
    perfil_id = chave_perfil_salvo(item)
    item["id"] = perfil_id
    restantes = [p for p in (e.empresas_salvas or []) if isinstance(p, dict) and chave_perfil_salvo(p) != perfil_id]
    e.empresas_salvas = [item, *restantes][:20]
    return perfil_id


def rotulo_empresa_salva(item: dict) -> str:
    """Texto amigável de um perfil para o dropdown local de empresas conectadas."""
    nome = str(item.get("nome_fantasia") or item.get("razao_social") or item.get("conector_id") or "Empresa").strip()
    cnpj_fmt = formatar_cnpj(str(item.get("cnpj") or ""))
    con = str(item.get("conector_id") or "").strip()
    partes = [nome]
    if cnpj_fmt:
        partes.append(cnpj_fmt)
    if con:
        partes.append(con)
    return " · ".join(partes)


def carregar() -> Empresa:
    arq = pasta_dados() / "empresa.json"
    if arq.exists():
        dados = json.loads(arq.read_text(encoding="utf-8"))
        campos = Empresa.__dataclass_fields__
        filtrados = {a: b for a, b in dados.items() if a in campos}
        if not filtrados.get("subdominio_empresa") and (filtrados.get("nome_fantasia") or filtrados.get("razao_social")):
            filtrados["subdominio_empresa"] = normalizar_subdominio(
                str(filtrados.get("nome_fantasia") or filtrados.get("razao_social") or SUBDOMINIO_PADRAO)
            )
        if filtrados.get("modo_api") not in MODOS_API:
            filtrados["modo_api"] = MODO_REST_V1
        return Empresa(**filtrados)
    return Empresa()


def salvar(e: Empresa) -> None:
    if e.modo_api not in MODOS_API:
        e.modo_api = MODO_REST_V1
    if e.subdominio_empresa or e.nome_fantasia or e.razao_social:
        e.subdominio_empresa = normalizar_subdominio(
            e.subdominio_empresa or e.nome_fantasia or e.razao_social
        )
    # Sanitiza perfis para jamais gravar chave no JSON (Regra 1)
    limpos = []
    for p in (e.empresas_salvas or []):
        if isinstance(p, dict):
            limpos.append({k_p: v_p for k_p, v_p in p.items() if "chave" not in str(k_p).lower() and "token" not in str(k_p).lower()})
    e.empresas_salvas = limpos
    (pasta_dados() / "empresa.json").write_text(json.dumps(asdict(e), ensure_ascii=False, indent=2), encoding="utf-8")


_chave_memoria: dict[str, str] = {}


def ler_chave(conector_id: str, perfil_id: str = "") -> str:
    chaves_busca = [c for c in (perfil_id, conector_id) if c]
    if keyring:
        for chave_ref in chaves_busca:
            try:
                valor = keyring.get_password(SERVICO_COFRE, chave_ref)
                if valor:
                    return valor
            except Exception:  # noqa: BLE001
                pass
    for chave_ref in chaves_busca:
        if _chave_memoria.get(chave_ref):
            return _chave_memoria[chave_ref]
    return ""


def gravar_chave(conector_id: str, chave: str, perfil_id: str = "") -> bool:
    """Devolve True quando a chave ficou no cofre do Windows; False quando ficou só na memória."""
    alvos = [c for c in dict.fromkeys([conector_id, perfil_id]) if c]
    ok_cofre = True
    for alvo in alvos:
        _chave_memoria[alvo] = chave
        if keyring:
            try:
                keyring.set_password(SERVICO_COFRE, alvo, chave)
            except Exception:  # noqa: BLE001
                ok_cofre = False
        else:
            ok_cofre = False
    return ok_cofre


def remover_chave(conector_id: str, perfil_id: str = "") -> bool:
    """Remove a chave do cofre do Windows (keyring) e da memória."""
    alvos = [c for c in dict.fromkeys([conector_id, perfil_id]) if c]
    ok = True
    for alvo in alvos:
        _chave_memoria.pop(alvo, None)
        if keyring:
            try:
                keyring.delete_password(SERVICO_COFRE, alvo)
            except Exception:  # noqa: BLE001
                ok = False
    return ok


def prefixo(chave: str) -> str:
    """Exibe apenas os 8 primeiros caracteres da chave (Regra 1)."""
    return (chave[:8] + "••••••••") if chave else "(sem chave)"
