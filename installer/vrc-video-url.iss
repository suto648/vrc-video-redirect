; VRChat 動画URL変換 アプリ版のインストーラー(Inno Setup 6)。
; 作り方は installer/make_release.py を見る(先に exe を作り、build/stage に並べてから、これを通す)。
;
; ・管理者の権限なしで入る(ユーザーごとの場所 %LOCALAPPDATA%\Programs に入れる)。
;   yt-dlp を起動のたびに入れ替えるので、書き込める場所に置く必要がある。
; ・スタートメニューに入れ、デスクトップのアイコンは選べるようにする。
; ・ショートカットにアプリと同じ AppUserModelID を付ける(タスクバーのピン留めと、
;   動いている窓が1つのアイコンにまとまる)。

#define AppName "VRChat 動画URL変換"
#ifndef AppVersion
  #define AppVersion "2.0.0"
#endif
#define AppExe "vrc-video-url.exe"
#define AppUserModelID "suto648.VRCVideoURL"
#define Stage "..\build\stage"

[Setup]
AppId={{D4DB68B1-67BA-4AE5-85F0-09B505033F81}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=suto648
AppPublisherURL=https://github.com/suto648/vrc-video-redirect
AppSupportURL=https://github.com/suto648/vrc-video-redirect
DefaultDirName={localappdata}\Programs\VRCVideoURL
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist-installer
OutputBaseFilename=vrc-video-url-setup-{#AppVersion}
SetupIconFile=app.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
InfoBeforeFile={#Stage}\はじめにお読みください.txt
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#AppVersion}
VersionInfoDescription={#AppName} のセットアップ

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; AppUserModelID: "{#AppUserModelID}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; AppUserModelID: "{#AppUserModelID}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 起動してから増えた物(取ってきた yt-dlp・deno、変換の控え、窓の設定)も消す
Type: filesandordirs; Name: "{app}\tools"
Type: files; Name: "{app}\cache.json"
Type: filesandordirs; Name: "{localappdata}\VRCVideoURL"
