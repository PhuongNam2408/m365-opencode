@echo off
rem m365 from source (same commands as m365.exe):  m365 login  |  m365  |  m365 run "..."  |  m365 bridge [--show]
rem Needs .venv in the repo and tools\opencode\opencode.exe (or opencode on PATH).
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
exit /b %errorlevel%
