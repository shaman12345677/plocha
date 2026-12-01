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
Log "PID=$PID User=$env:USERNAME"

if (-not (Test-Path -LiteralPath $Zdroj)) {
    Log "Zdroj neexistuje"
    exit 1
}
if (-not (Test-Path -LiteralPath $Cil)) {
    Log "Cil neexistuje"
    exit 1
}

# Dej app cas na quit + breakaway updateru (Drive/job). Drive 5 s.
Start-Sleep -Seconds 5

$procName = [System.IO.Path]::GetFileNameWithoutExtension($Exe)
Log "Stopping processes: $procName (vcetne stromu)"
# taskkill /T — i zasekle child procesy / vice instanci
try {
    $tk = Start-Process -FilePath "taskkill.exe" -ArgumentList "/F","/IM","$Exe","/T" -Wait -PassThru -WindowStyle Hidden -ErrorAction SilentlyContinue
    Log "taskkill exit=$($tk.ExitCode)"
} catch {
    Log "taskkill warn: $_"
}
Get-Process -Name $procName -ErrorAction SilentlyContinue | ForEach-Object {
    try {
        Stop-Process -Id $_.Id -Force -ErrorAction Stop
        Log "Killed PID $($_.Id)"
    } catch {
        Log "Kill failed PID $($_.Id): $_"
    }
}

# Pockej az se uvolni DLL (az 20 s).
for ($i = 0; $i -lt 40; $i++) {
    $still = Get-Process -Name $procName -ErrorAction SilentlyContinue
    if (-not $still) { break }
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Seconds 1
if (Get-Process -Name $procName -ErrorAction SilentlyContinue) {
    Log "WARNING: $procName stale bezi — zkousim taskkill znovu"
    Start-Process -FilePath "taskkill.exe" -ArgumentList "/F","/IM","$Exe","/T" -Wait -WindowStyle Hidden -ErrorAction SilentlyContinue | Out-Null
    Start-Sleep -Seconds 2
}
if (Get-Process -Name $procName -ErrorAction SilentlyContinue) {
    Log "ERROR: $procName nejde ukoncit — copy pravdepodobne selze"
}

$exclude = @(
    "settings.json",
    "vibe-crash.log",
    "update.log",
    "update-launcher.log",
    "update-run"
)

# Token z payloadu (privátní GH) — nenech starý prázdný soubor zablokovat update.
$tokenSrc = Join-Path $Zdroj "update_token.txt"
$tokenDst = Join-Path $Cil "update_token.txt"
if (Test-Path -LiteralPath $tokenSrc) {
    try {
        Copy-Item -LiteralPath $tokenSrc -Destination $tokenDst -Force -ErrorAction Stop
        Log "OK update_token.txt"
    } catch {
        Log "update_token copy warn: $_"
    }
}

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

Log "Copying files (robocopy preferred)..."
$robocopyOk = $false
$robo = Get-Command robocopy.exe -ErrorAction SilentlyContinue
if ($null -ne $robo) {
    # /E all subdirs, /R:2 /W:1 retries, /NFL /NDL quieter, /XD exclude dirs none
    # Exit codes 0-7 = success for robocopy
    $roboArgs = @(
        $Zdroj, $Cil, "/E", "/R:3", "/W:2", "/NFL", "/NDL", "/NJH", "/NJS",
        "/XF"
    ) + $exclude
    Log "robocopy $($roboArgs -join ' ')"
    $p = Start-Process -FilePath "robocopy.exe" -ArgumentList $roboArgs -Wait -PassThru -WindowStyle Hidden
    $rc = $p.ExitCode
    Log "robocopy exit=$rc"
    if ($rc -ge 0 -and $rc -le 7) {
        $robocopyOk = $true
        Log "robocopy OK"
    } else {
        Log "robocopy failed — fallback Copy-Item"
    }
}

if (-not $robocopyOk) {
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
}

$exePath = Join-Path $Cil $Exe
if (-not (Test-Path -LiteralPath $exePath)) {
    $fallback = Join-Path $Cil "Vibe.exe"
    if (Test-Path -LiteralPath $fallback) {
        $exePath = $fallback
    }
}

if (-not (Test-Path -LiteralPath $exePath)) {
    Log "FAIL: exe nenalezeno v Cil=$Cil"
    exit 1
}

# GH zip ma Zone.Identifier — bez Unblock Start-Process casto „projde“ a GUI se neukaze.
Log "Unblock MOTW…"
try {
    Get-ChildItem -LiteralPath $Cil -Recurse -Force -ErrorAction SilentlyContinue |
        Unblock-File -ErrorAction SilentlyContinue
} catch {
    Log "Unblock warn: $_"
}

Start-Sleep -Seconds 1
Log "Starting $exePath (Cil=$Cil)"
$started = $false
try {
    $proc = Start-Process -FilePath $exePath -WorkingDirectory $Cil -PassThru -WindowStyle Normal -ErrorAction Stop
    if ($null -ne $proc) {
        Log "Started OK PID=$($proc.Id)"
        $started = $true
    }
} catch {
    Log "Start-Process failed: $_"
}

if (-not $started) {
    # Fallback: cmd start — spolehliveji oddeli GUI od skryteho powershellu.
    Log "Fallback: cmd start"
    $cmd = "cmd.exe"
    $arg = "/c start `"`" /D `"$Cil`" `"$exePath`""
    try {
        Start-Process -FilePath $cmd -ArgumentList $arg -WindowStyle Hidden -ErrorAction Stop
        Start-Sleep -Seconds 2
        $alive = Get-Process -Name $procName -ErrorAction SilentlyContinue
        if ($alive) {
            Log "Fallback OK PIDs=$(($alive | ForEach-Object { $_.Id }) -join ',')"
            $started = $true
        } else {
            Log "Fallback: proces po startu nebezi"
        }
    } catch {
        Log "Fallback failed: $_"
    }
}

if (-not $started) {
    Log "FAIL: Monitor se nepodarilo spustit. Spust rucne: $exePath"
    exit 1
}

Log "=== Update done ==="
exit 0
