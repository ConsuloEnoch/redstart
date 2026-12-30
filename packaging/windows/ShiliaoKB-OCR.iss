#ifndef OcrProfile
  #define OcrProfile "cpu"
#endif
#define MyAppVersion "0.5.0-alpha.3"

[Setup]
AppId={{BB4BB47D-5B92-4BAA-A9B1-89EC9A820E6C}-{#OcrProfile}
AppName=水渠（Redstart）OCR {#OcrProfile}
AppVersion={#MyAppVersion}
DefaultDirName={commonappdata}\ShiliaoKB\ocr-packs\{#OcrProfile}
OutputBaseFilename=ShiliaoKB-OCR-{#OcrProfile}-{#MyAppVersion}-x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
LicenseFile=..\..\LICENSE
Compression=lzma2
SolidCompression=yes

[Files]
Source: "..\out\{#OcrProfile}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
