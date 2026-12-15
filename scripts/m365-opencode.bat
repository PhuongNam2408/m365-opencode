@echo off
rem m365-opencode: mo OpenCode dung Copilot M365. Tu chay m365-bridge (cua so thu nho) neu chua chay.
rem Dung giong opencode:  m365-opencode  |  m365-opencode run "..."  |  m365-opencode D:\du-an
setlocal
set "ROOT=%~dp0.."
set "OC=%ROOT%\tools\opencode\opencode.exe"
where opencode >nul 2>nul && if not exist "%OC%" set "OC=opencode"
set "CONF=%USERPROFILE%\.config\opencode\opencode.jsonc"
if not exist "%CONF%" (
  mkdir "%USERPROFILE%\.config\opencode" 2>nul
  copy "%ROOT%\config\opencode.jsonc" "%CONF%" >nul
  echo Da tao cau hinh OpenCode: %CONF%
)
call :ready && goto run
echo Dang mo m365-bridge (Copilot qua Edge an)...
start "m365-bridge" /min cmd /c ""%~dp0m365-bridge.bat" serve"
for /l %%i in (1,1,90) do (
  call :ready && goto run
  >nul timeout /t 2
)
echo m365-bridge chua san sang. Xem cua so "m365-bridge" (co the can: m365-bridge login).
exit /b 1
:run
"%OC%" %*
exit /b %errorlevel%
:ready
powershell -NoProfile -Command "try { if ((Invoke-RestMethod -TimeoutSec 2 http://127.0.0.1:4143/health).ready) { exit 0 } } catch {}; exit 1"
exit /b %errorlevel%
