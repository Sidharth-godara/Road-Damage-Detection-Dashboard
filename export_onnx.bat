@echo off
REM Converts models\road_damage.pt to models\road_damage.onnx (for the free Render plan).
cd /d "%~dp0"
if exist venv\Scripts\python.exe (set PY=venv\Scripts\python.exe) else (set PY=python)
%PY% -m pip install -q -r requirements-yolo.txt onnx onnxslim
%PY% scripts\export_onnx.py
pause
