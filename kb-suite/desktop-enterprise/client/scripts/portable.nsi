; Keep the payload beside the portable EXE until Electron exits the tray.
Unicode true
RequestExecutionLevel user
!include "FileFunc.nsh"
!include "WinMessages.nsh"
!include "x64.nsh"
!define PORTABLE_TITLE "${PRODUCT} · 免安装版"
Name "${PRODUCT}"
OutFile "${OUTPUT}"
Icon "${ICON_FILE}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "${PRODUCT}"
VIAddVersionKey "FileDescription" "${PRODUCT} Portable"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "Copyright (c) 2026"
SetCompressor zlib
CRCCheck on
AutoCloseWindow true
ShowInstDetails nevershow
Caption "WorkSwarm 企业桌面版 · 免安装版"
BrandingText "WorkSwarm Enterprise Desktop  ${VERSION}"
MiscButtonText "返回" "下一步" "取消" "关闭"
InstProgressFlags smooth
CompletedText "正在打开工作台…"
Page instfiles
LoadLanguageFile "${NSISDIR}\Contrib\Language files\SimpChinese.nlf"

Var launchMutex
Var workDir
Var ownedDir
Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "请在 64 位 Windows 上运行此应用。"
    Abort
  ${EndIf}
  System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Local\WorkSwarm.Enterprise.Portable") p .r0 ?e'
  Pop $1
  StrCpy $launchMutex $0
  ${If} $0 == 0
    MessageBox MB_ICONSTOP "无法初始化免安装版，请重试。"
    Abort
  ${EndIf}
  ${If} $1 == 183
    ; The first launcher owns extraction. Its Electron window may be hidden in the tray.
    FindWindow $2 "Chrome_WidgetWin_1" "${PORTABLE_TITLE}"
    ${If} $2 != 0
      System::Call 'user32::GetWindowThreadProcessId(p r2, *i .r3)'
      System::Call 'user32::AllowSetForegroundWindow(i r3)'
      ; The portable Electron window handles WM_APP + 1 on its UI thread.
      IntOp $4 ${WM_APP} + 1
      System::Call 'user32::PostMessageW(p r2, i r4, p 0, p 0)'
    ${EndIf}
    SetErrorLevel 0
    Quit
  ${EndIf}
FunctionEnd

Function cleanup
  StrCmp $ownedDir "" done
  SetOutPath "$EXEDIR"
  ; Never remove a pre-existing directory or follow a replaced directory link.
  System::Call 'kernel32::GetFileAttributesW(w "$ownedDir") i .r1'
  IntOp $1 $1 & 0x410
  IntCmp $1 16 0 done done
  RMDir /r "$ownedDir"
  StrCpy $ownedDir ""
  done:
FunctionEnd

Function .onInstFailed
  Call cleanup
FunctionEnd

Section
  System::Call 'ole32::CoCreateGuid(g .r0) i .r1'
  StrCmp $1 0 0 failed
  StrCpy $0 $0 8 1
  StrCpy $workDir "$EXEDIR\.ws-$0"
  System::Call 'kernel32::CreateDirectoryW(w "$workDir", p 0) i .r1'
  StrCmp $1 0 failed
  StrCpy $1 $workDir 2
  ${If} $1 == "\\"
    StrCpy $1 $workDir "" 2
    StrCpy $ownedDir "\\?\UNC\$1"
  ${Else}
    StrCpy $ownedDir "\\?\$workDir"
  ${EndIf}
  StrCpy $INSTDIR "$ownedDir"
  ClearErrors
  SetOutPath "$INSTDIR"
  IfErrors failed
  SetOverwrite on
  SetDetailsPrint textonly
  DetailPrint "正在将工作台和本地主 Agent 解压到程序所在目录…"
  SetDetailsPrint none
  ClearErrors
  !include "${FILE_LIST}"
  IfErrors failed
  IfFileExists "$INSTDIR\resources\app.asar" 0 failed
  IfFileExists "$INSTDIR\resources\swarm-backend\workswarm.exe" 0 failed
  IfFileExists "$INSTDIR\${PRODUCT}.exe" 0 failed
  System::Call 'kernel32::SetEnvironmentVariableW(w "PORTABLE_EXECUTABLE_DIR", w "$EXEDIR")'
  System::Call 'kernel32::SetEnvironmentVariableW(w "WORKSWARM_PORTABLE_WINDOW_TITLE", w "${PORTABLE_TITLE}")'
  System::Call 'kernel32::SetEnvironmentVariableW(w "PORTABLE_EXECUTABLE_FILE", w "$EXEPATH")'
  System::Call 'kernel32::SetEnvironmentVariableW(w "PORTABLE_EXECUTABLE_APP_FILENAME", w "${PRODUCT}.exe")'
  ${GetParameters} $R0
  SetDetailsPrint textonly
  DetailPrint "正在打开工作台…"
  HideWindow
  ClearErrors
  ExecWait '"$workDir\${PRODUCT}.exe" $R0' $0
  IfErrors failed
  SetErrorLevel $0
  Goto done
  failed:
    SetErrorLevel 1
    MessageBox MB_ICONSTOP "启动失败。请将免安装版移至有写入权限、空间充足的短路径文件夹后重试。" /SD IDOK
  done:
    Call cleanup
SectionEnd
