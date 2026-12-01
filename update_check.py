"""Autoaktualizace Monitoru z GitHub Releases (Windows zip + macOS zip/DMG).

Funguje i u privátního repa (token). Mac: notarizované .dmg (Monitor.app) nebo zip.
Vzor: gh-autoaktualizace — releases/latest → asset → aktualizace.ps1 / .sh / DMG apply.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

DEFAULT_REPO = "shaman12345677/plocha"
USER_AGENT = "Monitor-UpdateCheck/1.0"
# Tovární token (privátní repo) — když chybí settings / update_token.txt.
DEFAULT_GH_TOKEN = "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"

StatusCb = Callable[[str], None]

_lock = threading.Lock()
_last_check = 0.0


def parse_version(text: str) -> tuple[int, ...]:
    raw = str(text or "").strip()
    if raw.lower().startswith("v"):
        raw = raw[1:]
    parts: list[int] = []
    for chunk in re.split(r"[^\d]+", raw):
        if chunk.isdigit():
            parts.append(int(chunk))
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:4])


def version_newer(remote: str, local: str) -> bool:
    return parse_version(remote) > parse_version(local)


def _token_file_candidates() -> list[Path]:
    paths = [
        install_dir() / "update_token.txt",
        install_dir() / ".monitor_gh_token",
        Path(__file__).resolve().parent / "update_token.txt",
        Path(__file__).resolve().parent / ".monitor_gh_token",
    ]
    # Windows portable: vedle Monitor.exe
    if getattr(sys, "frozen", False):
        paths.insert(0, Path(sys.executable).resolve().parent / "update_token.txt")
    return paths


def resolve_token(explicit: str | None = None) -> str:
    """Token pro privátní GH.

    Pořadí: explicit → MONITOR_GH_TOKEN → update_token.txt → GH_TOKEN/GITHUB_TOKEN.
    (Cursor často nastaví neplatný GITHUB_TOKEN do env — soubor má přednost.)
    """
    for value in (explicit, os.environ.get("MONITOR_GH_TOKEN")):
        text = str(value or "").strip()
        if text:
            return text
    for path in _token_file_candidates():
        try:
            if path.is_file():
                text = path.read_text(encoding="utf-8").strip().splitlines()[0].strip()
                if text and not text.startswith("#"):
                    return text
        except OSError:
            continue
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        text = str(os.environ.get(key) or "").strip()
        if text:
            return text
    return str(DEFAULT_GH_TOKEN or "").strip()


def _auth_headers(token: str = "") -> dict[str, str]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def bundle_app_path(exe: Path | None = None) -> Path | None:
    """Cesta k Monitor.app, pokud běžíme z frozen .app."""
    if not getattr(sys, "frozen", False) or sys.platform != "darwin":
        return None
    exe = (exe or Path(sys.executable)).resolve()
    for parent in [exe, *exe.parents]:
        if parent.name.endswith(".app"):
            return parent
        if parent.name == "Contents" and parent.parent.name.endswith(".app"):
            return parent.parent
    text = str(exe)
    if ".app/Contents/MacOS" in text:
        return Path(text.split(".app/Contents/MacOS")[0] + ".app")
    return None


def install_dir() -> Path:
    """Cíl aktualizace: složka s .app / onedir / zdrojovým stromem."""
    app = bundle_app_path()
    if app is not None:
        # Zip typicky obsahuje Monitor.app → cil = parent (.app vedle sebe).
        return app.parent
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def mac_arch_tag() -> str:
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    return "x64"


def platform_asset_hints() -> list[str]:
    if sys.platform == "win32":
        return ["win-x64.zip", "win_x64.zip", "windows.zip"]
    if sys.platform == "darwin":
        arch = mac_arch_tag()
        return [
            f"macos-{arch}.dmg",
            f"macos_{arch}.dmg",
            f"darwin-{arch}.dmg",
            "macos.dmg",
            f"macos-{arch}.zip",
            f"macos_{arch}.zip",
            f"darwin-{arch}.zip",
            "macos-app.zip",
            "macos.zip",
            "darwin.zip",
            "osx.zip",
        ]
    return ["linux.zip"]


def _http_json(url: str, token: str = "") -> dict:
    req = urllib.request.Request(url, headers=_auth_headers(token))
    with urllib.request.urlopen(req, timeout=45) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _download(url: str, dest: Path, token: str = "", on_status: StatusCb | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Privátní release asset vyžaduje token i na browser_download_url.
    headers = _auth_headers(token)
    headers["Accept"] = "application/octet-stream"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=300) as resp, dest.open("wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if on_status and total > 0:
                pct = min(99, int(done * 100 / total))
                on_status(f"Stahuji update… {pct} %")


def _score_asset(name: str) -> int:
    low = name.lower()
    if not (low.endswith(".zip") or low.endswith(".dmg")):
        return -1
    if sys.platform == "win32" and low.endswith(".dmg"):
        return -1
    hints = platform_asset_hints()
    score = 0
    for i, hint in enumerate(hints):
        if hint in low:
            score = max(score, 100 - i)
    if sys.platform == "win32":
        if "win" in low:
            score = max(score, 40)
        if "mac" in low or "darwin" in low or "osx" in low:
            return -1
    elif sys.platform == "darwin":
        if "mac" in low or "darwin" in low or "osx" in low:
            score = max(score, 40)
        if "win" in low:
            return -1
        arch = mac_arch_tag()
        if arch == "arm64" and ("arm64" in low or "aarch64" in low):
            score += 20
        if arch == "x64" and ("x64" in low or "x86_64" in low):
            score += 20
        # DMG vždy před zipem — Python zipfile/cp rozbíjí Frameworks symlinky.
        if low.endswith(".dmg"):
            score += 120
        if low.endswith(".zip"):
            score -= 40
        if "signed" in low and low.endswith(".dmg"):
            score += 10
        if ".app" in low or "appbundle" in low or "frozen" in low:
            score += 15
    if "monitor" in low:
        score += 5
    return score


def _pick_zip_asset(assets: list) -> tuple[str, str] | None:
    best: tuple[int, str, str] | None = None
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        # U privátních releasů spolehlivější API asset URL (id).
        asset_id = asset.get("id")
        api_url = ""
        if asset_id:
            # repo se doplní v check_latest — tady necháme download_url
            api_url = str(asset.get("url") or "")
        if not name:
            continue
        score = _score_asset(name)
        if score < 0:
            continue
        # Preferuj api url když je token (private); jinak browser_download_url.
        use_url = api_url or url
        if not use_url:
            continue
        if best is None or score > best[0]:
            best = (score, name, use_url)
    if best is None or best[0] <= 0:
        return None
    return best[1], best[2]


def find_update_payload(extract_root: Path) -> Path | None:
    """Najdi složku s Monitor.exe / Monitor.app / main.py."""
    markers_file = ("Monitor.exe", "Vibe.exe", "main.py", "aktualizace.ps1", "aktualizace.sh")
    if (extract_root / "Monitor.app").is_dir():
        return extract_root
    if any((extract_root / m).exists() for m in markers_file):
        return extract_root
    # Jedna podsložka (zip s keepParent)
    children = [p for p in extract_root.iterdir() if p.is_dir() and not p.name.startswith(".")]
    if len(children) == 1:
        child = children[0]
        if child.name.endswith(".app"):
            return extract_root
        if (child / "Monitor.app").is_dir() or any((child / m).exists() for m in markers_file):
            return child
    for path in extract_root.rglob("Monitor.app"):
        if path.is_dir():
            return path.parent
    for name in ("Monitor.exe", "main.py"):
        for path in extract_root.rglob(name):
            if path.is_file():
                return path.parent
    # Frozen mac onedir: binárka Monitor bez přípony
    for path in extract_root.rglob("Monitor"):
        if path.is_file() and os.access(path, os.X_OK):
            return path.parent
    return None


def check_latest(repo: str = DEFAULT_REPO, token: str = "") -> dict:
    """Vrátí {tag, version, zip_name, zip_url, notes} nebo raises."""
    token = resolve_token(token)
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    try:
        data = _http_json(url, token=token)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise RuntimeError(
                "GitHub auth selhala (401/403). Zkontroluj token "
                "(update_token.txt / Nastavení / MONITOR_GH_TOKEN)."
            ) from error
        if error.code == 404:
            raise RuntimeError(
                "Žádný GitHub Release (nebo špatné repo). "
                "Vytvoř tag v* s assetem *-win-x64.zip / *-macos-arm64.zip."
            ) from error
        raise
    tag = str(data.get("tag_name") or "")
    picked = _pick_zip_asset(data.get("assets") or [])
    if not picked:
        plat = "win-x64.zip" if sys.platform == "win32" else f"macos-{mac_arch_tag()}.zip"
        raise RuntimeError(f"Na GitHub Release chybí {plat} asset.")
    name, zip_url = picked
    return {
        "tag": tag,
        "version": tag[1:] if tag.lower().startswith("v") else tag,
        "zip_name": name,
        "zip_url": zip_url,
        "notes": str(data.get("body") or "")[:500],
    }


def _restart_hint(target: Path) -> str:
    if sys.platform == "darwin":
        app = target / "Monitor.app"
        if app.is_dir():
            return str(app)
        # Aktualizace přímo .app jako Cil (méně časté)
        if target.name.endswith(".app"):
            return str(target)
        if (target / "spustit.command").is_file():
            return str(target / "spustit.command")
        if (target / "Monitor").is_file():
            return str(target / "Monitor")
    if sys.platform == "win32":
        for name in ("Monitor.exe", "Vibe.exe"):
            if (target / name).is_file():
                return str(target / name)
    return ""


def _spawn_windows_updater(script: Path, payload: Path, target: Path, work: Path) -> None:
    """Spusť aktualizace.ps1 tak, aby přežila exit Monitor.exe.

    PyInstaller / Qt job object zabíjí děti s rodičem. Proto:
      1) payload → %LOCALAPPDATA%\\Monitor\\update-run\\payload
      2) VBS (WScript mimo job) spustí PowerShell
      3) fallback: schtasks ONCE /F + Run
      4) fallback: cmd start + CREATE_BREAKAWAY_FROM_JOB
    """
    script = script.resolve()
    payload = payload.resolve()
    target = target.resolve()

    local_root = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "Monitor"
    staging = local_root / "update-run"
    try:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
    except OSError:
        staging = Path(work) / "update-run"
        staging.mkdir(parents=True, exist_ok=True)

    staged_payload = staging / "payload"
    if staged_payload.exists():
        shutil.rmtree(staged_payload, ignore_errors=True)
    shutil.copytree(payload, staged_payload)
    staged_script = staged_payload / "aktualizace.ps1"
    if not staged_script.is_file():
        shutil.copy2(script, staged_script)

    # Zajisti token vedle nové instalace (privátní GH).
    token_src = None
    for candidate in _token_file_candidates():
        if candidate.is_file():
            token_src = candidate
            break
    token_text = ""
    if token_src is not None:
        try:
            token_text = token_src.read_text(encoding="utf-8").strip().splitlines()[0].strip()
        except OSError:
            token_text = ""
    if not token_text:
        token_text = DEFAULT_GH_TOKEN
    if token_text:
        try:
            (staged_payload / "update_token.txt").write_text(token_text + "\n", encoding="utf-8")
            (target / "update_token.txt").write_text(token_text + "\n", encoding="utf-8")
        except OSError:
            pass

    launcher_log = local_root / "update-launcher.log"
    ps_exe = str(
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    ps_args = (
        f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden '
        f'-File "{staged_script}" '
        f'-Zdroj "{staged_payload}" '
        f'-Cil "{target}" '
        f'-Exe "Monitor.exe"'
    )
    bat = staging / "run_monitor_update.bat"
    bat.write_text(
        "\r\n".join(
            [
                "@echo off",
                "setlocal",
                f'echo %DATE% %TIME% launcher start>>"{launcher_log}"',
                f'echo Zdroj={staged_payload}>>"{launcher_log}"',
                f'echo Cil={target}>>"{launcher_log}"',
                f'"{ps_exe}" {ps_args}',
                f'echo %DATE% %TIME% powershell exit=%ERRORLEVEL%>>"{launcher_log}"',
            ]
        )
        + "\r\n",
        encoding="utf-8",
    )

    # VBS: WScript.Shell.Run je mimo job object Monitor.exe (nejspolehlivější).
    vbs = staging / "run_monitor_update.vbs"
    vbs_ps = ps_args.replace('"', '""')
    vbs.write_text(
        "\r\n".join(
            [
                'Set sh = CreateObject("WScript.Shell")',
                f'sh.CurrentDirectory = "{staging}"',
                f'sh.Run """{ps_exe}"" {vbs_ps}", 0, False',
            ]
        )
        + "\r\n",
        encoding="utf-8",
    )

    def _log_spawn(msg: str) -> None:
        try:
            launcher_log.parent.mkdir(parents=True, exist_ok=True)
            with launcher_log.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
        except OSError:
            pass

    started = False
    last_error: Exception | None = None

    # 1) wscript VBS
    for host in (
        str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wscript.exe"),
        "wscript.exe",
    ):
        try:
            subprocess.Popen(
                [host, "//B", "//Nologo", str(vbs)],
                cwd=str(staging),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000),
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            started = True
            _log_spawn(f"spawned vbs via {host}")
            break
        except Exception as error:
            last_error = error

    # 2) Naplánovaná úloha (přežije i tvrdé zabití jobu)
    if not started:
        task = "MonitorSelfUpdate"
        tr = f'"{ps_exe}" {ps_args}'
        # ST musí být v budoucnu — pak /Run spustí hned.
        start_hm = time.strftime("%H:%M", time.localtime(time.time() + 120))
        try:
            create = subprocess.run(
                [
                    "schtasks.exe",
                    "/Create",
                    "/TN",
                    task,
                    "/TR",
                    tr,
                    "/SC",
                    "ONCE",
                    "/ST",
                    start_hm,
                    "/F",
                    "/RL",
                    "LIMITED",
                ],
                capture_output=True,
                text=True,
                timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
            _log_spawn(
                f"schtasks create rc={create.returncode} "
                f"out={(create.stdout or create.stderr or '')[:200]}"
            )
            run = subprocess.run(
                ["schtasks.exe", "/Run", "/TN", task],
                capture_output=True,
                text=True,
                timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
            if run.returncode == 0:
                started = True
                _log_spawn("spawned schtasks")
            else:
                _log_spawn(f"schtasks run rc={run.returncode}")
        except Exception as error:
            last_error = error

    # 3) cmd start /min bat
    if not started:
        create_breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        create_new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        for flags in (
            create_breakaway | detached | create_new_group | no_window,
            detached | create_new_group | no_window,
            no_window,
            0,
        ):
            try:
                subprocess.Popen(
                    ["cmd.exe", "/c", "start", "", "/min", str(bat)],
                    cwd=str(staging),
                    creationflags=flags,
                    close_fds=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                started = True
                _log_spawn(f"spawned bat flags={flags:#x}")
                break
            except Exception as error:
                last_error = error

    if not started:
        try:
            os.startfile(str(vbs))  # type: ignore[attr-defined]
            started = True
            _log_spawn("spawned os.startfile vbs")
        except Exception as error:
            last_error = error
    if not started:
        try:
            os.startfile(str(bat))  # type: ignore[attr-defined]
            started = True
            _log_spawn("spawned os.startfile bat")
        except Exception as error:
            last_error = error
    if not started:
        raise RuntimeError(f"Nepodařilo se spustit Windows updater: {last_error}")


def _asset_is_dmg(url: str, name: str = "") -> bool:
    text = f"{name} {url}".lower()
    if ".dmg?" in text or text.rstrip("/").endswith(".dmg"):
        return True
    # API asset URL často bez přípony — jméno rozhodne.
    return str(name or "").lower().endswith(".dmg")


def _extract_zip(zip_path: Path, dest: Path) -> None:
    """Rozbal zip. Na macOS přes ditto — zachová symlinky ve Frameworks."""
    dest.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin" and shutil.which("ditto"):
        result = subprocess.run(
            ["ditto", "-x", "-k", str(zip_path), str(dest)],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return
        # Fallback níž; ditto chybu zalogujeme do RuntimeError při totálním failu.
        ditto_err = (result.stderr or result.stdout or "").strip()
    else:
        ditto_err = ""
    try:
        shutil.unpack_archive(str(zip_path), str(dest))
    except shutil.ReadError as error:
        detail = f"{error}"
        if ditto_err:
            detail = f"{detail}; ditto: {ditto_err}"
        raise RuntimeError(
            "Stažený soubor nejde rozbalit jako zip "
            f"(možná DMG pojmenovaný jako zip): {detail}"
        ) from error


def _spawn_mac_dmg_updater(dmg_path: Path, target: Path, work: Path) -> None:
    """Připoj DMG, vyměň Monitor.app, odpoj, restart — odděleně od běžící app."""
    app = bundle_app_path()
    if app is not None:
        dest_app = app
        dest_parent = app.parent
    elif target.name.endswith(".app"):
        dest_app = target
        dest_parent = target.parent
    else:
        dest_parent = target
        dest_app = target / "Monitor.app"

    mount = work / "dmg_mount"
    mount.mkdir(parents=True, exist_ok=True)
    log = Path.home() / "Library" / "Logs" / "Monitor" / "update.log"
    script = work / "apply_dmg_update.sh"
    script.write_text(
        f"""#!/bin/bash
set -u
LOG={json.dumps(str(log))}
mkdir -p "$(dirname "$LOG")"
log() {{ echo "$(date '+%Y-%m-%d %H:%M:%S')  $*" >>"$LOG"; }}
log "=== DMG update start ==="
log "DMG={dmg_path}"
log "Dest={dest_app}"
sleep 2
pkill -f "/Monitor.app/Contents/MacOS/Monitor" 2>/dev/null || true
sleep 1
hdiutil detach "{mount}" -force >/dev/null 2>&1 || true
if ! hdiutil attach "{dmg_path}" -mountpoint "{mount}" -nobrowse -readonly >>"$LOG" 2>&1; then
  log "hdiutil attach failed"
  exit 1
fi
SRC=""
if [[ -d "{mount}/Monitor.app" ]]; then
  SRC="{mount}/Monitor.app"
else
  SRC="$(find "{mount}" -maxdepth 2 -type d -name 'Monitor.app' 2>/dev/null | head -n1 || true)"
fi
if [[ -z "$SRC" || ! -d "$SRC" ]]; then
  log "Monitor.app not found in DMG"
  hdiutil detach "{mount}" -force >/dev/null 2>&1 || true
  exit 1
fi
mkdir -p "{dest_parent}"
TMP="{dest_parent}/Monitor.app.updating"
rm -rf "$TMP"
if command -v ditto >/dev/null 2>&1; then
  ditto "$SRC" "$TMP" >>"$LOG" 2>&1 || {{ log "ditto failed"; hdiutil detach "{mount}" -force >/dev/null 2>&1 || true; exit 1; }}
else
  cp -R "$SRC" "$TMP" >>"$LOG" 2>&1 || {{ log "cp failed"; hdiutil detach "{mount}" -force >/dev/null 2>&1 || true; exit 1; }}
fi
hdiutil detach "{mount}" -force >>"$LOG" 2>&1 || true
rm -rf "{dest_app}"
mv "$TMP" "{dest_app}"
chmod -R u+x "{dest_app}/Contents/MacOS" 2>/dev/null || true
# Odstranit quarantine z downloadu
xattr -dr com.apple.quarantine "{dest_app}" 2>/dev/null || true
log "open {dest_app}"
open "{dest_app}"
log "=== DMG update done ==="
exit 0
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | 0o755)
    subprocess.Popen(
        ["/bin/bash", str(script)],
        cwd=str(work),
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def apply_update(
    zip_url: str,
    *,
    token: str = "",
    on_status: StatusCb | None = None,
    asset_name: str = "",
) -> None:
    """Stáhni zip/DMG a spusť výměnu (přežije kill app)."""
    if sys.platform not in ("win32", "darwin"):
        raise RuntimeError("Self-update: Windows a macOS.")

    token = resolve_token(token)
    target = install_dir()
    work = Path(tempfile.mkdtemp(prefix="monitor-update-"))
    is_dmg = sys.platform == "darwin" and _asset_is_dmg(zip_url, asset_name)
    download_path = work / ("update.dmg" if is_dmg else "update.zip")

    if on_status:
        on_status("Stahuji update…")
    _download(zip_url, download_path, token=token, on_status=on_status)

    # Ověř, že jsme nestáhli HTML chybovou stránku / JSON.
    try:
        head = download_path.read_bytes()[:16]
    except OSError as error:
        raise RuntimeError(f"Stažený update nejde přečíst: {error}") from error
    if head.startswith(b"<!DOCTYPE") or head.startswith(b"{") or head.startswith(b"<html"):
        raise RuntimeError(
            "Stažený soubor není update (HTML/JSON). Zkontroluj GitHub token."
        )

    if is_dmg:
        # UDIF / kolyha magic — DMG často začíná koly / %… / zlib
        if on_status:
            on_status("Instaluji z DMG…")
        _spawn_mac_dmg_updater(download_path, target, work)
        return

    if on_status:
        on_status("Rozbaluji…")
    extract = work / "extract"
    extract.mkdir(parents=True, exist_ok=True)
    _extract_zip(download_path, extract)
    payload = find_update_payload(extract)
    if payload is None:
        raise RuntimeError("V zipu chybí Monitor (exe / .app / main.py).")

    if on_status:
        on_status("Spouštím výměnu souborů…")

    if sys.platform == "win32":
        if not getattr(sys, "frozen", False):
            raise RuntimeError("Windows update jen u zabaleného Monitor.exe.")
        script = payload / "aktualizace.ps1"
        if not script.is_file():
            bundled = target / "aktualizace.ps1"
            if bundled.is_file():
                shutil.copy2(bundled, script)
            else:
                raise RuntimeError("V zipu chybí aktualizace.ps1.")
        # Popen+DETACHED/CREATE_NO_WINDOW často nespustí PS vůbec.
        # .bat + os.startfile (ShellExecute) přežije exit Monitor.exe.
        _spawn_windows_updater(script, payload, target, work)
        return

    # macOS zip s Monitor.app → stejná atomic cesta jako DMG (ditto), ne rsync/cp.
    if (payload / "Monitor.app").is_dir():
        app = bundle_app_path()
        dest_app = app if app is not None else (target / "Monitor.app")
        # Zabalený zip jako „virtuální DMG tree“ — apply přes aktualizace.sh install_app_bundle.
        script = payload / "aktualizace.sh"
        if not script.is_file():
            for candidate in (
                target / "aktualizace.sh",
                Path(__file__).resolve().parent / "aktualizace.sh",
            ):
                if candidate.is_file():
                    shutil.copy2(candidate, script)
                    break
            else:
                raise RuntimeError("V zipu chybí aktualizace.sh.")
        script.chmod(script.stat().st_mode | 0o755)
        cmd = [
            "/bin/bash",
            str(script),
            "-Zdroj",
            str(payload),
            "-Cil",
            str(dest_app.parent),
            "-Restart",
            str(dest_app),
        ]
        subprocess.Popen(
            cmd,
            cwd=str(payload),
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return

    # macOS zip — source / onedir
    script = payload / "aktualizace.sh"
    if not script.is_file():
        for candidate in (
            target / "aktualizace.sh",
            Path(__file__).resolve().parent / "aktualizace.sh",
        ):
            if candidate.is_file():
                shutil.copy2(candidate, script)
                break
        else:
            raise RuntimeError("V zipu chybí aktualizace.sh.")
    script.chmod(script.stat().st_mode | 0o755)
    restart = _restart_hint(target)
    cmd = [
        "/bin/bash",
        str(script),
        "-Zdroj",
        str(payload),
        "-Cil",
        str(target),
    ]
    if restart:
        cmd.extend(["-Restart", restart])
    subprocess.Popen(
        cmd,
        cwd=str(payload),
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def run_check(
    current_version: str,
    *,
    repo: str = DEFAULT_REPO,
    token: str = "",
    enabled: bool = True,
    force: bool = False,
    on_status: StatusCb | None = None,
) -> dict:
    """Zkontroluj update. Vrací {ok, state, message, remote?}."""
    global _last_check
    if not force and not enabled:
        return {"ok": True, "state": "disabled", "message": "Autoaktualizace vypnutá."}
    if sys.platform not in ("win32", "darwin"):
        return {
            "ok": True,
            "state": "skipped",
            "message": "Autoaktualizace zip: Windows a macOS.",
        }
    if sys.platform == "win32" and not getattr(sys, "frozen", False) and not force:
        return {
            "ok": True,
            "state": "skipped",
            "message": "Dev režim — update se nespouští.",
        }

    if not _lock.acquire(blocking=False):
        return {"ok": False, "state": "busy", "message": "Kontrola už běží."}
    try:
        now = time.monotonic()
        if not force and _last_check and now - _last_check < 60:
            return {"ok": True, "state": "throttled", "message": "Kontrola byla právě teď."}
        _last_check = now
        token = resolve_token(token)
        if on_status:
            on_status("Kontroluji GitHub Releases…")
        try:
            latest = check_latest(repo, token=token)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, RuntimeError) as error:
            return {"ok": False, "state": "error", "message": str(error)}
        remote = str(latest.get("version") or "")
        if not version_newer(remote, current_version):
            return {
                "ok": True,
                "state": "uptodate",
                "message": f"Aktuální ({current_version}).",
                "remote": remote,
            }
        if on_status:
            on_status(f"Nová verze {remote} — stahuji…")
        try:
            apply_update(
                str(latest["zip_url"]),
                token=token,
                on_status=on_status,
                asset_name=str(latest.get("zip_name") or ""),
            )
        except Exception as error:
            return {"ok": False, "state": "error", "message": str(error), "remote": remote}
        return {
            "ok": True,
            "state": "updating",
            "message": f"Aktualizuji na {remote}… Monitor se restartuje.",
            "remote": remote,
        }
    finally:
        _lock.release()


def start_background_checker(
    current_version: str,
    *,
    enabled_getter: Callable[[], bool],
    repo_getter: Callable[[], str] | None = None,
    token_getter: Callable[[], str] | None = None,
    on_status: StatusCb | None = None,
    on_updating: Callable[[], None] | None = None,
    startup_delay_sec: float = 45.0,
    interval_sec: float = 86_400.0,
) -> None:
    """Jednou po startu + denně (daemon thread)."""

    def _loop():
        time.sleep(max(5.0, startup_delay_sec))
        while True:
            try:
                result = run_check(
                    current_version,
                    repo=(repo_getter() if repo_getter else DEFAULT_REPO),
                    token=(token_getter() if token_getter else ""),
                    enabled=bool(enabled_getter()),
                    force=False,
                    on_status=on_status,
                )
                if (
                    isinstance(result, dict)
                    and result.get("state") == "updating"
                    and on_updating is not None
                ):
                    on_updating()
            except Exception:
                pass
            time.sleep(max(3600.0, interval_sec))

    threading.Thread(target=_loop, name="monitor-update", daemon=True).start()
