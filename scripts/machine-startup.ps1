$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$desktopPaths = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\Docker Desktop.exe'),
    (Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe')
)
$desktop = $desktopPaths | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($desktop -and -not (Get-Process -Name 'Docker Desktop' -ErrorAction SilentlyContinue)) {
    Start-Process -FilePath $desktop
}

$ready = $false
for ($attempt = 0; $attempt -lt 60; $attempt++) {
    & docker info --format '{{.ServerVersion}}' 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) {
        $ready = $true
        break
    }
    Start-Sleep -Seconds 5
}
if (-not $ready) {
    throw 'Docker Desktop did not become ready within five minutes; the assistant stack was not started.'
}

$errorFile = Join-Path $env:TEMP ('pccoe-compose-' + [guid]::NewGuid().ToString('N') + '.log')
try {
    $previousErrorAction = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'SilentlyContinue'
        $output = & docker compose up -d 2> $errorFile
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorAction
    }
    $stderr = if (Test-Path $errorFile) { Get-Content $errorFile -Raw } else { '' }
    if ($exitCode -ne 0) {
        throw "Could not start the assistant stack (exit code $exitCode): $stderr"
    }
    $output
    if ($stderr) { Write-Output $stderr }
} finally {
    Remove-Item $errorFile -ErrorAction SilentlyContinue
}
