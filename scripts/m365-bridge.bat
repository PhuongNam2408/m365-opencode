@echo off
rem m365-bridge: Copilot M365 (qua Edge) cho OpenCode.  Dùng:  m365-bridge login  |  m365-bridge serve [--show]
setlocal
set "ROOT=%~dp0.."
set "PY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Chua co .venv. Chay: python -m venv "%ROOT%\.venv" ^&^& "%ROOT%\.venv\Scripts\pip" install -r "%ROOT%\bridge\requirements.txt"
  exit /b 1
)
set "PYTHONPATH=%ROOT%\bridge"
set "PYTHONUTF8=1"
"%PY%" -m m365_bridge %*
