; m365-opencode - Windows installer (NSIS 3, Unicode). Per-user install: no admin rights needed.
; Build: dist\m365 (PyInstaller) and opencode.exe:
;   makensis -DVERSION=0.1.0 -DOPENCODE=..\dist\opencode.exe packaging\installer.nsi
; Output: dist\m365-opencode-setup-<VERSION>.exe
Unicode true
ManifestDPIAware true
RequestExecutionLevel user
SetCompressor /SOLID lzma

!ifndef VERSION
  !define VERSION "0.1.3"
!endif
!ifndef OPENCODE
  !define OPENCODE "..\dist\opencode.exe"
!endif
!ifndef DIST
  !define DIST "..\dist\m365"
!endif
!define APP "m365-opencode"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP}"

Name "${APP} ${VERSION}"
OutFile "..\dist\${APP}-setup-${VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\${APP}"
InstallDirRegKey HKCU "Software\${APP}" "InstallDir"
BrandingText "${APP} ${VERSION}"

VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "${APP}"
VIAddVersionKey "FileDescription" "${APP} setup"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "PhuongNam2408"

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "WinMessages.nsh"

!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "Install ${APP} ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "m365-opencode is OpenCode (a coding assistant in the terminal) using Microsoft 365 Copilot through Microsoft Edge as its model.$\r$\n$\r$\nSetup copies the program into your user folder (no admin rights needed), adds it to PATH and creates Start Menu shortcuts.$\r$\n$\r$\nRequires: Windows 10/11, Microsoft Edge, a Microsoft 365 account with Copilot."
!define MUI_FINISHPAGE_TITLE "${APP} is installed"
!define MUI_FINISHPAGE_TEXT "Open a NEW terminal window and type:$\r$\n$\r$\n    m365 login    (first time: sign in to Copilot in Edge)$\r$\n    m365          (in your project folder)$\r$\n$\r$\nThe Edge sign-in and logs are in %USERPROFILE%\.m365, the OpenCode config in %USERPROFILE%\.config\opencode; both are kept when you uninstall."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Sign in to Copilot now (m365 login)"
!define MUI_FINISHPAGE_RUN_FUNCTION RunLogin

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Function RunLogin
  Exec '"$SYSDIR\cmd.exe" /k ""$INSTDIR\m365.exe" login"'
FunctionEnd

; --- user PATH ---------------------------------------------------------------------------------------
; Edited by PowerShell (no 1024-char string limit like NSIS; keeps REG_EXPAND_SZ and unexpanded %VARS%).
; -Command is not subject to the script execution policy.
!define PS `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command`
!define PS_OPEN "$$k=[Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment',$$true); $$p=[string]$$k.GetValue('Path','','DoNotExpandEnvironmentNames'); $$d='$INSTDIR'; $$a=@($$p.Split(';') | Where-Object { $$_ -ne '' });"

Section "m365-opencode" SecMain
  SectionIn RO
  ; a running m365.exe (m365-opencode.exe up to 0.1.2) would lock its files
  nsExec::ExecToStack '"$SYSDIR\cmd.exe" /c tasklist | findstr /I /B /L "m365.exe m365-opencode.exe"'
  Pop $0
  ${If} $0 == 0
    MessageBox MB_OKCANCEL|MB_ICONEXCLAMATION "m365-opencode is running. Close every m365 and m365-bridge window, then press OK." IDOK +2
    Abort
  ${EndIf}

  SetOutPath "$INSTDIR"
  RMDir /r "$INSTDIR\_internal"        ; an upgrade must not keep files of the old version
  Delete "$INSTDIR\m365-opencode.exe" ; the program's name up to 0.1.2
  File "${DIST}\m365.exe"
  File "m365-opencode.cmd"             ; the old command name still works
  File /r "${DIST}\_internal"
  SetOutPath "$INSTDIR\opencode"
  File "/oname=opencode.exe" "${OPENCODE}"
  SetOutPath "$INSTDIR"

  WriteUninstaller "$INSTDIR\uninstall.exe"
  WriteRegStr HKCU "Software\${APP}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "PhuongNam2408"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\m365.exe"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "URLInfoAbout" "https://github.com/PhuongNam2408/m365-opencode"
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1

  ; command "m365" in every new terminal: the install dir goes on the user PATH
  nsExec::ExecToLog `${PS} "${PS_OPEN} if ($$a -notcontains $$d) { $$k.SetValue('Path', (($$a + $$d) -join ';'), 'ExpandString') }; exit 0"`
  Pop $0
  ${If} $0 != 0
    MessageBox MB_OK|MB_ICONEXCLAMATION "Could not add $INSTDIR to PATH (code $0).$\r$\nAdd this folder to your user Path environment variable yourself."
  ${Else}
    SendMessage ${HWND_BROADCAST} ${WM_SETTINGCHANGE} 0 "STR:Environment" /TIMEOUT=5000
  ${EndIf}

  ; Start Menu
  Delete "$SMPROGRAMS\${APP}\*.lnk"    ; shortcuts of an older version
  CreateDirectory "$SMPROGRAMS\${APP}"
  SetOutPath "$PROFILE"
  CreateShortcut "$SMPROGRAMS\${APP}\m365 (terminal).lnk" "$SYSDIR\cmd.exe" '/k echo m365-opencode: cd into your project folder, then type  m365' "$INSTDIR\m365.exe" 0
  CreateShortcut "$SMPROGRAMS\${APP}\m365 login (sign in to Copilot).lnk" "$SYSDIR\cmd.exe" '/k ""$INSTDIR\m365.exe" login"' "$INSTDIR\m365.exe" 0
  CreateShortcut "$SMPROGRAMS\${APP}\Uninstall m365-opencode.lnk" "$INSTDIR\uninstall.exe"
SectionEnd

Section "Uninstall"
  nsExec::ExecToLog `${PS} "${PS_OPEN} if ($$a -contains $$d) { $$k.SetValue('Path', (($$a | Where-Object { $$_ -ne $$d }) -join ';'), 'ExpandString') }; exit 0"`
  Pop $0
  SendMessage ${HWND_BROADCAST} ${WM_SETTINGCHANGE} 0 "STR:Environment" /TIMEOUT=5000

  Delete "$SMPROGRAMS\${APP}\*.lnk"
  RMDir "$SMPROGRAMS\${APP}"
  RMDir /r "$INSTDIR\_internal"
  Delete "$INSTDIR\m365.exe"
  Delete "$INSTDIR\m365-opencode.cmd"
  RMDir /r "$INSTDIR\opencode"
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "Software\${APP}"
SectionEnd
