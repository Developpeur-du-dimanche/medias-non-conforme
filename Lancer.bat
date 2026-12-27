@echo off
cd /d "%~dp0"
fc /b requirements.txt ".venv\.ok" >nul 2>&1
if errorlevel 1 (
  echo Installation des dependances, patientez...
  if not exist ".venv\Scripts\python.exe" python -m venv .venv || goto :err
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :err
  copy /y requirements.txt ".venv\.ok" >nul
)
start "" ".venv\Scripts\pythonw.exe" app.py
exit /b 0
:err
echo.
echo L'installation a echoue. Python 3.10 ou plus est requis.
pause
exit /b 1
