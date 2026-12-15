@echo off
rem m365-opencode from source: OpenCode with Copilot M365; starts m365-bridge (minimized window) when needed.
rem Same arguments as opencode:  m365-opencode  |  m365-opencode run "..."  |  m365-opencode D:\project
setlocal
set "ROOT=%~dp0.."
set "OC=%ROOT%\tools\opencode\opencode.exe"
where opencode >nul 2>nul && if not exist "%OC%" set "OC=opencode"
set "CONF=%USERPROFILE%\.config\opencode\opencode.jsonc"
if not exist "%CONF%" (
  mkdir "%USERPROFILE%\.config\opencode" 2>nul
  copy "%ROOT%\config\opencode.jsonc" "%CONF%" >nul
  echo Created the OpenCode config: %CONF%
)
call :ready && goto run
echo Starting m365-bridge (Copilot through a hidden Edge)...
start "m365-bridge" /min cmd /c ""%~dp0m365-bridge.bat" serve"
for /l %%i in (1,1,90) do (
  call :ready && goto run
  >nul timeout /t 2
)
echo m365-bridge is not ready. Check the "m365-bridge" window (you may need: m365-bridge login).
exit /b 1
:run
"%OC%" %*
exit /b %errorlevel%
:ready
powershell -NoProfile -Command "try { if ((Invoke-RestMethod -TimeoutSec 2 http://127.0.0.1:4143/health).ready) { exit 0 } } catch {}; exit 1"
exit /b %errorlevel%
