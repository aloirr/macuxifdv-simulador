"""Ponto de entrada: roda pelo Python (pacote sem .exe) ou empacotado pelo PyInstaller."""
import sys
from pathlib import Path

# Pacote Python (sem .exe): as bibliotecas (keyring, truststore) vêm prontas na pasta "bibliotecas", sem pip nem internet.
_BIBLIOTECAS = Path(__file__).resolve().parent / "bibliotecas"
if _BIBLIOTECAS.is_dir():
    sys.path.insert(0, str(_BIBLIOTECAS))

try:
    # Usa os certificados do Windows (como o navegador): numa rede de empresa com inspeção de HTTPS,
    # o certificado do proxy está no Windows e não no Python, e sem isto a conexão com o ERP falha.
    import truststore
    truststore.inject_into_ssl()
except Exception:  # noqa: BLE001 - sem truststore, segue com os certificados do Python
    pass

from simulador.app import main

if __name__ == "__main__":
    main()
