"""Spouštění / instalace / zavírání RustDesk z Vibe.

Na KAŽDÉM PC má Vibe umět:
  • tiše nainstalovat RD + službu (start se systémem)
  • nastavit společné permanentní heslo
  • přečíst lokální RD ID
  • spustit --connect / zavřít session
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

GITHUB_API = "https://api.github.com/repos/rustdesk/rustdesk/releases/latest"
USER_AGENT = "Monitor-RustDesk-Setup/1.0"
ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "api.github.com",
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)


def find_rustdesk() -> Path | None:
    """Najdi rustdesk.exe / RustDesk.app binary."""
    which = shutil.which("rustdesk") or shutil.which("RustDesk")
    if which:
        return Path(which)

    candidates: list[Path] = []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        candidates.extend(
            [
                Path(pf) / "RustDesk" / "rustdesk.exe",
                Path(pf86) / "RustDesk" / "rustdesk.exe",
                Path(local) / "Programs" / "RustDesk" / "rustdesk.exe",
                Path(local) / "RustDesk" / "rustdesk.exe",
            ]
        )
    elif sys.platform == "darwin":
        candidates.extend(
            [
                Path("/Applications/RustDesk.app/Contents/MacOS/RustDesk"),
                Path("/Applications/RustDesk.app/Contents/MacOS/rustdesk"),
                Path.home()
                / "Applications"
                / "RustDesk.app"
                / "Contents"
                / "MacOS"
                / "RustDesk",
            ]
        )
    else:
        candidates.extend(
            [
                Path("/usr/bin/rustdesk"),
                Path("/usr/local/bin/rustdesk"),
                Path.home() / ".local" / "bin" / "rustdesk",
            ]
        )

    for path in candidates:
        if path.is_file():
            return path
    return None


def rustdesk_installed() -> bool:
    return find_rustdesk() is not None


def cache_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
    else:
        base = Path.home() / "Library" / "Caches" if sys.platform == "darwin" else Path.home() / ".cache"
    path = base / "Monitor" / "rustdesk"
    path.mkdir(parents=True, exist_ok=True)
    return path


def local_ipv4() -> str:
    """Nejlepší odhad LAN IP (ne 127.0.0.1)."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            sock.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return ""


def _assert_https_allowed(url: str) -> str:
    from urllib.parse import urlparse

    text = str(url or "").strip()
    parsed = urlparse(text)
    if parsed.scheme != "https":
        raise RuntimeError(f"RustDesk URL musí být HTTPS: {text[:120]}")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_DOWNLOAD_HOSTS:
        raise RuntimeError(f"RustDesk hostitel není povolen: {host or '?'}")
    return text


def _http_json(url: str) -> dict:
    _assert_https_allowed(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=45) as resp:
        final = resp.geturl() if hasattr(resp, "geturl") else url
        _assert_https_allowed(final)
        return json.loads(resp.read().decode("utf-8"))


def _download(url: str, dest: Path) -> Path:
    _assert_https_allowed(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=180) as resp, dest.open("wb") as out:
        final = resp.geturl() if hasattr(resp, "geturl") else url
        _assert_https_allowed(final)
        shutil.copyfileobj(resp, out)
    return dest


def _sha256_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _parse_release_checksums(body: str, asset_name: str) -> str:
    """Zkus vytáhnout SHA256 pro asset z release body (běžný formát RustDesku)."""
    text = str(body or "")
    name = Path(asset_name).name
    if not text or not name:
        return ""
    # řádky typu: SHA256(name)=deadbeef... nebo "deadbeef  name"
    for line in text.splitlines():
        line = line.strip()
        if name not in line:
            continue
        hexes = re.findall(r"\b[0-9a-fA-F]{64}\b", line)
        if hexes:
            return hexes[0].lower()
    return ""


