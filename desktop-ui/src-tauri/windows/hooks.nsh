; Windows cannot replace a program that runs, but it can rename it. OpenCode may be using localforge.exe.
!macro NSIS_HOOK_PREINSTALL
  Delete "$INSTDIR\localforge.old.exe"
  Rename "$INSTDIR\localforge.exe" "$INSTDIR\localforge.old.exe"
  ClearErrors
!macroend

; Downloads the engines that suit this computer. Engines that are already here are kept. Closing the
; progress window or being offline is fine: the app offers the same on its Home page.
!macro NSIS_HOOK_POSTINSTALL
  Delete "$INSTDIR\localforge.old.exe"
  ClearErrors
  ${IfNot} ${Silent}
    DetailPrint "Installing the AI engines for this computer"
    ExecWait '"$INSTDIR\localforge.exe" setup --engines --yes'
    ClearErrors
  ${EndIf}
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  Delete "$INSTDIR\localforge.old.exe"
!macroend
