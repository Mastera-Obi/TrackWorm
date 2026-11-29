#ifndef ReleaseVersion
  #error ReleaseVersion is required
#endif
#ifndef Stage
  #error Stage is required
#endif

[Setup]
AppId=TrackWorkbench.MapCore
AppName=赛道工作台
AppVersion={#ReleaseVersion}
AppPublisher=Track Workbench contributors
DefaultDirName={localappdata}\Programs\TrackWorkbench
DefaultGroupName=赛道工作台
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
SetupIconFile=TrackWorkbench.ico
UninstallDisplayIcon={app}\TrackWorkbench.exe
OutputDir={#Stage}
OutputBaseFilename=TrackWorkbench-{#ReleaseVersion}-Setup
Compression=lzma2/fast
SolidCompression=yes
SetupLogging=yes

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "zh"; MessagesFile: "ChineseSimplified.isl"

[Files]
Source: "{#Stage}\TrackWorkbench-{#ReleaseVersion}.exe"; DestDir: "{app}"; DestName: "TrackWorkbench.exe"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\NOTICE"; DestDir: "{app}"; Flags: ignoreversion
Source: "licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\赛道工作台"; Filename: "{app}\TrackWorkbench.exe"; WorkingDir: "{app}"
Name: "{group}\卸载赛道工作台"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\TrackWorkbench.exe"; Description: "{cm:LaunchProgram,赛道工作台}"; Flags: postinstall nowait skipifsilent
