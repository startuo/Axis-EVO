Unicode true
RequestExecutionLevel user
SetCompressor /SOLID lzma
!include "MUI2.nsh"
!include "x64.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"

!define APP "Axis-Evo"
!define CURRENT_WINDOW "Axis-Evo ${RELEASE}"
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\AxisEvoPreview"

Name "${APP} ${RELEASE}"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\Axis-Evo"
InstallDirRegKey HKCU "${UNINSTALL_KEY}" "InstallLocation"
VIProductVersion "${VERSION_NUMBER}"
VIAddVersionKey /LANG=1033 "ProductName" "${APP}"
VIAddVersionKey /LANG=1033 "CompanyName" "Axis-Evo"
VIAddVersionKey /LANG=1033 "FileDescription" "Axis-Evo Windows Preview Setup"
VIAddVersionKey /LANG=1033 "FileVersion" "${VERSION_NUMBER}"
VIAddVersionKey /LANG=1033 "ProductVersion" "${RELEASE}"
VIAddVersionKey /LANG=1033 "LegalCopyright" "Axis-Evo"

!define MUI_ICON "${APP_ICON}"
!define MUI_UNICON "${APP_ICON}"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\Axis-Evo.exe"
!define MUI_FINISHPAGE_RUN_TEXT "启动 Axis-Evo"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

Function .onInit
  SetShellVarContext current
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP|MB_OK "Axis-Evo 需要 64 位 Windows 10 或 11。"
    Abort
  ${EndIf}
  Call RequireClosed
FunctionEnd

!macro RequireAxisClosed errorText
  FindWindow $0 "" "${CURRENT_WINDOW}"
  ${If} $0 = 0
    FindWindow $0 "" "Axis-Evo 0.1.0 Preview M11"
  ${EndIf}
  ${If} $0 = 0
    FindWindow $0 "" "Axis-Evo 0.1.0 Preview M10.1"
  ${EndIf}
  ${If} $0 = 0
    FindWindow $0 "" "Axis-Evo 0.1.0 Preview M10"
  ${EndIf}
  ${If} $0 = 0
    FindWindow $0 "" "Axis-Evo 0.1.0 Preview M9.5"
  ${EndIf}
  ${If} $0 = 0
    FindWindow $0 "" "Axis-Evo 0.1.0 Preview M8"
  ${EndIf}
  ${If} $0 = 0
    FindWindow $0 "" "Axis-Evo 0.1.0 Preview - M7.1"
  ${EndIf}
  ${If} $0 = 0
    IntFmt $1 "%c" 0xB7
    FindWindow $0 "" "Axis-Evo 0.1.0 Preview $1 M7"
    ${If} $0 = 0
      FindWindow $0 "" "Axis-Evo 0.1.0 Preview $1 M6.1"
    ${EndIf}
  ${EndIf}
  ${If} $0 != 0
    MessageBox MB_ICONSTOP|MB_OK "${errorText}" /SD IDOK
    SetErrorLevel 1
    Abort
  ${EndIf}
!macroend

Function RequireClosed
  !insertmacro RequireAxisClosed "请退出 Axis-Evo 后再继续。"
FunctionEnd

!macro DeleteRetiredAppFile path
  !if ! /FileExists "${APP_PAYLOAD}\${path}"
    StrCpy $6 "$INSTDIR\app\${path}"
    Call RetireFile
  !endif
!macroend

!macro DeleteRetiredWebFile path
  !insertmacro DeleteRetiredAppFile "web\dist\${path}"
!macroend

Function RetireFile
  System::Call 'kernel32::GetFileAttributesW(w r6) i.r7'
  ${If} $7 == -1
    Return
  ${EndIf}
  IntOp $7 $7 & 0x410
  ${If} $7 <> 0
    Goto retirement_failed
  ${EndIf}
  ${If} $5 == 1
    ; Probe DELETE access without changing the old install before copying.
    System::Call 'kernel32::CreateFileW(w r6, i 0x10000, i 7, p 0, i 3, i 0x200000, p 0) p.r7'
    ${If} $7 == -1
      Goto retirement_failed
    ${EndIf}
    System::Call 'kernel32::CloseHandle(p r7)'
  ${Else}
    ClearErrors
    Delete "$6"
    ${If} ${Errors}
      Goto retirement_failed
    ${EndIf}
  ${EndIf}
  Return
