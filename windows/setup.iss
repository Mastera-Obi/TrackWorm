#ifndef ReleaseVersion
  #error ReleaseVersion is required
#endif
#ifndef Stage
  #error Stage is required
#endif

[Setup]
; Keep the original registration key so an upgrade owns one uninstall entry.
AppId=TrackWorkbench.MapCore
AppName=TrackWorm
AppVersion={#ReleaseVersion}
AppPublisher=TrackWorm contributors
DefaultDirName={localappdata}\Programs\TrackWorm
DefaultGroupName=TrackWorm
UsePreviousGroup=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
SetupIconFile=TrackWorm.ico
UninstallDisplayIcon={app}\TrackWorm.exe
VersionInfoProductName=TrackWorm
VersionInfoCompany=TrackWorm contributors
VersionInfoTextVersion={#ReleaseVersion}
#ifdef FileVersion
VersionInfoVersion={#FileVersion}
#endif
OutputDir={#Stage}
OutputBaseFilename=TrackWorm-{#ReleaseVersion}-Setup
Compression=lzma2/fast
SolidCompression=yes
SetupLogging=yes

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "zh"; MessagesFile: "ChineseSimplified.isl"

[Files]
Source: "{#Stage}\TrackWorm-{#ReleaseVersion}.exe"; DestDir: "{app}"; DestName: "TrackWorm.exe"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\NOTICE"; DestDir: "{app}"; Flags: ignoreversion
Source: "licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\TrackWorm"; Filename: "{app}\TrackWorm.exe"; WorkingDir: "{app}"
Name: "{group}\{cm:UninstallProgram,TrackWorm}"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\TrackWorm.exe"; Description: "{cm:LaunchProgram,TrackWorm}"; Flags: postinstall nowait skipifsilent

[Code]
var
  OldInstallation: Boolean;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  InstalledPath: String;
begin
  Result := '';
  OldInstallation :=
    RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\TrackWorkbench.MapCore_is1',
      'InstallLocation', InstalledPath) and
    (CompareText(AddBackslash(InstalledPath), AddBackslash(ExpandConstant('{app}'))) = 0) and
    FileExists(ExpandConstant('{app}\TrackWorkbench.exe'));
end;

procedure RetireShortcut(const ShortcutPath, ExpectedTarget: String);
var
  Shell, Link: Variant;
begin
  if FileExists(ShortcutPath) then begin
    try
      Shell := CreateOleObject('WScript.Shell');
      Link := Shell.CreateShortcut(ShortcutPath);
      if CompareText(Link.TargetPath, ExpectedTarget) = 0 then
        DeleteFile(ShortcutPath);
    except
      Log('Unable to verify previous shortcut ' + ShortcutPath);
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  PreviousGroup: String;
begin
  if (CurStep = ssPostInstall) and OldInstallation then begin
    DeleteFile(ExpandConstant('{app}\TrackWorkbench.exe'));
    PreviousGroup := ExpandConstant('{userprograms}\赛道工作台');
    RetireShortcut(PreviousGroup + '\赛道工作台.lnk', ExpandConstant('{app}\TrackWorkbench.exe'));
    RetireShortcut(PreviousGroup + '\卸载赛道工作台.lnk', ExpandConstant('{uninstallexe}'));
    RemoveDir(PreviousGroup);
  end;
end;
