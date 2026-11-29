# Executar somente em Windows descartável, com o ZIP externo do artefato 15285453112.
param([Parameter(Mandatory)][string]$Artefato)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'Requer Windows.' }
$sha = (Get-FileHash -LiteralPath $Artefato -Algorithm SHA256).Hash.ToLowerInvariant()
if ($sha -ne '89bd254a17d620db8773da7011c38f2332641ab15908c32d5e21d0814834e6c5') { throw 'Artefato divergente.' }
$raiz = Join-Path ([IO.Path]::GetTempPath()) ('t0057-' + [guid]::NewGuid())
$anterior = $env:APPDATA
$exe = Join-Path $raiz 'pacote/MacuxiSimulador.exe'
try {
    Expand-Archive -LiteralPath $Artefato -DestinationPath (Join-Path $raiz 'artefato')
    Expand-Archive -LiteralPath (Join-Path $raiz 'artefato/MacuxiSimulador-windows.zip') -DestinationPath (Join-Path $raiz 'pacote')
    $env:APPDATA = Join-Path $raiz 'perfil'
    $banco = Join-Path $env:APPDATA 'MacuxiFDV-Simulador/banco_cliente.sqlite3'
    Start-Process -FilePath $exe -WorkingDirectory (Split-Path $exe)
    $limite = (Get-Date).AddSeconds(90)
    do {
        Start-Sleep -Milliseconds 500
        $janela = Get-Process -Name MacuxiSimulador -ErrorAction SilentlyContinue |
            Where-Object { $_.Path -eq $exe -and $_.MainWindowTitle -like 'Macuxi FDV*Simulador do banco do cliente*' }
        if ($janela -and (Test-Path -LiteralPath $banco)) {
            Write-Output "Executável abriu a janela e criou SQLite no perfil descartável. SHA256 $sha."
            return
        }
    } while ((Get-Date) -lt $limite)
    throw 'Janela ou SQLite não observados no prazo.'
} finally {
    Get-Process -Name MacuxiSimulador -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | Stop-Process -Force
    $env:APPDATA = $anterior
}
