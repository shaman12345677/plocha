@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

py -3.14 -c "import sys; raise SystemExit(0 if sys.version_info[:2]==(3, 14) and sys.maxsize>2**32 else 1)" >nul 2>&1
if errorlevel 1 (
    echo.
    echo Potrebuji Python 3.14 ve 64 bitech.
    echo Z https://www.python.org/downloads/windows/ stahni "Windows installer (64-bit)".
    echo Ne 32-bit a ne z Microsoft Store. Pri instalaci zaskrtni "Add python.exe to PATH".
    echo.
    pause
    exit /b 1
)

rem Prostredi patri na mistni disk. Ze sdilene slozky X: nebo iCloudu Qt knihovny nectou.
set "VENV=%LOCALAPPDATA%\vibe-plocha\venv"
set "REMAKE=0"
if not exist "%VENV%\Scripts\python.exe" set "REMAKE=1"
if exist "%VENV%\Scripts\python.exe" (
    "%VENV%\Scripts\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info[:2]==(3, 14) and sys.maxsize>2**32 else 1)" >nul 2>&1
    if errorlevel 1 set "REMAKE=1"
)
if "!REMAKE!"=="1" (
    echo Vytvarim prostredi pro Python 3.14 na mistnim disku...
    if exist "%VENV%" rmdir /s /q "%VENV%"
    py -3.14 -m venv "%VENV%"
    if errorlevel 1 (
        echo Vytvoreni prostredi selhalo.
        pause
        exit /b 1
    )
)

"%VENV%\Scripts\python.exe" -c "import PyQt6, aiortc, aiohttp, mss, dxcam, cv2" >nul 2>&1
if errorlevel 1 (
    echo Instaluji zavislosti, prvni spusteni chvili trva...
    "%VENV%\Scripts\python.exe" -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo Instalace zavislosti selhala.
        pause
        exit /b 1
    )
)
"%VENV%\Scripts\python.exe" -c "import cv2, dxcam" >nul 2>&1
if errorlevel 1 (
    echo Doinstalovavam OpenCV + dxcam pro Desktop Duplication...
    "%VENV%\Scripts\python.exe" -m pip install -U "opencv-python-headless>=4.8" "dxcam>=0.3.0"
    if errorlevel 1 (
        echo OpenCV/dxcam se nenainstalovaly — stream pujde pomalejsí přes mss.
    )
)

set "QT_ROOT=%VENV%\Lib\site-packages\PyQt6\Qt6"
set "QWINDOWS=%QT_ROOT%\plugins\platforms\qwindows.dll"
if not exist "%QWINDOWS%" (
    echo Chybi Qt plugin qwindows.dll, instaluji PyQt6 znovu...
    "%VENV%\Scripts\python.exe" -m pip install --force-reinstall --no-cache-dir PyQt6
)
if not exist "%QWINDOWS%" (
    echo.
    echo Qt plugin se nenainstaloval. Obsah slozky:
    dir "%QT_ROOT%\plugins\platforms"
    pause
    exit /b 1
)

echo Pripravuji Qt knihovny...
if not exist "%VENV%\Scripts\platforms" mkdir "%VENV%\Scripts\platforms"
rem Hardlink/copy muze hlasit "soubor prave vyuziva jiny proces" — to je OK, DLL uz je na miste.
for %%F in ("%QT_ROOT%\bin\*.dll") do (
    if not exist "%VENV%\Scripts\%%~nxF" (
        mklink /H "%VENV%\Scripts\%%~nxF" "%%F" >nul 2>&1
        if errorlevel 1 copy /Y "%%F" "%VENV%\Scripts" >nul 2>&1
    )
)
for %%F in ("%QT_ROOT%\plugins\platforms\*.dll") do (
    if not exist "%VENV%\Scripts\platforms\%%~nxF" (
        mklink /H "%VENV%\Scripts\platforms\%%~nxF" "%%F" >nul 2>&1
        if errorlevel 1 copy /Y "%%F" "%VENV%\Scripts\platforms" >nul 2>&1
    )
)
echo [Paths]> "%VENV%\Scripts\qt.conf"
echo Prefix = ../Lib/site-packages/PyQt6/Qt6>> "%VENV%\Scripts\qt.conf"
echo Plugins = plugins>> "%VENV%\Scripts\qt.conf"
echo Binaries = bin>> "%VENV%\Scripts\qt.conf"
echo LibraryExecutables = bin>> "%VENV%\Scripts\qt.conf"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-ChildItem -LiteralPath '%VENV%' -Recurse -Include *.dll,*.pyd -ErrorAction SilentlyContinue | Unblock-File" >nul 2>&1
set "QT_PLUGIN_PATH=%QT_ROOT%\plugins"
set "QT_QPA_PLATFORM_PLUGIN_PATH=%VENV%\Scripts\platforms"
set "PATH=%VENV%\Scripts\platforms;%QT_ROOT%\bin;%PATH%"
echo Spoustim okno. Cerne okno nech otevrene, dokud Monitor bezi.
"%VENV%\Scripts\python.exe" -u "%~dp0main.py"
if errorlevel 1 (
    echo.
    echo Spusteni selhalo.
    pause
    exit /b 1
)
endlocal
