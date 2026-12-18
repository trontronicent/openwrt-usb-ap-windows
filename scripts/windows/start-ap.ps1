# Starts the OpenWrt-AP VirtualBox VM headless (safe for pre-login SYSTEM task)
param(
    [string]$VmName = 'OpenWrt-AP',
    [string]$VmDir = $PSScriptRoot,
    [string]$VBoxUserHome = (Join-Path $env:USERPROFILE '.VirtualBox'),
    [string]$UsbVendorId = '0846',
    [string]$UsbProductId = '9055',
    [int]$UsbWaitSeconds = 15
)

$ErrorActionPreference = 'Continue'
$env:VBOX_USER_HOME = $VBoxUserHome
$vbox = 'C:\Program Files\Oracle\VirtualBox\VBoxManage.exe'
$vmFile = Join-Path $VmDir "$VmName.vbox"
$logFile = Join-Path $VmDir 'autostart.log'

"[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Starting $VmName..." | Out-File -FilePath $logFile -Append -Encoding utf8

# Right after cold boot, wait until VirtualBox sees the USB Wi-Fi adapter
# instead of a fixed sleep. Gives up after $UsbWaitSeconds and starts the VM anyway.
$sw = [Diagnostics.Stopwatch]::StartNew()
$usbFound = $false
$usbPattern = "VendorId:\s+0x$UsbVendorId[\s\S]*?ProductId:\s+0x$UsbProductId"
while ($sw.Elapsed.TotalSeconds -lt $UsbWaitSeconds) {
    if ((& $vbox list usbhost 2>$null | Out-String) -match $usbPattern) { $usbFound = $true; break }
    Start-Sleep -Milliseconds 500
}
"[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] USB stick ${UsbVendorId}:${UsbProductId} found=$usbFound after $([int]$sw.Elapsed.TotalMilliseconds) ms" | Out-File -FilePath $logFile -Append -Encoding utf8

# VBoxSVC spawned by VBoxSDS under SYSTEM does not inherit VBOX_USER_HOME; ensure VM is registered
& $vbox showvminfo $VmName *> $null
if ($LASTEXITCODE -ne 0) {
    "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Registering $vmFile for current VBoxSVC..." | Out-File -FilePath $logFile -Append -Encoding utf8
    & $vbox registervm $vmFile 2>&1 | Out-File -FilePath $logFile -Append -Encoding utf8
}

& $vbox startvm $VmName --type headless 2>&1 | Out-File -FilePath $logFile -Append -Encoding utf8
exit $LASTEXITCODE
