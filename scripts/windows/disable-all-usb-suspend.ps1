#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Disables USB Selective Suspend and power-saving sleep on all Windows USB
    host controllers, root hubs, generic hubs, and USB devices.
.DESCRIPTION
    Applies four layers of USB power-management hardening:
      1. Active Windows power plan: USB Selective Suspend = Disabled (AC + DC).
      2. Global USB driver registry key: DisableSelectiveSuspend = 1.
      3. WMI MSPower_DeviceEnable: Enable = $false for all USB devices, hubs,
         and USB host controllers (Class USB).
      4. Registry Device Parameters under HKLM:\...\Enum\USB\*\*: disables
         EnhancedPowerManagementEnabled, AllowIdleIrpInD3, SelectiveSuspendOn,
         SelectiveSuspendEnabled, and DeviceSelectiveSuspended.
    With -ResetA6150, also restarts the VirtualBox USB passthrough device for
    the NETGEAR A6150 stick so it re-enumerates cleanly inside OpenWrt-AP.
#>
param(
    [switch]$ResetA6150
)

$ErrorActionPreference = "Continue"

Write-Host "=== 1. Windows Power Plan: USB Selective Suspend deaktivieren ===" -ForegroundColor Cyan
$subUsb = "2a737441-1930-4402-8d77-b2bebba308a3"
$setSus = "48e6b7a6-50f5-4782-a5d4-53bb8f07e226"
powercfg /setacvalueindex SCHEME_CURRENT $subUsb $setSus 0
powercfg /setdcvalueindex SCHEME_CURRENT $subUsb $setSus 0
powercfg /setactive SCHEME_CURRENT
Write-Host "Aktiver Energiesparplan: USB Selective Suspend AC=0, DC=0 gesetzt."

Write-Host "`n=== 2. Globaler USB Registry-Switch ===" -ForegroundColor Cyan
$usbSvcPath = "HKLM:\SYSTEM\CurrentControlSet\Services\USB"
if (-not (Test-Path $usbSvcPath)) {
    New-Item -Path $usbSvcPath -Force | Out-Null
}
New-ItemProperty -Path $usbSvcPath -Name "DisableSelectiveSuspend" -Value 1 -PropertyType DWord -Force | Out-Null
Write-Host "$usbSvcPath\DisableSelectiveSuspend = 1 gesetzt."

Write-Host "`n=== 3. WMI MSPower_DeviceEnable (alle USB-Geraete, Hubs und Controller) ===" -ForegroundColor Cyan
$usbClassIds = @{}
Get-PnpDevice -Class USB -ErrorAction SilentlyContinue | ForEach-Object {
    if ($_.InstanceId) {
        $usbClassIds[$_.InstanceId.ToUpperInvariant()] = $_.FriendlyName
    }
}

$wmiDevices = Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable -ErrorAction SilentlyContinue
$disabledWmi = 0
$alreadyOffWmi = 0
$failedWmi = 0

foreach ($dev in $wmiDevices) {
    $inst = $dev.InstanceName
    # InstanceName ends with _0 in WMI; strip trailing _0 for PnP lookup
    $normInst = ($inst -replace "_0$", "").ToUpperInvariant()
    $isUsb = ($normInst -like "USB\*") -or $usbClassIds.ContainsKey($normInst)
    if (-not $isUsb) {
        continue
    }

    if ($dev.Enable -eq $true) {
        $label = if ($usbClassIds.ContainsKey($normInst)) { $usbClassIds[$normInst] } else { $inst }
        try {
            Set-CimInstance -InputObject $dev -Property @{ Enable = $false } -ErrorAction Stop
            Write-Host "  [OFF] $label ($inst)" -ForegroundColor Green
            $disabledWmi++
        } catch {
            Write-Warning "  [ERR] Konnte $inst nicht aendern: $($_.Exception.Message)"
            $failedWmi++
        }
    } else {
        $alreadyOffWmi++
    }
}
Write-Host "WMI Ergebnis: $disabledWmi neu deaktiviert, $alreadyOffWmi waren bereits aus, $failedWmi Fehler."

Write-Host "`n=== 4. Registry Device Parameters unter Enum\USB ===" -ForegroundColor Cyan
$enumUsb = "HKLM:\SYSTEM\CurrentControlSet\Enum\USB"
$propsToZero = @(
    "EnhancedPowerManagementEnabled",
    "AllowIdleIrpInD3",
    "SelectiveSuspendEnabled",
    "DeviceSelectiveSuspended",
    "SelectiveSuspendOn"
)

$updatedKeys = 0
$skippedKeys = 0

Get-ChildItem -Path $enumUsb -ErrorAction SilentlyContinue | ForEach-Object {
    Get-ChildItem -Path $_.PSPath -ErrorAction SilentlyContinue | ForEach-Object {
        $dpPath = Join-Path $_.PSPath "Device Parameters"
        if (Test-Path $dpPath) {
            try {
                foreach ($prop in $propsToZero) {
                    New-ItemProperty -Path $dpPath -Name $prop -Value 0 -PropertyType DWord -Force -ErrorAction Stop | Out-Null
                }
                $updatedKeys++
            } catch {
                $skippedKeys++
            }
        }
    }
}
Write-Host "Registry Ergebnis: $updatedKeys USB Device Parameters aktualisiert, $skippedKeys uebersprungen (Systemschutz/ACL)."

Write-Host "`n=== 5. Pruefung: Verbleibende aktive USB MSPower_DeviceEnable Eintraege ===" -ForegroundColor Cyan
$remaining = Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable -ErrorAction SilentlyContinue | Where-Object {
    $norm = ($_.InstanceName -replace "_0$", "").ToUpperInvariant()
    (($norm -like "USB\*") -or $usbClassIds.ContainsKey($norm)) -and ($_.Enable -eq $true)
}
if ($remaining) {
    $remaining | Select-Object InstanceName, Enable | Format-Table -AutoSize
} else {
    Write-Host "Alle USB-Hubs, Controller und USB-Geraete haben Power-Management Suspend = False." -ForegroundColor Green
}

if ($ResetA6150) {
    Write-Host "`n=== 6. A6150 VirtualBox USB Passthrough neu initialisieren ===" -ForegroundColor Cyan
    $a6150 = Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -like "USB\VID_80EE&PID_CAFE*" -or $_.InstanceId -like "USB\VID_0846&PID_9055*" }
    if ($a6150) {
        foreach ($d in $a6150) {
            if ($d.Status -eq "OK") {
                Write-Host "Starte PnP-Geraet neu: $($d.FriendlyName) ($($d.InstanceId))"
                pnputil /restart-device "$($d.InstanceId)"
            }
        }
    } else {
        Write-Warning "Kein A6150 / VirtualBox USB Passthrough Geraet gefunden."
    }
}

Write-Host "`nHinweis: Die WMI-Aenderungen greifen sofort. Fuer Registry Device Parameters greift alles vollstaendig nach dem naechsten Windows-Neustart." -ForegroundColor Yellow
