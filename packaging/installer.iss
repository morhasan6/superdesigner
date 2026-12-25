; SuperDesigner installer. Per-user install (no admin), one license-key field,
; registers the connector into Claude Desktop so the user does nothing by hand.
#define AppName "SuperDesigner"
#define AppVer GetEnv("SD_VERSION")
#if AppVer == ""
  #define AppVer "2.0.0"
#endif

[Setup]
AppName={#AppName}
AppVersion={#AppVer}
AppPublisher=SuperDesigner
DefaultDirName={localappdata}\{#AppName}
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=SuperDesigner-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\SuperDesigner.exe
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "he"; MessagesFile: "compiler:Languages\Hebrew.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "..\dist\SuperDesigner\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Run]
Filename: "{app}\SuperDesigner.exe"; Parameters: "--install ""{code:GetKey}"""; Flags: runhidden; StatusMsg: "Registering with Claude..."

[UninstallRun]
Filename: "{app}\SuperDesigner.exe"; Parameters: "--uninstall"; Flags: runhidden

[Code]
var KeyPage: TInputQueryWizardPage;

procedure InitializeWizard;
begin
  KeyPage := CreateInputQueryPage(wpWelcome,
    'מפתח רישיון', 'הזנת מפתח הרישיון',
    'הדביקו את מפתח הרישיון שקיבלתם. אפשר להשאיר ריק ולהפעיל מאוחר יותר מתוך Claude.');
  KeyPage.Add('מפתח:', False);
end;

function GetKey(Param: String): String;
begin
  Result := Trim(KeyPage.Values[0]);
end;
