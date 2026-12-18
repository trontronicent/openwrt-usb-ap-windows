# Registers OpenWrtAPService as an NT AUTHORITY\SYSTEM startup task (runs before Windows login)
# Run this script once from an elevated (Administrator) PowerShell prompt.
param(
    [string]$TaskName = 'OpenWrtAPService',
    [string]$StartScript = (Join-Path $PSScriptRoot 'start-ap.ps1'),
    [string]$VmDir = $PSScriptRoot,
    [string]$VBoxUserHome = (Join-Path $env:USERPROFILE '.VirtualBox')
)

$ErrorActionPreference = 'Stop'

$args = "-NoProfile -ExecutionPolicy Bypass -File `"$StartScript`" -VmDir `"$VmDir`" -VBoxUserHome `"$VBoxUserHome`""
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $args
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId 'NT AUTHORITY\SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Write-Host "Scheduled Task '$TaskName' registered successfully (NT AUTHORITY\SYSTEM, AtStartup)."