retirement_failed:
  MessageBox MB_ICONSTOP|MB_OK "无法清理旧版前端资源。请关闭占用文件的程序后重试。" /SD IDOK
  SetErrorLevel 1
  Abort
FunctionEnd

Function RetireFrontendFiles
  ReadRegStr $4 HKCU "${UNINSTALL_KEY}" "DisplayVersion"
  ${If} $4 S!= "0.1.0 Preview M6.1"
  ${AndIf} $4 S!= "0.1.0 Preview M7"
  ${AndIf} $4 S!= "0.1.0 Preview M7.1"
  ${AndIf} $4 S!= "0.1.0 Preview M8"
    Return
  ${EndIf}
  ReadRegStr $0 HKCU "${UNINSTALL_KEY}" "InstallLocation"
  ${If} $0 != $INSTDIR
    Return
  ${EndIf}

  StrCpy $1 "$INSTDIR\app\web\dist\assets"
  ${GetRoot} "$1" $2
  ${If} $2 == ""
    Return
  ${EndIf}
  ${While} $1 != $2
    System::Call 'kernel32::GetFileAttributesW(w r1) i.r3'
    ; Require a directory and reject FILE_ATTRIBUTE_REPARSE_POINT.
    IntOp $3 $3 & 0x410
    ${If} $3 <> 0x10
      Return
    ${EndIf}
    ${GetParent} "$1" $1
  ${EndWhile}

  ; Each allowlist comes from that release, excluding files present in the new payload.
  StrCpy $1 "$INSTDIR\app\licenses"
  System::Call 'kernel32::GetFileAttributesW(w r1) i.r3'
  IntOp $3 $3 & 0x410
  ClearErrors
  ${If} $3 = 0x10
    !insertmacro DeleteRetiredAppFile "licenses\node_modules_@radix-ui_colors_LICENSE"
  ${EndIf}
  ${If} $4 S== "0.1.0 Preview M6.1"
    !insertmacro DeleteRetiredWebFile "assets\AgentConversation-tKaywrus.js"
    !insertmacro DeleteRetiredWebFile "assets\AgentSettings-CwjHB5mS.js"
    !insertmacro DeleteRetiredWebFile "assets\AgentWork-BI-J5sx5.js"
    !insertmacro DeleteRetiredWebFile "assets\FilesView-C9VhpiXw.js"
    !insertmacro DeleteRetiredWebFile "assets\LegacyWorkbench-D8_eDzAB.js"
    !insertmacro DeleteRetiredWebFile "assets\ResearchArchive-BIEVtUWz.js"
    !insertmacro DeleteRetiredWebFile "assets\ResearchArchive-CVGZ1oXg.css"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeProviders-BCglSh5I.js"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeWorkbench-CyknVHT6.js"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeWorkbench-DQYavCdC.css"
    !insertmacro DeleteRetiredWebFile "assets\SafeMarkdown-DhI1xtLt.js"
    !insertmacro DeleteRetiredWebFile "assets\SkillEvolutionWorkbench-CdXZ6wdm.js"
    !insertmacro DeleteRetiredWebFile "assets\arrow-left-CWv4mbVI.js"
    !insertmacro DeleteRetiredWebFile "assets\arrow-up-right-bRUiUnWi.js"
    !insertmacro DeleteRetiredWebFile "assets\chevron-right-CyXM9_OE.js"
    !insertmacro DeleteRetiredWebFile "assets\createLucideIcon-DV7PPjHH.js"
    !insertmacro DeleteRetiredWebFile "assets\git-branch-CkDEzHCM.js"
    !insertmacro DeleteRetiredWebFile "assets\git-compare-arrows-BgcE5fEx.js"
    !insertmacro DeleteRetiredWebFile "assets\index-4EM2brsI.js"
    !insertmacro DeleteRetiredWebFile "assets\index-CHs2UWfx.css"
    !insertmacro DeleteRetiredWebFile "assets\lock-keyhole-DXYxcrW7.js"
    !insertmacro DeleteRetiredWebFile "assets\save-DC4-GxdC.js"
    !insertmacro DeleteRetiredWebFile "assets\sun-CoY8IZyG.js"
    !insertmacro DeleteRetiredWebFile "assets\terminal-Dbd94qKM.js"
  ${ElseIf} $4 S== "0.1.0 Preview M7"
    !insertmacro DeleteRetiredWebFile "assets\ResearchArchive-FsSoiI3F.css"
    !insertmacro DeleteRetiredWebFile "assets\ResearchArchive-hc3W6zVx.js"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeEntry-7MbRaDX_.js"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeEntry-BuHzCoqn.css"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeProviders-BBvpWpPq.js"
    !insertmacro DeleteRetiredWebFile "assets\SafeMarkdown-B3v1hDwh.css"
    !insertmacro DeleteRetiredWebFile "assets\SafeMarkdown-ux74fizB.js"
    !insertmacro DeleteRetiredWebFile "assets\SkillEvolutionWorkbench-Csmqs5Fc.css"
    !insertmacro DeleteRetiredWebFile "assets\SkillEvolutionWorkbench-y4Io4Rhe.js"
    !insertmacro DeleteRetiredWebFile "assets\index-B9LYzwwi.js"
    !insertmacro DeleteRetiredWebFile "assets\index-Bei6ndae.css"
    !insertmacro DeleteRetiredWebFile "assets\jsx-runtime-Bzw2jH9X.js"
    !insertmacro DeleteRetiredWebFile "assets\lock-keyhole-B3N-eJXh.js"
    !insertmacro DeleteRetiredWebFile "axis-dark.png"
    !insertmacro DeleteRetiredWebFile "axis-light.png"
  ${ElseIf} $4 S== "0.1.0 Preview M7.1"
    !insertmacro DeleteRetiredWebFile "assets\index-DH1kga7r.css"
    !insertmacro DeleteRetiredWebFile "assets\index-ur4xkXQS.js"
    !insertmacro DeleteRetiredWebFile "assets\lock-keyhole-0G55GVTL.js"
    !insertmacro DeleteRetiredWebFile "assets\markdown-C8CyPIKV.js"
    !insertmacro DeleteRetiredWebFile "assets\motion-By4KJnVw.js"
    !insertmacro DeleteRetiredWebFile "assets\ResearchArchive-BTK3-t-T.js"
    !insertmacro DeleteRetiredWebFile "assets\ResearchArchive-C4piG_Vv.css"
    !insertmacro DeleteRetiredWebFile "assets\rolldown-runtime-B0Z9INg1.js"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeEntry-BJlrtBFV.js"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeEntry-Dbjg1Ey2.css"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeProviders-BWrFWXDM.js"
    !insertmacro DeleteRetiredWebFile "assets\SafeMarkdown-CDK9PNbI.js"
    !insertmacro DeleteRetiredWebFile "assets\SafeMarkdown-DjdsPEuM.css"
    !insertmacro DeleteRetiredWebFile "assets\SkillEvolutionWorkbench-BwrJPi9V.css"
    !insertmacro DeleteRetiredWebFile "assets\SkillEvolutionWorkbench-CjphS0wK.js"
  ${Else}
    !insertmacro DeleteRetiredWebFile "assets\OfficePreview-C4ybtoSu.css"
    !insertmacro DeleteRetiredWebFile "assets\OfficePreview-Hno-_m58.js"
    !insertmacro DeleteRetiredWebFile "assets\ResearchArchive-C4piG_Vv.css"
    !insertmacro DeleteRetiredWebFile "assets\ResearchArchive-DMiIAl7t.js"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeEntry-B-KmFD_a.js"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeEntry-Dbjg1Ey2.css"
    !insertmacro DeleteRetiredWebFile "assets\RuntimeProviders-BbGnIlew.js"
    !insertmacro DeleteRetiredWebFile "assets\SafeMarkdown-CDK9PNbI.js"
    !insertmacro DeleteRetiredWebFile "assets\SafeMarkdown-DjdsPEuM.css"
    !insertmacro DeleteRetiredWebFile "assets\SkillEvolutionWorkbench-B2GIWjMX.js"
    !insertmacro DeleteRetiredWebFile "assets\SkillEvolutionWorkbench-BwrJPi9V.css"
    !insertmacro DeleteRetiredWebFile "assets\index-PnEUTgw6.js"
    !insertmacro DeleteRetiredWebFile "assets\index-vEnM2Mnf.css"
    !insertmacro DeleteRetiredWebFile "assets\lock-keyhole-BOltQL6Y.js"
    !insertmacro DeleteRetiredWebFile "assets\markdown-C8CyPIKV.js"
    !insertmacro DeleteRetiredWebFile "assets\motion-By4KJnVw.js"
    !insertmacro DeleteRetiredWebFile "assets\rolldown-runtime-B0Z9INg1.js"
  ${EndIf}
