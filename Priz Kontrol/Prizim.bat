@echo off
cd /d "%~dp0"

where pythonw >nul 2>nul
if not errorlevel 1 (
    start "" pythonw "shelly_gui.py"
    exit /b 0
)

where pyw >nul 2>nul
if not errorlevel 1 (
    start "" pyw -3 "shelly_gui.py"
    exit /b 0
)

where python >nul 2>nul
if not errorlevel 1 (
    python "shelly_gui.py"
    if errorlevel 1 pause
    exit /b 0
)

echo Python bulunamadi. PATH ayarini kontrol et.
pause
exit /b 1