def _pick_asset(assets: list[dict]) -> tuple[str, str]:
    """Vrátí (name, browser_download_url) pro aktuální OS."""
    names = [(str(a.get("name") or ""), str(a.get("browser_download_url") or "")) for a in assets]
    names = [(n, u) for n, u in names if n and u]
    if sys.platform == "win32":
        for n, u in names:
            low = n.lower()
            if low.endswith(".exe") and "x86_64" in low and "inline" not in low:
                return n, u
        for n, u in names:
            if n.lower().endswith(".exe"):
                return n, u
    elif sys.platform == "darwin":
        machine = os.uname().machine.lower() if hasattr(os, "uname") else ""
        prefer = "aarch64" if machine in ("arm64", "aarch64") else "x86_64"
        for n, u in names:
            low = n.lower()
            if low.endswith(".dmg") and prefer in low:
                return n, u
        for n, u in names:
            if n.lower().endswith(".dmg"):
                return n, u
    raise FileNotFoundError("V GitHub release chybí instalátor RustDesku pro tento OS.")


def download_installer() -> Path:
    """Stáhni oficiální RD instalátor do cache (HTTPS allowlist + SHA256 když je v release)."""
    try:
        data = _http_json(GITHUB_API)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Nelze stáhnout info o RustDesku: {error}") from error
    assets = data.get("assets") or []
    if not isinstance(assets, list):
        raise RuntimeError("Neplatná odpověď GitHub releases.")
    name, url = _pick_asset(assets)
    _assert_https_allowed(url)
    expected = _parse_release_checksums(str(data.get("body") or ""), name)
    dest = cache_dir() / name
    meta = cache_dir() / f"{name}.sha256"
    # Cache hit jen když soubor velký a (pokud známe hash) sedí.
    if dest.is_file() and dest.stat().st_size > 1_000_000:
        if expected:
            try:
                if _sha256_file(dest) == expected:
                    return dest
            except OSError:
                pass
            try:
                dest.unlink()
            except OSError:
                pass
        else:
            return dest
    try:
        _download(url, dest)
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise RuntimeError(f"Stahování RustDesku selhalo: {error}") from error
    if dest.stat().st_size < 1_000_000:
        try:
            dest.unlink()
        except OSError:
            pass
        raise RuntimeError("Stažený RustDesk instalátor je podezřele malý.")
    if expected:
        got = _sha256_file(dest)
        if got != expected:
            try:
                dest.unlink()
            except OSError:
                pass
            raise RuntimeError(
                f"SHA-256 RustDesk instalátoru nesedí (očekáváno {expected[:12]}…)."
            )
        try:
            meta.write_text(expected + "\n", encoding="utf-8")
        except OSError:
            pass
    return dest


def _win_hidden_kwargs() -> dict:
    """Win: schovej konzoli i GUI flash (RD --get-id / --server umí probliknout)."""
    if sys.platform != "win32":
        return {}
    kwargs: dict = {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
    }
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = startupinfo
    except Exception:
        pass
    return kwargs


def _run(cmd: list[str], *, timeout: float = 120, check: bool = False) -> subprocess.CompletedProcess:
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "check": check,
    }
    kwargs.update(_win_hidden_kwargs())
    return subprocess.run(cmd, **kwargs)


