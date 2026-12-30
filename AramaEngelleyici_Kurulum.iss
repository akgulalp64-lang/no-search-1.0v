; ============================================================
;  Arama Engelleyici - Kurulum Betiği (Inno Setup 6)
;  Derlemek için: Inno Setup'ta bu dosyayı açıp F9 tuşuna basın.
;  Önkoşul: dist\AramaEngelleyici.exe dosyası bu betiğin yanında olmalı.
; ============================================================

#define MyAppName "Arama Engelleyici"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Arama Engelleyici"
#define MyAppExeName "AramaEngelleyici.exe"

[Setup]
AppId={{B7E4C2A1-5F3D-4A8E-9C61-2D7F0E8A4B13}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=installer
OutputBaseFilename=AramaEngelleyici_Kurulum_v3
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
CloseApplications=yes
RestartApplications=no
CloseApplicationsFilter={#MyAppExeName}

[Languages]
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"

[Tasks]
Name: "desktopicon"; Description: "Masaüstü kısayolu oluştur"; GroupDescription: "Ek simgeler:"; Flags: unchecked
Name: "autostart"; Description: "Bilgisayar açılınca otomatik başlat (sistem tepsisinde gizli çalışır)"; GroupDescription: "Başlangıç:"

[Files]
Source: "dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{#MyAppName} Kaldır"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; Otomatik başlatma: uygulamanın kendi ayarıyla aynı anahtar ve değer adı kullanılır
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "AramaEngelleyici"; ValueData: """{app}\{#MyAppExeName}"" --gizli"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{#MyAppName} programını şimdi başlat"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Kaldırmadan önce çalışan programı kapat
Filename: "taskkill.exe"; Parameters: "/F /IM {#MyAppExeName}"; Flags: runhidden; RunOnceId: "KillApp"
