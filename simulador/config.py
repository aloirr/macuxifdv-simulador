"""Configuração do simulador: dados da empresa e da integração (em `empresa.json`) e a chave da API (no cofre do Windows).

A chave nunca vai para o `empresa.json`: fica no Gerenciador de Credenciais do Windows (biblioteca `keyring`). Sem o
`keyring`, a chave vale só enquanto o programa estiver aberto.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

SERVICO_COFRE = "MacuxiFDV-Simulador"
MODO_REST_V1 = "rest_v1"
MODO_ENTRADA_LEGADO = "entrada_legado"
MODOS_API = (MODO_REST_V1, MODO_ENTRADA_LEGADO)
PASTA_BAP_CENTRAL_PADRAO = r"C:\repositorios\bapcentral" if os.name == "nt" else ""
REPO_BAP_CENTRAL_PADRAO = "https://github.com/aloirr/bapcentral.git"

try:  # pragma: no cover - depende do sistema
    import keyring  # type: ignore
except Exception:  # noqa: BLE001
    keyring = None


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
    # empresa simulada (o "cliente" do ERP)
    razao_social: str = "Thathyany Autopecas Ltda (simulada)"
    nome_fantasia: str = "Thathyany Autopecas"
    cnpj: str = "11222333000181"
    codigo_empresa_erp: str = "AM2808"
    cidade: str = "Manaus"
    uf: str = "AM"
    # integração
    erp_url: str = "https://erp.macuxifdv.com.br"
    conector_id: str = "bancocliente"
    modo_api: str = MODO_REST_V1
    envio_automatico: bool = False
    intervalo_min: int = 15
    pasta_mockup: str = ""
    pasta_bap_central: str = PASTA_BAP_CENTRAL_PADRAO
    repo_bap_central: str = REPO_BAP_CENTRAL_PADRAO

    def __post_init__(self) -> None:
        if self.modo_api not in MODOS_API:
            self.modo_api = MODO_REST_V1
        self.envio_automatico = bool(self.envio_automatico)

    @property
    def pasta_csv(self) -> Path:
        return Path(self.pasta_mockup) if self.pasta_mockup else pasta_programa() / "mockup-data"


def carregar() -> Empresa:
    arq = pasta_dados() / "empresa.json"
    if arq.exists():
        dados = json.loads(arq.read_text(encoding="utf-8"))
        campos = Empresa.__dataclass_fields__
        filtrados = {a: b for a, b in dados.items() if a in campos}
        if filtrados.get("modo_api") not in MODOS_API:
            filtrados["modo_api"] = MODO_REST_V1
        return Empresa(**filtrados)
    return Empresa()


def salvar(e: Empresa) -> None:
    if e.modo_api not in MODOS_API:
        e.modo_api = MODO_REST_V1
    (pasta_dados() / "empresa.json").write_text(json.dumps(asdict(e), ensure_ascii=False, indent=2), encoding="utf-8")


_chave_memoria: dict[str, str] = {}


def ler_chave(conector_id: str) -> str:
    if keyring:
        try:
            valor = keyring.get_password(SERVICO_COFRE, conector_id)
            if valor:
                return valor
        except Exception:  # noqa: BLE001
            pass
    return _chave_memoria.get(conector_id, "")


def gravar_chave(conector_id: str, chave: str) -> bool:
    """Devolve True quando a chave ficou no cofre do Windows; False quando ficou só na memória."""
    _chave_memoria[conector_id] = chave
    if keyring:
        try:
            keyring.set_password(SERVICO_COFRE, conector_id, chave)
            return True
        except Exception:  # noqa: BLE001
            return False
    return False


def remover_chave(conector_id: str) -> bool:
    """Remove a chave do cofre do Windows (keyring) e da memória."""
    _chave_memoria.pop(conector_id, None)
    if keyring:
        try:
            keyring.delete_password(SERVICO_COFRE, conector_id)
            return True
        except Exception:  # noqa: BLE001
            return False
    return True


def prefixo(chave: str) -> str:
    """Exibe apenas os 8 primeiros caracteres da chave (Regra 1)."""
    return (chave[:8] + "••••••••") if chave else "(sem chave)"
