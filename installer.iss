; Inno Setup 6 script for FlashCopier 1.2 (Single native Nuitka binary + LZMA2/ultra64 solid compression + zero-error DLL unlock)
[Setup]
AppId={{B3D94F12-7E21-4C5A-9A11-6F8E2C4D1100}
AppName=FlashCopier
AppVersion=1.2
AppVerName=FlashCopier 1.2
VersionInfoVersion=1.2.0.0
AppPublisher=WagMak
AppPublisherURL=https://github.com/wagdimaktri/FlashCopier
AppSupportURL=https://github.com/wagdimaktri/FlashCopier/issues
AppUpdatesURL=https://github.com/wagdimaktri/FlashCopier/releases
DefaultDirName={autopf}\FlashCopier
DefaultGroupName=FlashCopier
UninstallDisplayIcon={app}\FlashCopier.exe
SetupIconFile=assets\flashcopier.ico
OutputDir=dist
OutputBaseFilename=FlashCopier_1.2_Windows_x64_Setup
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
PrivilegesRequired=admin
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "autostart"; Description: "Start Tray Agent on Windows login (captures Explorer Ctrl+C / Ctrl+V)"; GroupDescription: "Integration:"
Name: "service"; Description: "Install & start FlashCopier background service"; GroupDescription: "Integration:"

[Files]
Source: "build\inno_stage\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs restartreplace

[InstallDelete]
Type: files; Name: "{autodesktop}\FlashCopier.lnk"

[Icons]
Name: "{group}\FlashCopier_config"; Filename: "{app}\FlashCopier.exe"; Parameters: "--config"
Name: "{group}\FlashCopier (Tray)"; Filename: "{app}\FlashCopier.exe"; Parameters: "--tray"
Name: "{group}\Help & Privacy"; Filename: "{app}\help.html"
Name: "{group}\Uninstall FlashCopier"; Filename: "{uninstallexe}"
Name: "{autodesktop}\FlashCopier_config"; Filename: "{app}\FlashCopier.exe"; Parameters: "--config"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "FlashCopier"; ValueData: """{app}\FlashCopier.exe"" --tray"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{sys}\regsvr32.exe"; Parameters: "/s ""{app}\SC2ShellExt64.dll"""; Flags: runhidden waituntilterminated
Filename: "{win}\SysWOW64\regsvr32.exe"; Parameters: "/s ""{app}\SC2ShellExt.dll"""; Flags: runhidden waituntilterminated; Check: FileExists(ExpandConstant('{win}\SysWOW64\regsvr32.exe'))
Filename: "{sys}\sc.exe"; Parameters: "create FlashCopierService binPath= ""\""{app}\FlashCopier.exe\"" --service"" start= auto"; Flags: runhidden waituntilterminated; Tasks: service
Filename: "{sys}\sc.exe"; Parameters: "start FlashCopierService"; Flags: runhidden waituntilterminated; Tasks: service
Filename: "{app}\FlashCopier.exe"; Parameters: "--tray"; Description: "Start FlashCopier in System Tray"; Flags: postinstall nowait skipifsilent runasoriginaluser

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
Type: filesandordirs; Name: "{userappdata}\FlashCopier"
Type: filesandordirs; Name: "{localappdata}\FlashCopier"
Type: filesandordirs; Name: "{commonappdata}\FlashCopier"
Type: filesandordirs; Name: "{group}"

[Code]
const
  MOVEFILE_DELAY_UNTIL_REBOOT = $00000004;

function MoveFileExW(lpExistingFileName: string; lpNewFileName: Integer; dwFlags: DWORD): BOOL;
  external 'MoveFileExW@kernel32.dll stdcall';

function GetTickCount: DWORD;
  external 'GetTickCount@kernel32.dll stdcall';

procedure MoveOrDeleteLockedDll(const DllPath: string);
var
  TmpDir, TmpPath: string;
begin
  if not FileExists(DllPath) then
    Exit;
  if DeleteFile(DllPath) then
    Exit;
  // Loaded by explorer.exe: Windows allows moving a loaded DLL to Temp on the same drive,
  // freeing the install folder immediately with zero Explorer restart or black screen.
  TmpDir := ExpandConstant('{win}\Temp');
  TmpPath := TmpDir + '\FC_old_' + IntToStr(GetTickCount) + '_' + ExtractFileName(DllPath);
  if RenameFile(DllPath, TmpPath) then
    MoveFileExW(TmpPath, 0, MOVEFILE_DELAY_UNTIL_REBOOT)
  else
    MoveFileExW(DllPath, 0, MOVEFILE_DELAY_UNTIL_REBOOT);
end;

procedure StopFlashCopierAndReleaseDlls;
var
  rc: Integer;
  scExe, tkExe, reg64, reg32, dll64, dll32: string;
begin
  scExe := ExpandConstant('{sys}\sc.exe');
  tkExe := ExpandConstant('{sys}\taskkill.exe');
  reg64 := ExpandConstant('{sys}\regsvr32.exe');
  reg32 := ExpandConstant('{win}\SysWOW64\regsvr32.exe');
  dll64 := ExpandConstant('{app}\SC2ShellExt64.dll');
  dll32 := ExpandConstant('{app}\SC2ShellExt.dll');

  if FileExists(dll64) then Exec(reg64, '/s /u "' + dll64 + '"', '', SW_HIDE, ewWaitUntilTerminated, rc);
  if FileExists(dll32) and FileExists(reg32) then Exec(reg32, '/s /u "' + dll32 + '"', '', SW_HIDE, ewWaitUntilTerminated, rc);

  Exec(scExe, 'stop FlashCopierService', '', SW_HIDE, ewWaitUntilTerminated, rc);
  Exec(tkExe, '/F /IM FlashCopier.exe', '', SW_HIDE, ewWaitUntilTerminated, rc);
  Exec(scExe, 'delete FlashCopierService', '', SW_HIDE, ewWaitUntilTerminated, rc);
  Sleep(400);

  MoveOrDeleteLockedDll(dll64);
  MoveOrDeleteLockedDll(dll32);
end;

function PrepareToInstall(var NeedsRestart: Boolean): string;
begin
  StopFlashCopierAndReleaseDlls;
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    StopFlashCopierAndReleaseDlls;
  end;
end;
