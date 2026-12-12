; Inno Setup recipe. Values are supplied by the release workflow with /D switches.

#ifndef AppVersion
  #error AppVersion must be provided, for example /DAppVersion=0.2.1
#endif
#ifndef SourceDir
  #error SourceDir must point to the PyInstaller onedir output
#endif
#ifndef OutputDir
  #error OutputDir must point to the release artifact directory
#endif
#ifndef IconFile
  #error IconFile must point to the generated Windows icon
#endif

#define AppName "Driftless Bundle Photometry"
#define AppExeName "DriftlessBundlePhotometry.exe"

[Setup]
AppId={{E03D0CD9-CA39-4B57-9BB2-77626F96C84C}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Driftless Bundle Photometry contributors
AppPublisherURL=https://github.com/mohebi-n-associates/DriftlessBundlePhotometry
AppSupportURL=https://github.com/mohebi-n-associates/DriftlessBundlePhotometry/issues
AppUpdatesURL=https://github.com/mohebi-n-associates/DriftlessBundlePhotometry/releases
DefaultDirName={localappdata}\Programs\Driftless Bundle Photometry
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
LicenseFile=..\..\LICENSE
OutputDir={#OutputDir}
OutputBaseFilename=Driftless-Bundle-Photometry-{#AppVersion}-Windows-x64-Setup
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\{#AppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
ChangesAssociations=no
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName={#AppName}
VersionInfoProductVersion={#AppVersion}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[InstallDelete]
; Replace the bundled runtime wholesale. Installing over an older version otherwise
; leaves its package metadata (for example driftless_bundle_photometry-0.4.3.dist-info)
; beside the new one, and the window title can report the old version.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{userdocs}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{userdocs}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
// Refuse to install an older DBF over a newer one without asking (audit P-L7). A
// silent install answers No, so scripted deployments never downgrade by accident.
const
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{E03D0CD9-CA39-4B57-9BB2-77626F96C84C}_is1';

function NextVersionPart(var Text: String): Integer;
var
  Dot: Integer;
begin
  Dot := Pos('.', Text);
  if Dot = 0 then
  begin
    Result := StrToIntDef(Text, 0);
    Text := '';
  end
  else
  begin
    Result := StrToIntDef(Copy(Text, 1, Dot - 1), 0);
    Delete(Text, 1, Dot);
  end;
end;

function CompareVersions(Left, Right: String): Integer;
var
  Part, A, B: Integer;
begin
  Result := 0;
  for Part := 1 to 3 do
  begin
    A := NextVersionPart(Left);
    B := NextVersionPart(Right);
    if A < B then
    begin
      Result := -1;
      Exit;
    end;
    if A > B then
    begin
      Result := 1;
      Exit;
    end;
  end;
end;

function InitializeSetup(): Boolean;
var
  Installed: String;
begin
  Result := True;
  if RegQueryStringValue(HKCU, UninstallKey, 'DisplayVersion', Installed) or
     RegQueryStringValue(HKLM, UninstallKey, 'DisplayVersion', Installed) then
  begin
    if CompareVersions('{#AppVersion}', Installed) < 0 then
      Result := SuppressibleMsgBox(
        'Driftless Bundle Photometry ' + Installed + ' is installed, which is newer than '
        + 'this installer ({#AppVersion}). Install the older version over it?',
        mbConfirmation, MB_YESNO, IDNO) = IDYES;
  end;
end;
