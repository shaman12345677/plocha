# Monitor

Lehký ovládací panel pro více PC na jednom monitoru: přepínání vstupů (DDC), PIP přes **RustDesk** a LAN sync mezi instancemi.

Dřívější WebRTC stream (aiortc) zůstává jako fallback, když zařízení nemá RustDesk ID.

## Co umí

- Panel vždy nahoře (volitelně) + na Windows tray
- Přepínání HDMI/DP vstupů monitoru (DDC) se syncem po LAN
- PIP = RustDesk session na druhé PC (kvalita / vstup / schránka řeší RD)
- Tišší instalace RD jako služby + společné heslo
- Automatické předání RD ID/hesla mezi PC na LAN (UDP)
- Autoaktualizace z GitHub Releases (i privátní repo + PAT)

## Rychlý start (Windows)

1. Stáhni `Monitor-*-win-x64.zip` z [Releases](https://github.com/shaman12345677/plocha/releases)
2. Rozbal a spusť `Monitor.exe`
3. Nastavení → **PIP** → společné RD heslo → **Připravit tento PC** (jednou UAC)
4. Totéž na ostatních PC se **stejným heslem**
5. Po chvíli se ID doplní sama → klik na zařízení otevře RustDesk

## Rychlý start (macOS)

1. Release `Monitor-*-macos-arm64.dmg` (podepsaný + notarizovaný) → přetáhni `Monitor.app` do Applications, nebo vývoj: `./spustit.command`
2. Nastavení → společné heslo → **Připravit tento PC**
3. Jednou povol RustDesk: **Zpřístupnění** + **Nahrávání obrazovky**
4. Po přípravě má RD běžet na pozadí (služba / Login Items); bez toho se k Macu nepřipojíš, když RD není ručně otevřený

Podrobnosti: [`RUSTDESK.txt`](RUSTDESK.txt)

### Build + notarizace (Mac)

Podepisování: nastav cestu k Developer ID / App Store Connect API klíči
(`.p8`) přes `.env.build` (viz [`.env.build.example`](.env.build.example)),
nebo lokální složku `Podpis` vedle projektu — **do gitu nepatří**.

```bash
./build_mac.sh
```

Vznikne `Monitor.app` (v `/tmp/...`) + `dist-mac/Monitor-*-macos-arm64.dmg` připravený na GitHub Release.  
Entitlements: [`packaging/entitlements.mac.plist`](packaging/entitlements.mac.plist).  
Výchozí RD heslo, Key, servery ani IP/ID ve zdroji nejsou — každý si je vyplní v Nastavení.

## Nastavení

| Sekce | Účel |
| --- | --- |
| Monitor | Jména PC, vstupy, třetí PC, always-on-top |
| Widget | Vzhled panelu |
| PIP | RD host (heslo, připravit PC), ID/hesla zařízení, barvy PIP |
| Myš/klávesnice | Efekty vstupu (u WebRTC PIP) |
| Aktualizace | Token, zapnutí auto-update, kontrola teď |

Lokální config: `settings.json` (gitignored). Veřejný release se kontroluje bez tokenu.

Token jen když repozitář zůstane soukromý:

- `update_token.txt` vedle `Monitor.exe` / ve složce projektu, nebo
- pole v Nastavení, nebo
- env `MONITOR_GH_TOKEN`

Vzor: [`update_token.txt.example`](update_token.txt.example)  
PAT potřebuje čtení Releases (`repo` / Contents: Read). Do gitu ani do release zipu token nepatří.

## Autoaktualizace

Po startu (a denně) Monitor zkontroluje `releases/latest`. Nový zip → `aktualizace.ps1` (Win) / `aktualizace.sh` (Mac) → restart.

Manuálně: Nastavení → **Zkontrolovat teď**.

## Vývoj

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py              # nebo ./spustit.command / spustit.bat
```

Windows portable:

```bat
build_win.bat
```

macOS notarizovaný `.app` (lokálně, viz Podpis):

```bash
./build_mac.sh
```

CI: workflow **Build Windows portable** / tag `v*` → **Release Monitor** (Win zip; Mac notarizace = `build_mac.sh`).

## Struktura (hlavní)

| Soubor | Role |
| --- | --- |
| `main.py` | UI panel, nastavení, PIP / RD connect |
| `rustdesk_bridge.py` | Instalace RD, služba, heslo, connect |
| `input_sync.py` | LAN UDP: aktivní vstup + RD credentials |
| `monitors.py` | DDC vstupy monitoru |
| `update_check.py` | GitHub Releases update |
| `stream_rtc.py` / `stream_control.py` | Legacy WebRTC stream + vstup |

## Licence / poznámky

Privátní repo. RustDesk je samostatný projekt třetí strany — Monitor ho jen instaluje a spouští.
