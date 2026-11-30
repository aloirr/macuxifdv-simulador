"""Ponto de entrada (é este arquivo que o PyInstaller empacota)."""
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
