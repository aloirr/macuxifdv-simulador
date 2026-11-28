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
    intervalo_min: int = 15
    pasta_mockup: str = ""

    @property
    def pasta_csv(self) -> Path:
        return Path(self.pasta_mockup) if self.pasta_mockup else pasta_programa() / "mockup-data"


def carregar() -> Empresa:
    arq = pasta_dados() / "empresa.json"
    if arq.exists():
        dados = json.loads(arq.read_text(encoding="utf-8"))
        campos = Empresa.__dataclass_fields__
        return Empresa(**{a: b for a, b in dados.items() if a in campos})
    return Empresa()


def salvar(e: Empresa) -> None:
    (pasta_dados() / "empresa.json").write_text(json.dumps(asdict(e), ensure_ascii=False, indent=2), encoding="utf-8")


_chave_memoria: dict[str, str] = {}


def ler_chave(conector_id: str) -> str:
    if keyring:
        try:
            return keyring.get_password(SERVICO_COFRE, conector_id) or ""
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


def prefixo(chave: str) -> str:
    return (chave[:8] + "…") if chave else "(sem chave)"
