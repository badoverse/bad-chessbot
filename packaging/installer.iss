; Inno Setup script for Bad Chessbot (installed build of venice_bot + GUI)
; Build prerequisites (see .github/workflows/release.yml):
;   dist\ChessBot\...            PyInstaller one-dir output (ChessBot.exe + _internal)
;   %CHROMIUM_DIR%               Playwright chromium-XXXX folder (basename = %CHROMIUM_NAME%)
#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#define MyAppName "Bad Chessbot"
#define MyAppPublisher "bad-chessbot"
#define MyAppExeName "ChessBot.exe"
#define ChromiumDir GetEnv('CHROMIUM_DIR')
#define ChromiumName GetEnv('CHROMIUM_NAME')

[Setup]
AppId={{7C2B6A54-4E1B-4E70-9C5A-6B7D3B2A9F10}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\BadChessBot
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
DisableWelcomePage=no
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=BadChessBot-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
SetupIconFile=..\assets\logo.ico
SetupLogging=yes
; prevent double-clicks from launching several competing setups at once
SetupMutex=BadChessbotSetupMutex

; ---- black / crimson theme (Inno Setup 6.6+ dark style) ----
WizardStyle=modern dark includetitlebar hidebevels
WizardBackColor=#070709
WizardBackImageFile=installer_assets\installer_back.png
WizardImageFile=installer_assets\installer_wizard.png
WizardImageBackColor=#070709
WizardSmallImageFile=installer_assets\installer_small.png
WizardSmallImageBackColor=#070709

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; app files (ChessBot.exe + _internal with python-chess, playwright driver, stockfish, ...)
Source: "..\dist\ChessBot\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Playwright Chromium runtime (folder name must be chromium-<rev>, resolved via PLAYWRIGHT_BROWSERS_PATH)
Source: "{#ChromiumDir}\*"; DestDir: "{app}\ms-playwright\{#ChromiumName}"; Flags: ignoreversion recursesubdirs createallsubdirs
; installer background music (extracted to {tmp} and played with MCI from [Code]).
; solidbreak + nocompression keep the MP3 in its own uncompressed block so
; ExtractTemporaryFile can seek straight to it instead of decompressing the
; whole app+Chromium solid archive first (which made startup take ~40s).
Source: "installer_assets\installer_music.mp3"; Flags: dontcopy noencryption solidbreak nocompression

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
function mciSendStringW(lpstrCommand: String; lpstrReturnString: String; uReturnLength: Cardinal; hwndCallback: HWND): Integer;
  external 'mciSendStringW@winmm.dll stdcall';

var
  MuteButton: TNewButton;
  MusicMuted: Boolean;
  MusicReady: Boolean;
  MusicStarted: Boolean;

procedure MusicCmd(const Cmd: String);
begin
  mciSendStringW(Cmd, '', 0, 0);
end;

procedure UpdateMuteButton;
begin
  if MusicMuted then
    MuteButton.Caption := 'Unmute music'
  else
    MuteButton.Caption := 'Mute music';
end;

procedure MuteButtonClick(Sender: TObject);
begin
  if not MusicReady then
    exit;
  if MusicMuted then
  begin
    MusicCmd('resume bcbmusic');
    MusicMuted := False;
  end
  else
  begin
    MusicCmd('pause bcbmusic');
    MusicMuted := True;
  end;
  UpdateMuteButton;
end;

procedure StartMusic;
var
  MusicPath: String;
begin
  ExtractTemporaryFile('installer_music.mp3');
  MusicPath := ExpandConstant('{tmp}\installer_music.mp3');
  if mciSendStringW('open "' + MusicPath + '" type mpegvideo alias bcbmusic', '', 0, 0) = 0 then
  begin
    MusicReady := True;
    mciSendStringW('play bcbmusic repeat', '', 0, 0);
  end;
end;

procedure InitializeWizard;
begin
  MusicMuted := False;
  MusicReady := False;
  MusicStarted := False;

  MuteButton := TNewButton.Create(WizardForm);
  MuteButton.Parent := WizardForm;
  MuteButton.Left := ScaleX(14);
  MuteButton.Top := WizardForm.CancelButton.Top;
  MuteButton.Width := ScaleX(116);
  MuteButton.Height := WizardForm.CancelButton.Height;
  MuteButton.Caption := 'Mute music';
  MuteButton.OnClick := @MuteButtonClick;

  if WizardSilent then
    MuteButton.Enabled := False;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  { Start the music only once the first wizard page is actually shown, so the
    window appears immediately instead of waiting for the track extraction. }
  if not MusicStarted then
  begin
    MusicStarted := True;
    if not WizardSilent then
    begin
      StartMusic;
      if not MusicReady then
        MuteButton.Enabled := False;
    end;
  end;
end;

procedure DeinitializeSetup;
begin
  if MusicReady then
  begin
    MusicCmd('stop bcbmusic');
    MusicCmd('close bcbmusic');
    MusicReady := False;
  end;
end;