FunctionEnd

Function PrepareManifestRetirement
  InitPluginsDir
  SetOutPath "$PLUGINSDIR"
  File /oname=AxisInstallRetirement.exe "${RETIRE_HELPER}"
  File /oname=incoming-manifest.json "${INSTALL_MANIFEST}"
  ReadRegStr $4 HKCU "${UNINSTALL_KEY}" "DisplayVersion"
  ReadRegStr $0 HKCU "${UNINSTALL_KEY}" "InstallLocation"
  ${If} $0 != $INSTDIR
    StrCpy $4 ""
  ${EndIf}
  ClearErrors
  ExecWait '"$PLUGINSDIR\AxisInstallRetirement.exe" prepare "$INSTDIR" "$PLUGINSDIR\incoming-manifest.json" "$PLUGINSDIR\retired.txt" "$4"' $0
  ${If} ${Errors}
  ${OrIf} $0 != 0
    Call ManifestRetirementFailed
  ${EndIf}
FunctionEnd

Function ManifestRetirementFailed
  MessageBox MB_ICONSTOP|MB_OK "无法安全退场旧版前端资源。请检查安装目录或关闭占用文件的程序后重试。" /SD IDOK
  SetErrorLevel 1
  Abort
FunctionEnd

Section "Axis-Evo"
  SetShellVarContext current
  Call RequireClosed
  Call PrepareManifestRetirement
  StrCpy $5 1
  Call RetireFrontendFiles
  SetOutPath "$INSTDIR"
  SetOverwrite on
  !include "${INSTALL_FILES}"
  StrCpy $5 0
  Call RetireFrontendFiles
  ClearErrors
  ExecWait '"$PLUGINSDIR\AxisInstallRetirement.exe" retire "$INSTDIR" "$PLUGINSDIR\incoming-manifest.json" "$PLUGINSDIR\retired.txt" ""' $0
  ${If} ${Errors}
  ${OrIf} $0 != 0
    Call ManifestRetirementFailed
  ${EndIf}
  SetOutPath "$INSTDIR\app"
  File /oname=install-manifest.json "${INSTALL_MANIFEST}"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$SMPROGRAMS\Axis-Evo"
  CreateShortCut "$SMPROGRAMS\Axis-Evo\Axis-Evo.lnk" "$INSTDIR\Axis-Evo.exe"
  CreateShortCut "$SMPROGRAMS\Axis-Evo\卸载 Axis-Evo.lnk" "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "${APP} ${RELEASE}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${RELEASE}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\Axis-Evo.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "Axis-Evo"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  !insertmacro RequireAxisClosed "请退出 Axis-Evo 后再卸载。"
  !include "${UNINSTALL_FILES}"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\Axis-Evo\Axis-Evo.lnk"
  Delete "$SMPROGRAMS\Axis-Evo\卸载 Axis-Evo.lnk"
  RMDir "$SMPROGRAMS\Axis-Evo"
  DeleteRegKey HKCU "${UNINSTALL_KEY}"
SectionEnd
