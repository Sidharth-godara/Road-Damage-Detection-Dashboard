@echo off
REM Puts the dashboard online for free (Hugging Face Spaces). Double-click this file.
cd /d "%~dp0"
set "PY=python"
where python >nul 2>nul || set "PY=py -3"
if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"
%PY% -m pip install --disable-pip-version-check -q huggingface_hub
%PY% deploy_to_huggingface.py
pause
