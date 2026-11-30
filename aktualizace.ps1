param(
    [Parameter(Mandatory = $true)][string]$Zdroj,
    [Parameter(Mandatory = $true)][string]$Cil,
    [string]$Exe = "Monitor.exe"
)

$ErrorActionPreference = "Continue"
$logDir = Join-Path $env:LOCALAPPDATA "Monitor"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir "update.log"

function Log([string]$msg) {
    $line = "{0:yyyy-MM-dd HH:mm:ss}  {1}" -f (Get-Date), $msg
    Add-Content -Path $log -Value $line -Encoding UTF8
}

Log "=== Update start ==="
Log "Zdroj=$Zdroj"
Log "Cil=$Cil"
Log "Exe=$Exe"

if (-not (Test-Path -LiteralPath $Zdroj)) {
    Log "Zdroj neexistuje"
    exit 1
}
if (-not (Test-Path -LiteralPath $Cil)) {
    Log "Cil neexistuje"
    exit 1
}

# Dej app chvili na gracefull exit (Monitor vola quit az po startu tohoto skriptu).
Start-Sleep -Seconds 3

$procName = [System.IO.Path]::GetFileNameWithoutExtension($Exe)
Log "Stopping processes: $procName"
Get-Process -Name $procName -ErrorAction SilentlyContinue | ForEach-Object {
    try {
        Stop-Process -Id $_.Id -Force -ErrorAction Stop
        Log "Killed PID $($_.Id)"
    } catch {
        Log "Kill failed PID $($_.Id): $_"
    }
}

# Pockej az se uvolni DLL (az 15 s).
for ($i = 0; $i -lt 30; $i++) {
    $still = Get-Process -Name $procName -ErrorAction SilentlyContinue
    if (-not $still) { break }
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Seconds 1
if (Get-Process -Name $procName -ErrorAction SilentlyContinue) {
    Log "WARNING: $procName stale bezi — copy muze selhat"
}

$exclude = @(
    "settings.json",
    "vibe-crash.log",
    "update.log"
)

function Copy-WithRetry([string]$from, [string]$to) {
    for ($attempt = 1; $attempt -le 8; $attempt++) {
        try {
            Copy-Item -LiteralPath $from -Destination $to -Force -ErrorAction Stop
            return $true
        } catch {
            Log "Copy retry $attempt : $from -> $to :: $_"
            Start-Sleep -Milliseconds (400 * $attempt)
        }
    }
    return $false
}

Log "Copying files..."
Get-ChildItem -LiteralPath $Zdroj -Force | ForEach-Object {
    $name = $_.Name
    if ($exclude -contains $name) {
        Log "Skip $name"
        return
    }
    $dest = Join-Path $Cil $name
    if ($_.PSIsContainer) {
        if (-not (Test-Path -LiteralPath $dest)) {
            New-Item -ItemType Directory -Force -Path $dest | Out-Null
        }
        try {
            Copy-Item -LiteralPath $_.FullName -Destination $Cil -Recurse -Force -ErrorAction Stop
            Log "OK dir $name"
        } catch {
            Log "FAIL dir $name : $_"
            # Fallback: soubor po souboru
            Get-ChildItem -LiteralPath $_.FullName -Recurse -File | ForEach-Object {
                $rel = $_.FullName.Substring($Zdroj.Length).TrimStart('\', '/')
                if ($exclude -contains [System.IO.Path]::GetFileName($rel)) { return }
                $targetFile = Join-Path $Cil $rel
                $parent = Split-Path -Parent $targetFile
                if (-not (Test-Path -LiteralPath $parent)) {
                    New-Item -ItemType Directory -Force -Path $parent | Out-Null
                }
                if (-not (Copy-WithRetry $_.FullName $targetFile)) {
                    Log "FAIL file $rel"
                }
            }
        }
    } else {
        if (-not (Copy-WithRetry $_.FullName $dest)) {
            Log "FAIL file $name"
        } else {
            Log "OK file $name"
        }
    }
}

$exePath = Join-Path $Cil $Exe
if (-not (Test-Path -LiteralPath $exePath)) {
    $fallback = Join-Path $Cil "Vibe.exe"
    if (Test-Path -LiteralPath $fallback) {
        $exePath = $fallback
    }
}

Log "Starting $exePath"
try {
    Start-Process -FilePath $exePath -WorkingDirectory $Cil
    Log "Started OK"
} catch {
    Log "Start failed: $_"
    exit 1
}

Log "=== Update done ==="
exit 0
