<#
.SYNOPSIS
    One-shot Corsair USB & iCUE diagnostics collector for Windows.
.PARAMETER Hours
    Lookback window in hours for Windows Event Logs and recent log counts (default: 24).
.PARAMETER Lines
    Maximum number of recent events/log lines per section (default: 15).
.PARAMETER Deep
    Include USB Device Parameters registry power flags and deeper iCUE log tails.
#>
param(
    [int]$Hours = 24,
    [int]$Lines = 15,
    [switch]$Deep
)

$ErrorActionPreference = "SilentlyContinue"
$since = (Get-Date).AddHours(-$Hours)
$nowStr = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")

Write-Output "=== CORSAIR DIAGNOSTICS ($nowStr, window: last ${Hours}h) ==="

# 1. Corsair PnP Devices & Parent Hub
Write-Output "`n=== 1. CORSAIR PNP DEVICES (VID_1B1C) ==="
$pnp = Get-PnpDevice | Where-Object {
    $_.InstanceId -match 'VID_1B1C' -or $_.FriendlyName -match 'Corsair|Commander|iCUE'
} | Sort-Object Class, InstanceId

if ($pnp) {
    $pnp | ForEach-Object {
        $parent = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName 'DEVPKEY_Device_Parent' -ErrorAction SilentlyContinue).Data
        $prob = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName 'DEVPKEY_Device_ProblemCode' -ErrorAction SilentlyContinue).Data
        [PSCustomObject]@{
            Status       = $_.Status
            Prob         = $prob
            Class        = $_.Class
            FriendlyName = $_.FriendlyName
            InstanceId   = $_.InstanceId
            Parent       = $parent
        }
    } | Format-Table -AutoSize | Out-String -Width 220 | Write-Output
} else {
    Write-Output "<no Corsair PnP devices found>"
}

# 2. USB Power Management (MSPower_DeviceEnable) for Corsair + Hubs
Write-Output "=== 2. USB POWER MANAGEMENT (CORSAIR + HUBS) ==="
$wmiPower = Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable -ErrorAction SilentlyContinue
if ($wmiPower) {
    $corsairPower = $wmiPower | Where-Object {
        $_.InstanceName -match 'VID_1B1C|ROOT_HUB|VID_174C|VID_058F|VID_1A40|VID_2109|VID_0BDA'
    } | Sort-Object Enable -Descending | Select-Object InstanceName, Enable
    $corsairPower | Format-Table -AutoSize | Out-String -Width 200 | Write-Output
} else {
    Write-Output "<MSPower_DeviceEnable unavailable>"
}

if ($Deep) {
    Write-Output "=== 2b. REGISTRY DEVICE PARAMETERS (VID_1B1C) ==="
    Get-ChildItem "HKLM:\SYSTEM\CurrentControlSet\Enum\USB" -ErrorAction SilentlyContinue |
        Where-Object { $_.PSChildName -match 'VID_1B1C' } | ForEach-Object {
            Get-ChildItem $_.PSPath -ErrorAction SilentlyContinue | ForEach-Object {
                $dp = Join-Path $_.PSPath "Device Parameters"
                if (Test-Path $dp) {
                    $p = Get-ItemProperty $dp -ErrorAction SilentlyContinue
                    [PSCustomObject]@{
                        Device    = ($_.Name -replace '^HKEY_LOCAL_MACHINE\\SYSTEM\\CurrentControlSet\\Enum\\USB\\', '')
                        EnhPM     = $p.EnhancedPowerManagementEnabled
                        IdleD3    = $p.AllowIdleIrpInD3
                        SelSusp   = $p.SelectiveSuspendEnabled
                        DevSelSus = $p.DeviceSelectiveSuspended
                        SelSuspOn = $p.SelectiveSuspendOn
                    }
                }
            }
        } | Format-Table -AutoSize | Out-String -Width 200 | Write-Output
}

