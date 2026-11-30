@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

echo === Monitor portable build (Windows) ===
echo Vystup: jedna slozka ke kopirovani. Bez instalace.
echo.

set "PYLAUNCH="
py -3.14 -c "import sys; raise SystemExit(0 if sys.version_info[:2]==(3, 14) and sys.maxsize>2**32 else 1)" >nul 2>&1
if not errorlevel 1 set "PYLAUNCH=py -3.14"
if not defined PYLAUNCH (
  py -3.12 -c "import sys; raise SystemExit(0 if sys.version_info[:2]==(3, 12) and sys.maxsize>2**32 else 1)" >nul 2>&1
  if not errorlevel 1 set "PYLAUNCH=py -3.12"
)
if not defined PYLAUNCH (
  py -3 -c "import sys; raise SystemExit(0 if sys.version_info[:2]>=(3, 11) and sys.maxsize>2**32 else 1)" >nul 2>&1
  if not errorlevel 1 set "PYLAUNCH=py -3"
)
if not defined PYLAUNCH (
    echo Potrebuji Python 3.11+ 64-bit ^(doporuceno 3.12 / 3.14^).
    echo Stahni z https://www.python.org/downloads/windows/
    pause
    exit /b 1
)
echo Pouzivam: %PYLAUNCH%

rem PyInstaller NESMI stavet na sitovem/cloud disku (Y:\, iCloud, …).
rem WinError 64 = EndUpdateResource na sitove ceste.
set "LOCAL_ROOT=%LOCALAPPDATA%\monitor-plocha"
set "BENV=%LOCAL_ROOT%\build-venv"
set "WORK=%LOCAL_ROOT%\pyi-work"
set "DIST=%LOCAL_ROOT%\pyi-dist"
set "OUT=%LOCAL_ROOT%\Monitor-portable"
set "ZIP=%LOCAL_ROOT%\Monitor-portable.zip"

echo Build bezi na mistnim disku:
echo   %LOCAL_ROOT%
echo ^(zdrojovy kod muze zustat na Y:\ — vystup ne^)
echo.

if not exist "%BENV%\Scripts\python.exe" (
    echo Vytvarim build venv...
    %PYLAUNCH% -m venv "%BENV%"
    if errorlevel 1 (
        echo Venv selhal.
        pause
        exit /b 1
    )
)

echo Instaluji zavislosti + PyInstaller...
"%BENV%\Scripts\python.exe" -m pip install -U pip
"%BENV%\Scripts\python.exe" -m pip install -r "%~dp0requirements.txt" pyinstaller
if errorlevel 1 (
    echo pip selhal.
    pause
    exit /b 1
)

echo Cistim stare buildy na mistnim disku...
if exist "%WORK%" rmdir /s /q "%WORK%"
if exist "%DIST%" rmdir /s /q "%DIST%"
if exist "%OUT%" rmdir /s /q "%OUT%"
if exist "%ZIP%" del /f /q "%ZIP%"

echo Kompiluji portable slozku...
"%BENV%\Scripts\pyinstaller.exe" --noconfirm --clean ^
  --workpath "%WORK%" ^
  --distpath "%DIST%" ^
  "%~dp0vibe.spec"
if errorlevel 1 (
    echo.
    echo Build selhal.
    echo Kdyz zase uvidis WinError 64, over ze WORK/DIST jsou pod %%LOCALAPPDATA%%.
    pause
    exit /b 1
)

if not exist "%DIST%\Monitor\Monitor.exe" (
    echo Chybi %DIST%\Monitor\Monitor.exe
    pause
    exit /b 1
)

echo Pripravuji Monitor-portable...
mkdir "%OUT%" >nul 2>&1
xcopy /E /I /Y "%DIST%\Monitor\*" "%OUT%\" >nul
copy /Y "%~dp0aktualizace.ps1" "%OUT%\aktualizace.ps1" >nul
(
    echo Monitor — prenosna verze
    echo.
    echo Spust Monitor.exe v teto slozce.
    echo Celou slozku muzes kopirovat na USB / jine PC.
    echo Python ani instalator nejsou potreba.
    echo.
    echo Kdyz app spadne, vznikne vibe-crash.log vedle Monitor.exe.
    echo Pro ladeni: Spustit-debug.bat
    echo Autoaktualizace: GitHub Releases ^(*-win-x64.zip^).
    echo.
    echo Na Windows muze Defender poprve chvili kontrolovat soubory.
) > "%OUT%\CTI-ME.txt"

(
    echo @echo off
    echo cd /d "%%~dp0"
    echo echo Spoustim Monitor — chyby zustanou v tomto okne.
    echo Monitor.exe
    echo echo.
    echo echo Exit code: %%ERRORLEVEL%%
    echo if exist vibe-crash.log type vibe-crash.log
    echo pause
) > "%OUT%\Spustit-debug.bat"

echo Balim ZIP...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Compress-Archive -Path '%OUT%\*' -DestinationPath '%ZIP%' -Force"
if errorlevel 1 (
    echo ZIP se nepodaril — slozka je ale hotova.
) else (
    echo ZIP: %ZIP%
)

rem Volitelna kopie ZIP zpet k projektu (i na Y:\) — jen hotovy archiv, ne temp build.
if exist "%ZIP%" (
    copy /Y "%ZIP%" "%~dp0Monitor-portable.zip" >nul 2>&1
    if not errorlevel 1 echo Kopie ZIP: %~dp0Monitor-portable.zip
)

echo.
echo Hotovo — portable bez instalace.
echo Slozka: %OUT%
echo ZIP:    %ZIP%
echo Spust:  Monitor.exe uvnitr slozky.
echo.
explorer "%OUT%"
pause
endlocal
