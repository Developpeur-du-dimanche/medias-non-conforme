@echo off
rem Cree dist\MediaNonConforme.exe
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" python -m venv .venv || goto :err
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt pyinstaller || goto :err
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --onefile --windowed --name MediaNonConforme ^
  --add-data "%CD%\medianc\languages.txt;medianc" --specpath build ^
  --exclude-module tkinter --exclude-module unittest app.py || goto :err
echo.
echo Termine : dist\MediaNonConforme.exe
exit /b 0
:err
echo.
echo La compilation a echoue.
exit /b 1
