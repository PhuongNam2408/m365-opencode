@echo off
rem Real end-to-end test runner (see devtools\e2e_runner.py).  start_e2e.bat  |  start_e2e.bat login
setlocal
cd /d "%~dp0.."
title m365 e2e runner
if not exist ".venv\Scripts\python.exe" (
  echo Setting up .venv, once...
  python -m venv .venv || goto end
)
.venv\Scripts\python.exe -c "import playwright, PyInstaller" 2>nul || .venv\Scripts\python.exe -m pip install -q -r bridge\requirements.txt pyinstaller || goto end
:run
.venv\Scripts\python.exe devtools\e2e_runner.py %*
if %errorlevel%==75 goto run
:end
pause
