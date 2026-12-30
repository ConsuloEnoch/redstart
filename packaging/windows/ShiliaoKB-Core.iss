#define MyAppName "水渠（Redstart）"
#define MyAppVersion "0.5.0-alpha.3"
#define MyAppExeName "ShiliaoKB.exe"

[Setup]
AppId={{E2789EA8-C1D4-4DD4-A68D-BA7DC1B92A17}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={autopf}\ShiliaoKB
DefaultGroupName=ShiliaoKB
OutputBaseFilename=ShiliaoKB-Core-{#MyAppVersion}-x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
LicenseFile=..\..\LICENSE
Compression=lzma2
SolidCompression=yes

[Files]
Source: "..\out\core\ShiliaoKB.dist\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\out\prereqs\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Icons]
Name: "{group}\ShiliaoKB"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\ShiliaoKB"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"

[Run]
Filename: "{tmp}\vc_redist.x64.exe"; Parameters: "/install /quiet /norestart"; StatusMsg: "安装 Microsoft Visual C++ 运行库…"; Flags: waituntilterminated
Filename: "{app}\{#MyAppExeName}"; Description: "启动{#MyAppName}"; Flags: nowait postinstall skipifsilent

