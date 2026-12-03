; Inno Setup script for Session Listener.
;   ISCC packaging\installer.iss /DMyAppVersion=0.1.0 /DVariant=cpu /DSourceDir=<built app folder> /DOutputDir=<dir>
;
; Installs per user (no admin prompt) to %LOCALAPPDATA%\Programs\Session Listener.
; Your settings, groups and sessions live in %LOCALAPPDATA%\SessionListener: updating or
; uninstalling never touches them.

#ifndef MyAppVersion
  #define MyAppVersion "0.0.0"
#endif
#ifndef Variant
  #define Variant "cpu"
#endif
#ifndef SourceDir
  #define SourceDir "build\dist-" + Variant + "\SessionListener"
#endif
#ifndef OutputDir
  #define OutputDir "build\installer"
#endif

#define MyAppName "Session Listener"
#define MyAppExe "SessionListener.exe"

[Setup]
; Same AppId for both builds: installing one replaces the other.
AppId={{6F1C5B8E-2D4A-4C5B-9E7A-3B8F0D2C1A94}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=Session Listener
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
OutputDir={#OutputDir}
OutputBaseFilename=SessionListener-Setup-{#MyAppVersion}-{#Variant}
SetupIconFile=build\app.ico
UninstallDisplayIcon={app}\{#MyAppExe}
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
DiskSpanning=no
WizardStyle=modern
; Never force-close the app (it may be recording): the installer asks you to quit it first.
AppMutex=SessionListenerMutex
CloseApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; An update replaces the program files completely (never your data, which lives elsewhere).
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "Start {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
// "Start with Windows" (set in the app) would point at a removed program: remove it, but only
// if it's this installation's (a copy run from source uses the same name).
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Cmd: String;
begin
  if CurUninstallStep = usUninstall then
    if RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'SessionListener', Cmd) then
      if Pos(Lowercase(ExpandConstant('{app}')), Lowercase(Cmd)) > 0 then
        RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'SessionListener');
end;
