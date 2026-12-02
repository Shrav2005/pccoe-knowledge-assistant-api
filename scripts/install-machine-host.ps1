param([switch]$Remove, [switch]$FirewallOnly)

$ErrorActionPreference = 'Stop'
$runValueName = 'PCCOE Knowledge Assistant'
$firewallRule = 'PCCOE Knowledge Assistant API (LAN)'
$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

function Set-LanFirewallRule {
    if (-not $isAdmin) { throw 'Administrator permission is required to configure the LAN firewall rule.' }
    $root = Split-Path -Parent $PSScriptRoot
    $envFile = Join-Path $root '.env'
    if (-not (Test-Path $envFile)) {
        throw 'Missing .env. Run scripts/setup.ps1 before installing machine startup.'
    }

    $portLine = Get-Content $envFile | Where-Object { $_ -match '^APP_PORT=\d+$' } | Select-Object -First 1
    $port = if ($portLine) { [int]($portLine -replace '^APP_PORT=', '') } else { 8800 }
    $route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' |
        Where-Object { $_.NextHop -ne '0.0.0.0' } |
        Sort-Object RouteMetric |
        Select-Object -First 1
    if (-not $route) {
        throw 'Could not identify the active network interface for the LAN firewall rule.'
    }
    $profile = Get-NetConnectionProfile -InterfaceIndex $route.InterfaceIndex -ErrorAction Stop
    if ($profile.NetworkCategory -eq 'Public') {
        Set-NetConnectionProfile -InterfaceIndex $route.InterfaceIndex -NetworkCategory Private
    }

    Remove-NetFirewallRule -DisplayName $firewallRule -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName $firewallRule -Direction Inbound -Action Allow -Protocol TCP `
        -LocalPort $port -RemoteAddress LocalSubnet -Profile Private -EdgeTraversalPolicy Block | Out-Null
}

function Remove-LanFirewallRule {
    if (-not $isAdmin) { throw 'Administrator permission is required to remove the LAN firewall rule.' }
    Remove-NetFirewallRule -DisplayName $firewallRule -ErrorAction SilentlyContinue
}

function Test-LanFirewallSetup {
    $root = Split-Path -Parent $PSScriptRoot
    $envFile = Join-Path $root '.env'
    if (-not (Test-Path $envFile)) { return $false }
    $portLine = Get-Content $envFile | Where-Object { $_ -match '^APP_PORT=\d+$' } | Select-Object -First 1
    $port = if ($portLine) { [int]($portLine -replace '^APP_PORT=', '') } else { 8800 }
    $route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' |
        Where-Object { $_.NextHop -ne '0.0.0.0' } |
        Sort-Object RouteMetric |
        Select-Object -First 1
    if (-not $route) { return $false }
    $profile = Get-NetConnectionProfile -InterfaceIndex $route.InterfaceIndex -ErrorAction SilentlyContinue
    if (-not $profile -or $profile.NetworkCategory -ne 'Private') { return $false }
    $rule = Get-NetFirewallRule -DisplayName $firewallRule -ErrorAction SilentlyContinue
    if (-not $rule -or $rule.Enabled -ne 'True' -or $rule.Profile -notmatch 'Private') { return $false }
    $portFilter = $rule | Get-NetFirewallPortFilter
    $addressFilter = $rule | Get-NetFirewallAddressFilter
    return ($portFilter.Protocol -eq 'TCP' -and $portFilter.LocalPort -contains "$port" -and
        $addressFilter.RemoteAddress -contains 'LocalSubnet')
}

function Invoke-Elevated([string]$arguments) {
    $commandLine = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" $arguments"
    $process = Start-Process -FilePath 'powershell.exe' -ArgumentList $commandLine -Verb RunAs -Wait -PassThru
    if ($process.ExitCode -ne 0) {
        throw "Elevated setup failed with exit code $($process.ExitCode)."
    }
}

if ($FirewallOnly) {
    try {
        if ($Remove) { Remove-LanFirewallRule } else { Set-LanFirewallRule }
        exit 0
    } catch {
        Write-Error $_
        exit 1
    }
}

if ($Remove) {
    Remove-ItemProperty -Path $runKey -Name $runValueName -ErrorAction SilentlyContinue
    if ($isAdmin) {
        Remove-LanFirewallRule
    } else {
        Invoke-Elevated '-FirewallOnly -Remove'
    }
    Write-Host 'Removed API auto-start and the LAN firewall rule. The Wi-Fi profile remains Private.'
    return
}

$startupScript = Join-Path $PSScriptRoot 'machine-startup.ps1'
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$runCommand = "`"$powershell`" -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$startupScript`""
New-Item -Path $runKey -Force | Out-Null
Set-ItemProperty -Path $runKey -Name $runValueName -Value $runCommand

if ($isAdmin) {
    Set-LanFirewallRule
} elseif (-not (Test-LanFirewallSetup)) {
    Invoke-Elevated '-FirewallOnly'
}

Write-Host 'Installed current-user logon auto-start and a Private-network-only API firewall rule.'
