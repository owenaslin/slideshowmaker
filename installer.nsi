Unicode True

!define APP_NAME  "Video Slideshow Maker"
!define APP_EXE   "SlideshowMaker.exe"
!define APP_DIR   "SlideshowMaker"

Name    "${APP_NAME}"
OutFile "SlideshowMaker-${APP_VERSION}-Setup.exe"

; Install to the user's local Programs folder — no admin rights needed.
InstallDir      "$LOCALAPPDATA\Programs\${APP_DIR}"
InstallDirRegKey HKCU "Software\${APP_DIR}" "InstallDir"
RequestExecutionLevel user

Page instfiles

Section "Install"
  SetOutPath "$INSTDIR"
  File /r "dist\${APP_DIR}\*.*"

  WriteUninstaller "$INSTDIR\Uninstall.exe"

  ; Desktop and Start-menu shortcuts
  CreateShortcut "$DESKTOP\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}"
  CreateDirectory "$SMPROGRAMS\${APP_NAME}"
  CreateShortcut  "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}"
  CreateShortcut  "$SMPROGRAMS\${APP_NAME}\Uninstall.lnk"   "$INSTDIR\Uninstall.exe"

  ; Register with Windows "Apps & features" so the app can be uninstalled normally.
  WriteRegStr HKCU \
    "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_DIR}" \
    "DisplayName"    "${APP_NAME}"
  WriteRegStr HKCU \
    "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_DIR}" \
    "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU \
    "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_DIR}" \
    "DisplayVersion"  "${APP_VERSION}"
  WriteRegStr HKCU \
    "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_DIR}" \
    "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU \
    "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_DIR}" \
    "Publisher"       "Owen Aslin"
  WriteRegDWORD HKCU \
    "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_DIR}" \
    "NoModify" 1
  WriteRegDWORD HKCU \
    "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_DIR}" \
    "NoRepair"  1
SectionEnd

Section "Uninstall"
  RMDir /r "$INSTDIR"
  Delete "$DESKTOP\${APP_NAME}.lnk"
  RMDir /r "$SMPROGRAMS\${APP_NAME}"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_DIR}"
  DeleteRegKey HKCU "Software\${APP_DIR}"
SectionEnd
