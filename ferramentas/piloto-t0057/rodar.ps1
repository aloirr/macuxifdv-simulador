$ErrorActionPreference = 'Stop'
$env:PILOTO_DIR = $PSScriptRoot
$env:PILOTO_ZIP = (Resolve-Path artefato.zip).Path
$pg = Get-ChildItem "$env:ProgramFiles/PostgreSQL/*/bin/initdb.exe" | Sort-Object FullName -Descending | Select-Object -First 1
if (!$pg) { throw 'PostgreSQL indisponível no runner Windows.' }
$bin = $pg.Directory.FullName
$env:Path = "$bin;$env:Path"
$env:MACUXI_PG_HOST = '127.0.0.1'
$env:MACUXI_PG_PORTA = '55257'
$env:MACUXI_PG_ADMIN_USUARIO = 'postgres'
$env:MACUXI_PG_EXIGIR = '1'
$env:MACUXI_DB_MIGRACOES = (Resolve-Path erp/db/migrations).Path
$dados = Join-Path $env:RUNNER_TEMP ('erp-fiscal-' + [guid]::NewGuid())
& "$bin/initdb.exe" -D $dados --username postgres --auth=trust --encoding=UTF8 --no-locale
if ($LASTEXITCODE) { throw 'Falha ao criar o banco efêmero.' }
& "$bin/pg_ctl.exe" -D $dados -l "$dados/server.log" -o "-p 55257 -h 127.0.0.1" -w start
if ($LASTEXITCODE) { throw 'Falha ao iniciar o banco efêmero.' }
try {
    (Get-FileHash "$PSScriptRoot/amostra/filial.csv" -Algorithm SHA256).Hash
    (Get-FileHash "$PSScriptRoot/amostra/produto.csv" -Algorithm SHA256).Hash
    Copy-Item "$PSScriptRoot/piloto.test.ts" erp/tests/ponta-a-ponta-fdv/t0057-exe.test.ts
    Set-Location erp
    pnpm exec vitest run --config tests/vitest.config.ts tests/ponta-a-ponta-fdv/t0057-exe.test.ts
    if ($LASTEXITCODE) { throw 'O piloto do executável não passou.' }
} finally {
    & "$bin/pg_ctl.exe" -D $dados -m fast -w stop
}
