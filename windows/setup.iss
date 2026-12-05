#ifndef ReleaseVersion
  #error ReleaseVersion is required
#endif
#ifndef Stage
  #error Stage is required
#endif
#ifndef WebViewBootstrapper
  #error WebViewBootstrapper is required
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
MinVersion=10.0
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

[CustomMessages]
en.RuntimeTitle=Preparing the TrackWorm window
zh.RuntimeTitle=正在准备 TrackWorm 窗口
en.RuntimeDownload=Installing Microsoft Edge WebView2 for this user. An Internet connection is required.
zh.RuntimeDownload=正在为当前用户安装 Microsoft Edge WebView2，此步骤需要联网。
en.RuntimeOffline=Installing WebView2 from the Microsoft x64 offline installer next to TrackWorm Setup.
zh.RuntimeOffline=正在使用 TrackWorm 安装程序旁的微软 x64 离线包安装 WebView2。
en.RuntimeFailed=The WebView2 installer did not finish successfully (code %1). Connect to the Internet and choose Retry. For an offline PC, install the Microsoft Evergreen Standalone Installer (x64) on this PC and retry, or use an installed Microsoft Edge or Google Chrome. Microsoft download page: https://aka.ms/webview2
zh.RuntimeFailed=WebView2 安装未完成（代码 %1）。请联网后点“重试”。离线电脑可从微软官网获取 Evergreen 独立安装程序（x64），复制到本机安装，再点“重试”。已安装 Edge 或 Chrome 也可打开工作台。微软下载页 https://aka.ms/webview2

[Files]
Source: "{#WebViewBootstrapper}"; DestDir: "{tmp}"; DestName: "MicrosoftEdgeWebView2Setup.exe"; Flags: dontcopy
Source: "verify-runtime.ps1"; DestDir: "{tmp}"; Flags: dontcopy
Source: "{#Stage}\TrackWorm-{#ReleaseVersion}.exe"; DestDir: "{app}"; DestName: "TrackWorm.exe"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\docs\*"; DestDir: "{app}\docs"; Flags: ignoreversion recursesubdirs createallsubdirs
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

function RegisteredRuntime(const Root: Integer): Boolean;
var
  Version: String;
  Packed: Int64;
begin
  Result := RegQueryStringValue(Root, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version)
    and StrToVersion(Version, Packed) and (Packed > 0);
end;

function HasBrowserAt(const Name, RelativePath: String): Boolean;
var
  I: Integer;
  Root: Integer;
  Path, Key: String;
begin
  Result := FileExists(ExpandConstant('{commonpf64}\') + RelativePath)
    or FileExists(ExpandConstant('{commonpf32}\') + RelativePath)
    or FileExists(ExpandConstant('{localappdata}\') + RelativePath);
  if Result then Exit;
  Key := 'Software\Microsoft\Windows\CurrentVersion\App Paths\' + Name;
  for I := 0 to 3 do begin
    case I of
      0: Root := HKCU64;
      1: Root := HKLM64;
      2: Root := HKCU32;
      3: Root := HKLM32;
    end;
    if RegQueryStringValue(Root, Key, '', Path) then begin
      Path := RemoveQuotes(Trim(Path));
      if (CompareText(ExtractFileName(Path), Name) = 0) and (ExtractFileDrive(Path) <> '') and FileExists(Path) then begin
        Result := True;
        Exit;
      end;
    end;
  end;
end;

function DesktopEngine(): String;
begin
  Result := '';
  if RegisteredRuntime(HKLM32) or RegisteredRuntime(HKCU64) then Result := 'WebView2'
  else if HasBrowserAt('msedge.exe', 'Microsoft\Edge\Application\msedge.exe') then Result := 'Edge'
  else if HasBrowserAt('chrome.exe', 'Google\Chrome\Application\chrome.exe') then Result := 'Chrome';
end;

function OfflineWebView(): String;
var
  Source, Staged, PowerShell, Verification: String;
  Code: Integer;
begin
  Result := '';
  Source := AddBackslash(ExtractFileDir(ExpandConstant('{srcexe}'))) + 'MicrosoftEdgeWebView2RuntimeInstallerX64.exe';
  if not FileExists(Source) then Exit;
  Staged := ExpandConstant('{tmp}\MicrosoftEdgeWebView2RuntimeInstallerX64.exe');
  if not FileCopy(Source, Staged, False) then begin
    Log('Could not copy WebView2 offline installer from installation media');
    Exit;
  end;
  // Microsoft's verified release also works on a disconnected PC with an old trust cache.
  if CompareText(GetSHA256OfFile(Staged), 'E5B687C6AC28691E4D367F2F697E702F387CAC7D41C3EACB28A81AF1661AD81B') <> 0 then begin
    PowerShell := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
    ExtractTemporaryFile('verify-runtime.ps1');
    Verification := '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ' +
      AddQuotes(ExpandConstant('{tmp}\verify-runtime.ps1')) + ' ' + AddQuotes(Staged);
    if not Exec(PowerShell, Verification, '', SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then begin
      Log('The offline installer could not be verified as a Microsoft Edge Update package');
      Exit;
    end;
  end;
  Result := Staged;
end;

function InstallWebView(): Integer;
var
  Page: TOutputMarqueeProgressWizardPage;
  Installer: String;
begin
  Result := -1;
  Page := CreateOutputMarqueeProgressPage(CustomMessage('RuntimeTitle'), CustomMessage('RuntimeDownload'));
  try
    Page.SetText(CustomMessage('RuntimeDownload'), '');
    Page.Show;
    Page.Animate;
    try
      Installer := OfflineWebView();
      if Installer = '' then begin
        ExtractTemporaryFile('MicrosoftEdgeWebView2Setup.exe');
        Installer := ExpandConstant('{tmp}\MicrosoftEdgeWebView2Setup.exe');
      end else begin
        Page.SetText(CustomMessage('RuntimeOffline'), '');
        Log('Using verified WebView2 offline installer from installation media');
      end;
      if not Exec(Installer, '/silent /install',
                  '', SW_HIDE, ewWaitUntilTerminated, Result) then
        Log('Could not launch WebView2 installer');
    except
      Log(GetExceptionMessage());
    end;
  finally
    Page.Hide;
    Page.Free;
  end;
  Log(Format('WebView2 installer exit code %d', [Result]));
end;

#include "setup-runtime-policy.iss"

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  InstalledPath: String;
begin
  Result := EnsureDesktopEngine();
  if Result <> '' then Exit;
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
