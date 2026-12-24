; YouTube University — Windows installer (NSIS 3 / Modern UI 2)
;
; Per-user install (no administrator rights needed):
;   program files : %LOCALAPPDATA%\Programs\YouTubeUniversity
;   user data     : %LOCALAPPDATA%\YouTubeUniversity\data   (settings, playlists, token)
;
; Build:  makensis /DAPP_VERSION=1.4.0 packaging\installer.nsi
; Produces: dist\installer\YouTubeUniversity-Setup-<version>.exe

Unicode true

!ifndef APP_VERSION
  !define APP_VERSION "1.4.0"
!endif

!define APP_NAME "YouTube University"
!define APP_ID "YouTubeUniversity"
!define APP_EXE "YouTubeUniversity.exe"
!define APP_PUBLISHER "thfritzmann"
!define APP_URL "https://github.com/thfritzmann/youtube-university"
!define SOURCE_DIR "..\dist\YouTubeUniversity"
!define OUTPUT_DIR "..\dist\installer"

Name "${APP_NAME} ${APP_VERSION}"
Caption "${APP_NAME} ${APP_VERSION} Setup"
BrandingText "${APP_NAME} ${APP_VERSION}"
OutFile "${OUTPUT_DIR}\${APP_ID}-Setup-${APP_VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\${APP_ID}"
InstallDirRegKey HKCU "Software\${APP_ID}" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUninstDetails show

!include "MUI2.nsh"

!define MUI_ABORTWARNING
!define MUI_ICON "assets\app.ico"
!define MUI_UNICON "assets\app.ico"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "${APP_NAME} is installed"
!define MUI_FINISHPAGE_TEXT "${APP_NAME} turns textbooks into living YouTube playlists.$\r$\n$\r$\nSign in with Google inside the app to publish playlists, or try it locally first.$\r$\n$\r$\nSetup guide: https://github.com/thfritzmann/youtube-university"
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "Launch ${APP_NAME}"
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey "ProductName" "${APP_NAME}"
VIAddVersionKey "FileDescription" "${APP_NAME} Setup"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "ProductVersion" "${APP_VERSION}"
VIAddVersionKey "CompanyName" "${APP_PUBLISHER}"
VIAddVersionKey "LegalCopyright" "Personal project - not affiliated with YouTube or Google"

; ---------------------------------------------------------------------------
; Install
; ---------------------------------------------------------------------------
Section "YouTube University" SecMain
  SectionIn RO
  SetOutPath "$INSTDIR"
  SetOverwrite on
  File /r "${SOURCE_DIR}\*.*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  ; Shortcuts
  CreateDirectory "$SMPROGRAMS\${APP_NAME}"
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}" "" "$INSTDIR\${APP_EXE}" 0
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\Uninstall ${APP_NAME}.lnk" "$INSTDIR\Uninstall.exe"
  CreateShortCut "$DESKTOP\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}" "" "$INSTDIR\${APP_EXE}" 0

  ; Add/Remove Programs entry (per user)
  WriteRegStr HKCU "Software\${APP_ID}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "Software\${APP_ID}" "Version" "${APP_VERSION}"
  !define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP_NAME}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "${APP_PUBLISHER}"
  WriteRegStr HKCU "${UNINST_KEY}" "URLInfoAbout" "${APP_URL}"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
SectionEnd

; ---------------------------------------------------------------------------
; Uninstall
; ---------------------------------------------------------------------------
Section "Uninstall"
  Delete "$DESKTOP\${APP_NAME}.lnk"
  RMDir /r "$SMPROGRAMS\${APP_NAME}"

  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}"
  DeleteRegKey HKCU "Software\${APP_ID}"

  ; Remove the program files (the uninstaller removes itself afterwards)
  RMDir /r "$INSTDIR"

  ; Offer to remove settings, playlists and the stored Google token.
  ; /SD IDNO makes silent uninstalls keep the user's data unless IDYES is the default.
  MessageBox MB_YESNO|MB_ICONQUESTION "Also delete your ${APP_NAME} settings and saved playlists?$\r$\n$\r$\nYes = remove them.  No = keep them for next time." /SD IDNO IDNO skip_data
  RMDir /r "$LOCALAPPDATA\${APP_ID}"
  skip_data:
SectionEnd
