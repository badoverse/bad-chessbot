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
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=BadChessBot-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
SetupIconFile=..\assets\logo.ico
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; app files (ChessBot.exe + _internal with python-chess, playwright driver, stockfish, ...)
Source: "..\dist\ChessBot\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Playwright Chromium runtime (folder name must be chromium-<rev>, resolved via PLAYWRIGHT_BROWSERS_PATH)
Source: "{#ChromiumDir}\*"; DestDir: "{app}\ms-playwright\{#ChromiumName}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