# 3. Corsair Services & Processes
Write-Output "=== 3. CORSAIR SERVICES & PROCESSES ==="
Get-Service | Where-Object { $_.Name -match 'Corsair|iCUE' -or $_.DisplayName -match 'Corsair|iCUE' } |
    Select-Object Status, StartType, Name, DisplayName |
    Format-Table -AutoSize | Out-String -Width 180 | Write-Output

Get-Process | Where-Object { $_.ProcessName -match 'iCUE|Corsair|CUE' } |
    Select-Object Id, ProcessName,
        @{N='RAM_MB';E={[math]::Round($_.WorkingSet64 / 1MB, 1)}},
        @{N='StartTime';E={try { $_.StartTime.ToString("yyyy-MM-dd HH:mm:ss") } catch { "<elevated>" }}} |
    Format-Table -AutoSize | Out-String -Width 180 | Write-Output

# 4. Kernel-PnP Surprise Removals (Event 1010 & other VID_1B1C PnP events)
Write-Output "=== 4. KERNEL-PNP EVENTS FOR VID_1B1C (LAST ${Hours}h) ==="
$pnpEvents = Get-WinEvent -FilterHashtable @{
    LogName   = 'Microsoft-Windows-Kernel-PnP/Device Management'
    StartTime = $since
} -ErrorAction SilentlyContinue | Where-Object { $_.Message -match 'VID_1B1C' -or $_.Properties.Value -match 'VID_1B1C' }

if ($pnpEvents) {
    $totalPnp = ($pnpEvents | Measure-Object).Count
    Write-Output "Total VID_1B1C PnP events in last ${Hours}h: $totalPnp"

    # Group by EventId + PID
    $summary = $pnpEvents | ForEach-Object {
        $txt = ($_.Message + " " + (($_.Properties | ForEach-Object { $_.Value }) -join " "))
        $pidMatch = [regex]::Match($txt, 'VID_1B1C&PID_[0-9A-F]{4}(&MI_[0-9A-F]{2})?', 'IgnoreCase')
        $devKey = if ($pidMatch.Success) { $pidMatch.Value.ToUpperInvariant() } else { "VID_1B1C" }
        [PSCustomObject]@{ EventId = $_.Id; Device = $devKey; Hour = $_.TimeCreated.ToString("yyyy-MM-dd HH:00") }
    }
    $summary | Group-Object EventId, Device | Sort-Object Count -Descending |
        Select-Object Count, Name | Format-Table -AutoSize | Out-String -Width 180 | Write-Output

    Write-Output "Last $Lines VID_1B1C PnP events:"
    $pnpEvents | Select-Object -First $Lines | ForEach-Object {
        $msgOneLine = (($_.Message -replace "\r?\n", " ") -replace "\s+", " ").Trim()
        if ($msgOneLine.Length -gt 140) { $msgOneLine = $msgOneLine.Substring(0, 140) + "..." }
        "{0} [ID {1}] {2}" -f $_.TimeCreated.ToString("yyyy-MM-dd HH:mm:ss"), $_.Id, $msgOneLine
    } | Write-Output
} else {
    Write-Output "0 VID_1B1C events in Microsoft-Windows-Kernel-PnP/Device Management (last ${Hours}h)."
}

# 5. USB / xHCI / System & Application Crash Events
Write-Output "`n=== 5. SYSTEM & APPLICATION ERRORS (CORSAIR / USB, LAST ${Hours}h) ==="
$sysEvents = Get-WinEvent -FilterHashtable @{
    LogName   = 'System'
    Level     = 1, 2, 3
    StartTime = $since
} -ErrorAction SilentlyContinue | Where-Object {
    $_.ProviderName -match 'USB|Kernel-PnP|Service Control Manager|HidUsb|Corsair' -and
    ($_.Message -match 'Corsair|iCUE|1B1C|USB|xHCI|Hub|reset|unerwartet|terminated|unexpectedly')
} | Select-Object -First $Lines

