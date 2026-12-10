@echo off
REM PHONE SENSOR MODE - starts the dashboard with https so a phone on the same Wi-Fi can send its accelerometer + GPS. Double-click this file.
cd /d "%~dp0"

set "PY=python"
where python >nul 2>nul || set "PY=py -3"

REM If this Python already has the YOLO library (ultralytics), use it directly so the
REM trained model in models\road_damage.pt is used. Otherwise use a private venv.
%PY% -c "import ultralytics" >nul 2>nul
if not errorlevel 1 goto have_yolo

if not exist "venv\Scripts\python.exe" (
    echo Creating virtual environment...
    %PY% -m venv venv
    if errorlevel 1 (
        echo Could not create the virtual environment. Install Python 3.9+ from python.org
        echo and tick "Add Python to PATH", then run this file again.
        pause
        exit /b 1
    )
)
set "PY=venv\Scripts\python.exe"
echo NOTE: YOLO library not found, so the demo detector is used.
echo       To use your trained model run:  pip install -r requirements-yolo.txt
goto install

:have_yolo
echo Using your Python with the YOLO library - trained model will be used.

:install
echo Installing / checking requirements...
%PY% -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 (
    echo pip install failed - check your internet connection and try again.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo  PHONE SENSOR MODE
echo  1. Phone and laptop on the SAME Wi-Fi / hotspot.
echo  2. On the phone open the https address printed below + /phone
echo  3. Tap "Advanced" then "Proceed" on the certificate warning.
echo  If Windows asks about the firewall, click "Allow access".
echo ============================================================
echo.
start "" https://127.0.0.1:5000
%PY% app.py --https
pause
