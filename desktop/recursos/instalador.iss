; Instalador de Flux Desktop (Inno Setup 6). No pide permisos de administrador.
#ifndef Origen
  #define Origen "..\dist\Flux"
#endif
#ifndef VersionApp
  #define VersionApp "0.2.0"
#endif
[Setup]
AppId={{6F0B7C52-6B0E-4D0B-9C55-F1A7F1D35C10}
AppName=Flux
AppVersion={#VersionApp}
AppPublisher=Fluxa
AppPublisherURL=https://fluxa-ia.com
DefaultDirName={localappdata}\Programs\Flux
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\dist
OutputBaseFilename=Flux-Desktop-Setup
SetupIconFile=flux.ico
UninstallDisplayIcon={app}\Flux.exe
UninstallDisplayName=Flux
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"
[Tasks]
Name: "escritorio"; Description: "Crear un acceso directo en el escritorio"
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
[Files]
Source: "{#Origen}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\build\LICENCIAS.txt"; DestDir: "{app}"; Flags: ignoreversion
[Icons]
Name: "{autoprograms}\Flux"; Filename: "{app}\Flux.exe"
Name: "{autodesktop}\Flux"; Filename: "{app}\Flux.exe"; Tasks: escritorio
[Run]
Filename: "{app}\Flux.exe"; Description: "Abrir Flux"; Flags: nowait postinstall skipifsilent
[Code]
const Clave = 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
function HayWebView: Boolean;
var V: String;
begin
  Result := (RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\' + Clave, 'pv', V) or
             RegQueryStringValue(HKCU, 'Software\' + Clave, 'pv', V)) and (V <> '') and (V <> '0.0.0.0');
end;
function InitializeSetup: Boolean;
var E: Integer;
begin
  Result := True;
  if not HayWebView then
    if SuppressibleMsgBox('Flux necesita Microsoft Edge WebView2, que es gratuito y no está en este equipo.' + #13#10 +
       '¿Abrir la página de descarga de Microsoft? Después vuelve a ejecutar este instalador.', mbConfirmation, MB_YESNO, IDNO) = IDYES then
    begin
      ShellExec('open', 'https://developer.microsoft.com/microsoft-edge/webview2/', '', '', SW_SHOW, ewNoWait, E);
      Result := False;
    end;
end;