def _elevated_win(exe: str, args: str | list[str], *, wait: bool = True) -> None:
    """UAC elevation přes PowerShell Start-Process -Verb RunAs."""

    def _q(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    if isinstance(args, str):
        arg_list = args
        arg_ps = _q(arg_list)
    else:
        parts = ", ".join(_q(a) for a in args)
        arg_ps = f"@({parts})"
    ps = (
        f"Start-Process -FilePath {_q(exe)} -ArgumentList {arg_ps} "
        f"-Verb RunAs" + (" -Wait" if wait else "")
    )
    result = _run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        timeout=600,
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(err or "UAC / elevated příkaz selhal (zrušeno?).")


def _elevated_mac(shell_cmd: str) -> None:
    """Admin přes osascript.

    Dlouhé / víceřádkové skripty píšeme do temp .sh — skládání přes
    ``;`` + AppleScript quoting rozbíjí ``|| true`` a úvodní newline.
    """
    import shlex

    text = str(shell_cmd or "").strip()
    if not text:
        return
    # Jednoduchý one-liner bez metaznaků může jít přímo.
    simple = (
        "\n" not in text
        and "||" not in text
        and ";" not in text
        and "#" not in text
    )
    if simple:
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        script = f'do shell script "{escaped}" with administrator privileges'
        result = _run(["osascript", "-e", script], timeout=600)
        if result.returncode != 0:
            err = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(err or "Admin oprávnění zamítnuto.")
        return

    tmp = cache_dir() / f"elevated-{os.getpid()}.sh"
    try:
        tmp.write_text("#!/bin/bash\nset -e\n" + text + "\n", encoding="utf-8")
        tmp.chmod(0o755)
        quoted = shlex.quote(str(tmp))
        script = f'do shell script "/bin/bash {quoted}" with administrator privileges'
        result = _run(["osascript", "-e", script], timeout=600)
        if result.returncode != 0:
            err = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(err or "Admin oprávnění zamítnuto.")
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except TypeError:
            # py<3.8
            try:
                if tmp.is_file():
                    tmp.unlink()
            except OSError:
                pass
        except OSError:
            pass


def _wait_for_binary(timeout: float = 90.0) -> Path:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = find_rustdesk()
        if found is not None:
            return found
        time.sleep(1.0)
    raise FileNotFoundError("RustDesk se po instalaci nenašel.")


def ensure_installed(progress: callable | None = None) -> Path:
    """Nainstaluj RD pokud chybí. Vrací cestu k binárce."""
    existing = find_rustdesk()
    if existing is not None:
        return existing

    def _p(msg: str) -> None:
        if progress:
            progress(msg)

    _p("Stahuji RustDesk…")
    installer = download_installer()
    _p("Instaluji RustDesk (admin)…")

    if sys.platform == "win32":
        # --silent-install je argument samotného portable/setup exe.
        _elevated_win(str(installer), ["--silent-install", "printer=0"], wait=True)
        return _wait_for_binary()

    if sys.platform == "darwin":
        mount = cache_dir() / "dmg_mount"
        mount.mkdir(parents=True, exist_ok=True)
        # detach staré
        _run(["hdiutil", "detach", str(mount)], timeout=30)
        attach = _run(
            ["hdiutil", "attach", str(installer), "-mountpoint", str(mount), "-nobrowse"],
            timeout=120,
        )
        if attach.returncode != 0:
            raise RuntimeError((attach.stderr or attach.stdout or "hdiutil attach selhal").strip())
        try:
            apps = list(mount.glob("*.app"))
            if not apps:
                raise FileNotFoundError("V DMG chybí RustDesk.app")
            src = apps[0]
            dest = "/Applications/RustDesk.app"
            _elevated_mac(f'rm -rf "{dest}"; cp -R "{src}" "{dest}"')
        finally:
            _run(["hdiutil", "detach", str(mount)], timeout=30)
        return _wait_for_binary()

    raise RuntimeError("Silent instalace RustDesku je zatím jen Windows a Mac.")


_RD_DAEMON_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
    <dict>
        <key>Label</key>
        <string>com.carriez.RustDesk_service</string>
        <key>AssociatedBundleIdentifiers</key>
        <string>com.carriez.rustdesk</string>
        <key>KeepAlive</key>
        <true/>
        <key>ThrottleInterval</key>
        <integer>1</integer>
        <key>ProgramArguments</key>
        <array>
            <string>/Applications/RustDesk.app/Contents/MacOS/service</string>
        </array>
        <key>RunAtLoad</key>
        <true/>
        <key>WorkingDirectory</key>
        <string>/Applications/RustDesk.app/Contents/MacOS/</string>
        <key>StandardErrorPath</key>
        <string>/var/log/rustdesk_service.err</string>
        <key>StandardOutPath</key>
        <string>/var/log/rustdesk_service.out</string>
    </dict>
</plist>
"""

_RD_AGENT_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
    <dict>
        <key>Label</key>
        <string>com.carriez.RustDesk_server</string>
        <key>AssociatedBundleIdentifiers</key>
        <string>com.carriez.rustdesk</string>
        <key>LimitLoadToSessionType</key>
        <array>
            <string>LoginWindow</string>
            <string>Aqua</string>
        </array>
        <key>KeepAlive</key>
        <dict>
            <key>SuccessfulExit</key>
            <false/>
            <key>AfterInitialDemand</key>
            <false/>
        </dict>
        <key>ThrottleInterval</key>
        <integer>1</integer>
        <key>RunAtLoad</key>
        <true/>
        <key>ProgramArguments</key>
        <array>
            <string>/Applications/RustDesk.app/Contents/MacOS/RustDesk</string>
            <string>--server</string>
        </array>
        <key>WorkingDirectory</key>
        <string>/Applications/RustDesk.app/Contents/MacOS/</string>
        <key>ProcessType</key>
        <string>Interactive</string>
    </dict>
</plist>
"""


def mac_service_installed() -> bool:
    return Path("/Library/LaunchDaemons/com.carriez.RustDesk_service.plist").is_file()


def is_rustdesk_running() -> bool:
    try:
        result = _run(["pgrep", "-x", "RustDesk"], timeout=5)
        if result.returncode == 0:
            return True
    except Exception:
        pass
    if sys.platform == "win32":
        result = _run(
            ["tasklist", "/FI", "IMAGENAME eq rustdesk.exe"],
            timeout=10,
        )
        return "rustdesk.exe" in (result.stdout or "").lower()
    return False


def ensure_running(*, progress: callable | None = None) -> None:
    """Ať RD přijímá spojení i bez ručně otevřeného okna."""
    if is_rustdesk_running():
        return
    exe = find_rustdesk()
    if exe is None:
        raise FileNotFoundError("RustDesk není nainstalovaný.")
    if progress:
        progress("Spouštím RustDesk na pozadí…")
    if sys.platform == "darwin":
        # Preferuj --server (headless přijímání); fallback open -a.
        try:
            subprocess.Popen(
                [str(exe), "--server"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception:
            _run(["open", "-a", "RustDesk", "--args", "--server"], timeout=30)
        time.sleep(1.5)
        if not is_rustdesk_running():
            _run(["open", "-a", "RustDesk"], timeout=30)
        return
    if sys.platform == "win32":
        _run(["sc", "start", "Rustdesk"], timeout=30)
        if not is_rustdesk_running():
            kwargs = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "start_new_session": True,
            }
            kwargs.update(_win_hidden_kwargs())
            subprocess.Popen([str(exe), "--server"], **kwargs)
        return


def _install_mac_launch_items() -> None:
    """Napiš LaunchDaemon + LaunchAgent a načti je (admin)."""
    daemon_path = "/Library/LaunchDaemons/com.carriez.RustDesk_service.plist"
    agent_path = "/Library/LaunchAgents/com.carriez.RustDesk_server.plist"
    tmp = cache_dir()
    daemon_tmp = tmp / "com.carriez.RustDesk_service.plist"
    agent_tmp = tmp / "com.carriez.RustDesk_server.plist"
    daemon_tmp.write_text(_RD_DAEMON_PLIST, encoding="utf-8")
    agent_tmp.write_text(_RD_AGENT_PLIST, encoding="utf-8")

    # Console user uid pro bootstrap LaunchAgent do gui domény.
    uid = os.getuid()
    try:
        who = _run(
            ["stat", "-f", "%u", "/dev/console"],
            timeout=5,
        )
        if who.returncode == 0 and (who.stdout or "").strip().isdigit():
            uid = int((who.stdout or "").strip())
    except Exception:
        pass

    script = f"""
cp "{daemon_tmp}" "{daemon_path}"
cp "{agent_tmp}" "{agent_path}"
chown root:wheel "{daemon_path}" "{agent_path}"
chmod 644 "{daemon_path}" "{agent_path}"
launchctl bootout system "{daemon_path}" 2>/dev/null || true
launchctl unload -w "{daemon_path}" 2>/dev/null || true
launchctl bootstrap system "{daemon_path}" 2>/dev/null || launchctl load -w "{daemon_path}"
launchctl enable system/com.carriez.RustDesk_service 2>/dev/null || true
launchctl kickstart -k system/com.carriez.RustDesk_service 2>/dev/null || true
launchctl bootout gui/{uid} "{agent_path}" 2>/dev/null || true
launchctl bootstrap gui/{uid} "{agent_path}" 2>/dev/null || launchctl asuser {uid} launchctl load -w "{agent_path}"
launchctl enable gui/{uid}/com.carriez.RustDesk_server 2>/dev/null || true
launchctl kickstart -k gui/{uid}/com.carriez.RustDesk_server 2>/dev/null || true
"""
    _elevated_mac(script)

    # Login item jako pojistka (bez admin).
    _run(
        [
            "osascript",
            "-e",
            'tell application "System Events" to if not (exists login item "RustDesk") then make login item at end with properties {path:"/Applications/RustDesk.app", hidden:true}',
        ],
        timeout=20,
    )


def ensure_service(exe: Path | None = None, progress: callable | None = None) -> None:
    exe = exe or find_rustdesk()
    if exe is None:
        raise FileNotFoundError("RustDesk není nainstalovaný.")
    if progress:
        progress("Instaluji službu RustDesk…")
    if sys.platform == "win32":
        _elevated_win(str(exe), ["--install-service"], wait=True)
        # Best-effort start
        _run(["sc", "start", "Rustdesk"], timeout=30)
        return
    if sys.platform == "darwin":
        # Oficiální flag + naše plist instalace (na Macu --install-service často nestačí).
        try:
            _elevated_mac(f'"{exe}" --install-service')
        except Exception:
            pass
        _install_mac_launch_items()
        ensure_running(progress=progress)
        if not mac_service_installed() and not is_rustdesk_running():
            raise RuntimeError(
                "Služba RustDesk se nenainstalovala. "
                "Zkus v RD kliknout Install / povolit Accessibility."
            )
        return
    raise RuntimeError("Služba RD: jen Windows a Mac.")


def set_permanent_password(password: str, exe: Path | None = None) -> None:
    password = str(password or "")
    if not password:
        raise ValueError("Chybí společné RD heslo.")
    exe = exe or find_rustdesk()
    if exe is None:
        raise FileNotFoundError("RustDesk není nainstalovaný.")
    if sys.platform == "win32":
        _elevated_win(str(exe), ["--password", password], wait=True)
        return
    if sys.platform == "darwin":
        # shell escape for password
        import shlex

        _elevated_mac(f"{shlex.quote(str(exe))} --password {shlex.quote(password)}")
        return
    raise RuntimeError("Nastavení hesla RD: jen Windows a Mac.")


# Vlastní RustDesk server se bere ze settings. Ve zdroji žádná výchozí adresa ani klíč.
DEFAULT_ID_SERVER = ""
DEFAULT_RELAY_SERVER = ""
DEFAULT_KEY = ""


def _toml_escape(value: str) -> str:
    return str(value or "").replace("\\", "\\\\").replace("'", "\\'")


def _set_toml_key(text: str, key: str, value: str, *, section: str | None = None) -> str:
    """Nastav key = 'value' v TOML (volitelně pod [section]). Zachová zbytek souboru."""
    line = f"{key} = '{_toml_escape(value)}'"
    body = text or ""
    if section:
        header = f"[{section}]"
        if header not in body:
            body = body.rstrip() + ("\n\n" if body.strip() else "") + header + "\n" + line + "\n"
            return body
        before, rest = body.split(header, 1)
        # rest začíná za headerem — najdi konec sekce (další [) nebo EOF
        nl = rest.find("\n")
        head_line = rest[: nl + 1] if nl >= 0 else "\n"
        remainder = rest[nl + 1 :] if nl >= 0 else ""
        next_sec = remainder.find("\n[")
        if next_sec >= 0:
            sec_body, after = remainder[: next_sec + 1], remainder[next_sec + 1 :]
        else:
            sec_body, after = remainder, ""
        pattern = re.compile(rf"(?m)^\s*{re.escape(key)}\s*=\s*.*$")
        if pattern.search(sec_body):
            sec_body = pattern.sub(line, sec_body, count=1)
        else:
            sec_body = sec_body.rstrip("\n") + "\n" + line + "\n"
        return before + header + head_line + sec_body + after

    pattern = re.compile(rf"(?m)^\s*{re.escape(key)}\s*=\s*.*$")
    if pattern.search(body):
        return pattern.sub(line, body, count=1)
    # Top-level před první sekcí
    if "\n[" in body:
        pre, post = body.split("\n[", 1)
        pre = pre.rstrip("\n") + "\n" + line + "\n"
        return pre + "[" + post
    return body.rstrip("\n") + "\n" + line + "\n"


def _build_server_toml(existing: str, id_server: str, relay_server: str, key: str) -> str:
    id_server = str(id_server or "").strip()
    relay_server = str(relay_server or "").strip()
    key = str(key or "").strip()
    text = existing or ""
    if id_server:
        text = _set_toml_key(text, "rendezvous_server", id_server, section=None)
        text = _set_toml_key(
            text, "custom-rendezvous-server", id_server, section="options"
        )
    if relay_server:
        text = _set_toml_key(text, "relay-server", relay_server, section="options")
    if key:
        text = _set_toml_key(text, "key", key, section="options")
    return text if text.endswith("\n") else text + "\n"


def rustdesk2_toml_paths() -> list[Path]:
    """Cesty RustDesk2.toml, které musí mít stejný ID/relay/key (user + služba)."""
    paths: list[Path] = []
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or ""
        if appdata:
            paths.append(Path(appdata) / "RustDesk" / "config" / "RustDesk2.toml")
        paths.append(
            Path(r"C:\Windows\ServiceProfiles\LocalService\AppData\Roaming")
            / "RustDesk"
            / "config"
            / "RustDesk2.toml"
        )
    elif sys.platform == "darwin":
        paths.append(
            Path.home() / "Library" / "Preferences" / "com.carriez.RustDesk" / "RustDesk2.toml"
        )
        paths.append(
            Path("/var/root/Library/Preferences/com.carriez.RustDesk/RustDesk2.toml")
        )
    return paths


def configure_custom_server(
    id_server: str,
    relay_server: str = "",
    key: str = "",
    *,
    progress: callable | None = None,
) -> None:
    """Nasměruj nainstalovaný RD na self-hosted Synology (hbbs/hbbr).

    Zapisuje RustDesk2.toml (user + service profil), restartuje službu.
    """
    id_server = str(id_server or "").strip()
    relay_server = str(relay_server or "").strip()
    key = str(key or "").strip()
    if not id_server:
        raise ValueError("Chybí ID server (hbbs).")
    if not relay_server:
        # Stejný host, port 21117 — typické pro Synology balíček.
        host = id_server.split(":")[0].strip()
        relay_server = f"{host}:21117" if host else DEFAULT_RELAY_SERVER

    def _p(msg: str) -> None:
        if progress:
            progress(msg)

    paths = rustdesk2_toml_paths()
    if not paths:
        raise RuntimeError("Vlastní RD server: jen Windows a Mac.")

    # Načti existující user config jako základ (pokud je).
    base_text = ""
    user_path = paths[0]
    try:
        if user_path.is_file():
            base_text = user_path.read_text(encoding="utf-8")
    except OSError:
        base_text = ""
    new_text = _build_server_toml(base_text, id_server, relay_server, key)

    _p("Nastavuji Synology ID/Relay server…")

    if sys.platform == "win32":
        # Zastav službu → zapiš oba TOML → start. LocalService vyžaduje admin.
        import base64

        b64 = base64.b64encode(new_text.encode("utf-8")).decode("ascii")
        targets = [str(p) for p in paths]
        ps_targets = ",\n  ".join("'" + t.replace("'", "''") + "'" for t in targets)
        ps_body = f"""$ErrorActionPreference = 'Continue'
Stop-Service -Name 'Rustdesk' -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1
$bytes = [Convert]::FromBase64String('{b64}')
$text = [Text.Encoding]::UTF8.GetString($bytes)
foreach ($path in @({ps_targets})) {{
  $dir = Split-Path -Parent $path
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  [IO.File]::WriteAllText($path, $text)
}}
Start-Service -Name 'Rustdesk' -ErrorAction SilentlyContinue
"""
        script_path = cache_dir() / "rd-server-config.ps1"
        script_path.write_text(ps_body, encoding="utf-8")
        _elevated_win(
            "powershell",
            [
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
            ],
            wait=True,
        )
        # Doplň --config (plain host=,key= — RD přijme i nešifrované).
        exe = find_rustdesk()
        if exe is not None:
            parts = [f"host={id_server}"]
            if key:
                parts.append(f"key={key}")
            if relay_server:
                parts.append(f"relay={relay_server}")
            cfg = ",".join(parts)
            try:
                _elevated_win(str(exe), ["--config", cfg], wait=True)
            except Exception:
                pass
        return

    if sys.platform == "darwin":
        import shlex

        tmp = cache_dir() / "RustDesk2.toml"
        tmp.write_text(new_text, encoding="utf-8")
        user_dir = user_path.parent
        user_dir.mkdir(parents=True, exist_ok=True)
        user_path.write_text(new_text, encoding="utf-8")
        root_path = paths[1]
        script = f"""
mkdir -p {shlex.quote(str(root_path.parent))}
cp {shlex.quote(str(tmp))} {shlex.quote(str(user_path))}
cp {shlex.quote(str(tmp))} {shlex.quote(str(root_path))}
chmod 644 {shlex.quote(str(user_path))} {shlex.quote(str(root_path))} || true
launchctl kickstart -k system/com.carriez.RustDesk_service 2>/dev/null || true
killall service 2>/dev/null || true
pkill -f 'RustDesk.app/Contents/MacOS/RustDesk' 2>/dev/null || true
"""
        _elevated_mac(script)
        exe = find_rustdesk()
        if exe is not None:
            parts = [f"host={id_server}"]
            if key:
                parts.append(f"key={key}")
            if relay_server:
                parts.append(f"relay={relay_server}")
            cfg = ",".join(parts)
            try:
                _elevated_mac(f"{shlex.quote(str(exe))} --config {shlex.quote(cfg)}")
            except Exception:
                pass
        time.sleep(1.0)
        try:
            ensure_running(progress=progress)
        except Exception:
            pass
        return

    raise RuntimeError("Vlastní RD server: jen Windows a Mac.")


def get_id(exe: Path | None = None, *, retries: int = 8) -> str:
    exe = exe or find_rustdesk()
    if exe is None:
        raise FileNotFoundError("RustDesk není nainstalovaný.")
    last = ""
    for _ in range(max(1, retries)):
        result = _run([str(exe), "--get-id"], timeout=20)
        text = (result.stdout or "").strip() or (result.stderr or "").strip()
        # Vezmi poslední neprázdný řádek (někdy toast/noise).
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if lines:
            candidate = lines[-1]
            # ID bývá číselné nebo alfanumerické bez mezer.
            if " " not in candidate and len(candidate) >= 6:
                return candidate
            last = candidate
        time.sleep(1.0)
    if last:
        return last
    raise RuntimeError("Nepodařilo se přečíst RustDesk ID (služba ještě neběží?).")


def prepare_host(
    password: str,
    progress: callable | None = None,
    *,
    id_server: str = "",
    relay_server: str = "",
    key: str = "",
) -> dict:
    """Silent setup: install + service + vlastní server + password + get-id."""
    password = str(password or "").strip()
    if not password:
        return {"ok": False, "id": "", "message": "Nejdřív vyplň společné RD heslo."}
    id_server = str(id_server or "").strip() or DEFAULT_ID_SERVER
    relay_server = str(relay_server or "").strip() or DEFAULT_RELAY_SERVER
    key = str(key or "").strip()
    try:
        exe = ensure_installed(progress=progress)
        ensure_service(exe, progress=progress)
        if progress:
            progress("Nastavuji Synology server…")
        try:
            configure_custom_server(
                id_server, relay_server, key, progress=progress
            )
        except Exception as server_err:
            if not key:
                # Bez klíče často selže šifrované spojení — neblokuj heslo/ID.
                if progress:
                    progress(f"Server config: {server_err}")
            else:
                raise
        if progress:
            progress("Nastavuji heslo…")
        set_permanent_password(password, exe)
        if progress:
            progress("Spouštím přijímání…")
        ensure_running(progress=progress)
        if progress:
            progress("Čtu RustDesk ID…")
        # Po instalaci služby chvíli počkej na IPC.
        time.sleep(2.0)
        rd_id = get_id(exe)
        svc = ""
        if sys.platform == "darwin":
            svc = " · služba OK" if mac_service_installed() else " · RD běží (zkontroluj Login Items)"
        elif sys.platform == "win32":
            svc = " · služba"
        warn = "" if key else " · doplň Key (id_ed25519.pub)"
        return {
            "ok": True,
            "id": rd_id,
            "host": local_ipv4(),
            "id_server": id_server,
            "relay_server": relay_server,
            "message": f"Hotovo · ID {rd_id}{svc} · {id_server}{warn}",
        }
    except Exception as error:
        return {"ok": False, "id": "", "host": local_ipv4(), "message": str(error)}


def connect(
    peer_id: str,
    password: str = "",
    *,
    relay: bool = False,
) -> subprocess.Popen:
    """Spusť RustDesk klient na vzdálené ID. Vyžaduje nainstalovaný RD."""
    peer_id = str(peer_id or "").strip()
    if not peer_id:
        raise ValueError("Chybí RustDesk ID")
    exe = find_rustdesk()
    if exe is None:
        raise FileNotFoundError(
            "RustDesk není nainstalovaný na tomto PC. "
            "V Monitor → Nastavení → Připravit tento PC."
        )

    password = str(password or "")
    cmd = [str(exe), "--connect", peer_id]
    if password:
        cmd.extend(["--password", password])
    if relay:
        cmd.append("--relay")
    kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "start_new_session": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(cmd, **kwargs)


def _stop_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
    except Exception:
        pass


def _close_windows_mac(peer_id: str) -> bool:
    """Zavři RD okno session (Cmd+W / podle názvu)."""
    peer_id = peer_id.strip()
    script = f'''
    tell application "System Events"
      if not (exists process "RustDesk") then return false
      tell process "RustDesk"
        set frontmost to true
        set closedOne to false
        repeat with w in (every window)
          try
            set n to name of w as text
            if n contains "{peer_id}" then
              perform action "AXPress" of (first button whose subrole is "AXCloseButton") of w
              set closedOne to true
            end if
          end try
        end repeat
        if closedOne then return true
        keystroke "w" using command down
        return true
      end tell
    end tell
    '''
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return result.returncode == 0
    except Exception:
        return False


def _close_windows_win(peer_id: str) -> bool:
    """Zavři HWND, jejichž titulek obsahuje peer ID (session okno)."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    WM_CLOSE = 0x0010
    peer = peer_id.strip().lower()
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def enum_proc(hwnd, _lparam):  # type: ignore[no-untyped-def]
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or ""
        low = title.lower()
        if "rustdesk" not in low and peer not in low:
            return True
        if peer and peer in low:
            found.append(hwnd)
        elif "rustdesk" in low and ("-" in title or "—" in title or len(title) > 20):
            found.append(hwnd)
        return True

    user32.EnumWindows(enum_proc, 0)
    for hwnd in found:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    return bool(found)


def disconnect(proc: subprocess.Popen | None = None, peer_id: str = "") -> None:
    """Ukonči session: nejdřív PID, pak zavři RD okno s daným ID."""
    _stop_proc(proc)
    peer_id = str(peer_id or "").strip()
    if not peer_id:
        return
    time.sleep(0.05)
    if sys.platform == "darwin":
        _close_windows_mac(peer_id)
    elif sys.platform == "win32":
        _close_windows_win(peer_id)
    else:
        try:
            subprocess.run(
                ["wmctrl", "-c", peer_id],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass


def device_uses_rustdesk(device: dict | None) -> bool:
    if not isinstance(device, dict):
        return False
    backend = str(device.get("stream") or device.get("backend") or "auto").lower()
    rd_id = str(device.get("rustdesk_id") or "").strip()
    if backend in ("rustdesk", "rd"):
        return bool(rd_id)
    if backend in ("webrtc", "vibe", "own"):
        return False
    return bool(rd_id)