if ($sysEvents) {
    $sysEvents | ForEach-Object {
        $m = (($_.Message -replace "\r?\n", " ") -replace "\s+", " ").Trim()
        if ($m.Length -gt 150) { $m = $m.Substring(0, 150) + "..." }
        "{0} [SYS ID {1} {2}] {3}" -f $_.TimeCreated.ToString("yyyy-MM-dd HH:mm:ss"), $_.Id, $_.ProviderName, $m
    } | Write-Output
} else {
    Write-Output "0 matching System warnings/errors."
}

$appEvents = Get-WinEvent -FilterHashtable @{
    LogName   = 'Application'
    Level     = 1, 2, 3
    StartTime = $since
} -ErrorAction SilentlyContinue | Where-Object {
    $_.Message -match 'Corsair|iCUE|CUE5|iCUEDevicePluginHost'
} | Select-Object -First $Lines

if ($appEvents) {
    $appEvents | ForEach-Object {
        $m = (($_.Message -replace "\r?\n", " ") -replace "\s+", " ").Trim()
        if ($m.Length -gt 150) { $m = $m.Substring(0, 150) + "..." }
        "{0} [APP ID {1} {2}] {3}" -f $_.TimeCreated.ToString("yyyy-MM-dd HH:mm:ss"), $_.Id, $_.ProviderName, $m
    } | Write-Output
} else {
    Write-Output "0 matching Application warnings/errors."
}

# 6. iCUE & ProgramData Logs
Write-Output "`n=== 6. ICUE & PROGRAMDATA LOGS ==="
$pkgDir = "C:\ProgramData\Corsair\Logs\iCUE Package Manager"
if (Test-Path $pkgDir) {
    $recentPkg = Get-ChildItem $pkgDir -File -Filter "*.log" -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -ge $since } |
        Sort-Object LastWriteTime -Descending
    $pkgCount = ($recentPkg | Measure-Object).Count
    $latestPkg = if ($pkgCount -gt 0) { $recentPkg[0].LastWriteTime.ToString("yyyy-MM-dd HH:mm:ss") } else { "<none>" }
    Write-Output "iCUE Package Manager spawns (last ${Hours}h): $pkgCount (latest: $latestPkg)"
}

$pluginDir = "C:\ProgramData\Corsair\Logs\iCUEDevicePluginHost"
if (Test-Path $pluginDir) {
    $latestPlugin = Get-ChildItem $pluginDir -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($latestPlugin) {
        Write-Output "Latest iCUEDevicePluginHost log: $($latestPlugin.Name) ($($latestPlugin.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')), $($latestPlugin.Length) B)"
        $tailCount = if ($Deep) { $Lines * 2 } else { [Math]::Min($Lines, 10) }
        Get-Content $latestPlugin.FullName -Tail $tailCount -ErrorAction SilentlyContinue | Write-Output
    }
}

$cpuIdDir = "C:\ProgramData\Corsair\Logs\CorsairCpuIdService"
if (Test-Path $cpuIdDir) {
    $latestCpu = Get-ChildItem $cpuIdDir -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($latestCpu) {
        Write-Output "Latest CorsairCpuIdService log: $($latestCpu.Name) ($($latestCpu.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')), $($latestCpu.Length) B)"
        if ($Deep) {
            Get-Content $latestCpu.FullName -Tail $Lines -ErrorAction SilentlyContinue | Write-Output
        }
    }
}

$cue5Dir = Join-Path $env:LOCALAPPDATA "Corsair\CUE5\logs"
if (Test-Path $cue5Dir) {
    $latestCue = Get-ChildItem $cue5Dir -File -Filter "*.log" -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($latestCue) {
        $ageDays = [math]::Round(((Get-Date) - $latestCue.LastWriteTime).TotalDays, 1)
        Write-Output "Latest CUE5 debug log: $($latestCue.Name) ($($latestCue.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')), age: ${ageDays}d, $($latestCue.Length) B)"
        if ($ageDays -gt 7) {
            Write-Output "  NOTE: CUE5 debug logging appears disabled (last log is ${ageDays} days old)."
        } elseif ($Deep) {
            Get-Content $latestCue.FullName -Tail $Lines -ErrorAction SilentlyContinue | Write-Output
        }
    }
}
