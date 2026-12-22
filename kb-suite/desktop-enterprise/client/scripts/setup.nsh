!ifndef BUILD_UNINSTALLER
  !define MUI_CUSTOMFUNCTION_ABORT setupAbort
  Var setupStage
  Var setupPhase
  Var replaceExisting

  !macro unpackPart archive index total
    Call checkSetupCancel
    SetDetailsPrint textonly
    DetailPrint "正在安装文件（${index}/${total}）"
    SetDetailsPrint none
    SetCompress off
    File /oname=$PLUGINSDIR\part.7z "${archive}"
    SetCompress auto
    Call checkSetupCancel
    Nsis7z::Extract "$PLUGINSDIR\part.7z"
    Delete "$PLUGINSDIR\part.7z"
    Call checkSetupCancel
  !macroend

  !macro customHeader
    Function setupAbort
      StrCmp $setupPhase "" done
      StrCmp $setupPhase "staging" 0 wait
      StrCpy $setupPhase "cancel"
      EnableWindow $mui.Button.Cancel 0
      SendMessage $mui.InstFilesPage.Text ${WM_SETTEXT} 0 "STR:正在取消，等待当前文件组解压完成…"
      wait:
      Abort
      done:
    FunctionEnd

    Function cleanSetupStage
      StrCmp $setupStage "" done
      SetOutPath "$PLUGINSDIR"
      System::Call 'kernel32::GetFileAttributesW(w "$setupStage") i.r0'
      IntOp $0 $0 & 0x410
      IntCmp $0 0x10 0 done done
      RMDir /r "\\?\$setupStage"
      StrCpy $setupStage ""
      done:
    FunctionEnd

    Function checkSetupCancel
      StrCmp $setupPhase "cancel" 0 done
      SetDetailsPrint textonly
      DetailPrint "正在清理临时文件…"
      Call cleanSetupStage
      SetErrorLevel 1
      Quit
      done:
    FunctionEnd

    Function .onInstFailed
      Call cleanSetupStage
    FunctionEnd

    Function .onGUIEnd
      Call cleanSetupStage
    FunctionEnd

    Function prepareSetup
      ; Stage beside the destination so publication only renames a directory.
      ${StdUtils.GetParentPath} $0 "$INSTDIR"
      StrCmp $0 "" stageFailed
      StrCpy $1 "$INSTDIR" 2
      StrCmp $1 "\\" stageFailed
      CreateDirectory "$0"
      System::Call 'ole32::CoCreateGuid(g .r1) i.r2'
      StrCmp $2 0 0 stageFailed
      StrCpy $1 "$0\.ws-$1"
      System::Call 'kernel32::CreateDirectoryW(w r1, p 0) i.r2'
      StrCmp $2 0 stageFailed
      StrCpy $setupStage $1
      ClearErrors
      ; Runtime files can be deeply nested even with the default install folder.
      SetOutPath "\\?\$setupStage"
      IfErrors stageFailed
      StrCpy $setupPhase "staging"
      IfSilent +2
      EnableWindow $mui.Button.Cancel 1
      !insertmacro stageParts
      ClearErrors
      File "/oname=${UNINSTALL_FILENAME}" "${UNINSTALLER_OUT_FILE}"
      IfErrors stageFailed
      IfSilent +2
      EnableWindow $mui.Button.Cancel 0
      Call checkSetupCancel
      StrCpy $setupPhase "finishing"
      SetOutPath "$PLUGINSDIR"
      SetDetailsPrint textonly
      DetailPrint "正在完成安装，请稍候…"
      Return
      stageFailed:
      Call cleanSetupStage
      MessageBox MB_OK|MB_ICONSTOP "无法解压全部安装文件。请选择有写入权限、空间充足的本地目录。" /SD IDOK
      SetErrorLevel 2
      Quit
    FunctionEnd

    Function checkDestination
      StrCpy $replaceExisting 0
      System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR") i.r0'
      StrCmp $0 -1 done
      IntOp $0 $0 & 0x410
      IntCmp $0 0x10 0 invalid invalid
      ReadRegStr $0 SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}" InstallLocation
      StrCmp $0 "$INSTDIR" 0 empty
      IfFileExists "$INSTDIR\${UNINSTALL_FILENAME}" 0 empty
      IfFileExists "$INSTDIR\${APP_EXECUTABLE_FILENAME}" 0 empty
      IfFileExists "$INSTDIR\resources\app.asar" 0 empty
      StrCpy $replaceExisting 1
      Return
      empty:
      System::Call 'shlwapi::PathIsDirectoryEmptyW(w "$INSTDIR") i.r0'
      StrCmp $0 1 done
      invalid:
      Call cleanSetupStage
      MessageBox MB_OK|MB_ICONSTOP "该目录已有其他文件，请选择空目录或原安装目录。" /SD IDOK
      SetErrorLevel 2
      Quit
      done:
    FunctionEnd
  !macroend

  !macro publishSetup
    StrCmp $replaceExisting 1 backup
    RMDir "$INSTDIR"
    Goto publish
    backup:
    ClearErrors
    Rename "$INSTDIR" "$setupStage.old"
    IfErrors failed
    publish:
    ClearErrors
    Rename "$setupStage" "$INSTDIR"
    IfErrors 0 published
    StrCmp $replaceExisting 1 0 failed
    ClearErrors
    Rename "$setupStage.old" "$INSTDIR"
    IfErrors 0 failed
    MessageBox MB_OK|MB_ICONSTOP "无法恢复原目录。原程序保留在 $setupStage.old。" /SD IDOK
    Call cleanSetupStage
    SetErrorLevel 2
    Quit
    failed:
    Call cleanSetupStage
    MessageBox MB_OK|MB_ICONSTOP "无法写入安装目录。请关闭正在使用的程序，或选择一个空目录。" /SD IDOK
    SetErrorLevel 2
    Quit
    published:
    StrCmp $replaceExisting 1 0 +2
    RMDir /r "\\?\$setupStage.old"
    StrCpy $setupStage ""
    SetOutPath "$INSTDIR"
    StrCpy $setupPhase ""
  !macroend
!endif
