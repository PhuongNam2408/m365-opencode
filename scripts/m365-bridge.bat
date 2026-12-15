@echo off
rem m365-bridge from source: Copilot M365 (through Edge) for OpenCode.  Usage:  m365-bridge login  |  m365-bridge serve [--show]
setlocal
set "ROOT=%~dp0.."
set "PY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo No .venv yet. Run: python -m venv "%ROOT%\.venv" ^&^& "%ROOT%\.venv\Scripts\pip" install -r "%ROOT%\bridge\requirements.txt"
  exit /b 1
)
set "PYTHONPATH=%ROOT%\bridge"
set "PYTHONUTF8=1"
"%PY%" -m m365_bridge %*
