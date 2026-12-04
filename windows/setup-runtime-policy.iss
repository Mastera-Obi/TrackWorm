function EnsureDesktopEngine(): String;
var
  Engine: String;
  Code: Integer;
begin
  Result := '';
  Engine := DesktopEngine();
  while Engine = '' do begin
    Log('No desktop engine detected. Preparing Microsoft WebView2 for this user.');
    Code := InstallWebView();
    Engine := DesktopEngine();
    if Engine = '' then begin
      Result := FmtMessage(CustomMessage('RuntimeFailed'), [IntToStr(Code)]);
      Log(Result);
      if WizardSilent then Exit;
      if SuppressibleMsgBox(Result, mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then Exit;
      // The user may have installed the offline runtime while the dialog was open.
      Engine := DesktopEngine();
    end;
  end;
  Result := '';
  Log('TrackWorm desktop engine available: ' + Engine);
end;
