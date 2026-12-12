; ============================================================
;  随手传 DropToWin · Inno Setup 脚本（v1.1.0 起）
;
;  由仓库根目录的 打包.bat 调 iscc 编译，版本号从外面传：
;      iscc /DMyAppVersion=1.1.0 /DSourceDir="...\droptowin.dist" DropToWin.iss
;
;  三条硬约束（改之前先想清楚）：
;   1. AppId 发布后**永远不能改**，否则升级会变成"又装了一份"。
;   2. 程序放 {app}\app\，数据放 {app}\，覆盖安装只替换 app\。
;   3. PrivilegesRequired=lowest：装到 %LOCALAPPDATA%，全程不要管理员。
; ============================================================

#define MyAppName "随手传 · DropToWin"
#define MyAppExe "DropToWin.exe"
#define MyAppPublisher "aichixiaojuzi"
#define MyAppUrl "https://github.com/aichixiaojuzi/droptowin"

#ifndef MyAppVersion
  #define MyAppVersion "1.1.0"
#endif

#ifndef SourceDir
  #define SourceDir "..\_build\droptowin.dist"
#endif

[Setup]
AppId={{2F5B7C14-9A3E-4D62-8B71-6C0E5A9D4F32}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppUrl}
AppSupportURL={#MyAppUrl}
DefaultDirName={localappdata}\DropToWin
DefaultGroupName={#MyAppName}
UninstallFilesDir={app}\app
DisableProgramGroupPage=yes
DisableDirPage=no
PrivilegesRequired=lowest
UsePreviousAppDir=yes
; 产物统一放仓库同级的 droptowin-releases\（与 pack.py 一致），不再散在盘根
OutputDir=..\..\droptowin-releases
OutputBaseFilename=DropToWin-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#MyAppName} {#MyAppVersion}
UninstallDisplayIcon={app}\app\{#MyAppExe}
SetupIconFile=droptowin.ico
CloseApplications=no
AllowNoIcons=yes

[Languages]
; 语言包跟着脚本走（installer\ChineseSimplified.isl），不依赖 Inno 的安装目录。
; 第一个就是默认语言。
Name: "zh"; MessagesFile: "ChineseSimplified.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}\app"; \
  Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\docs\使用说明-免安装版.txt"; DestDir: "{app}"; DestName: "使用说明.txt"; \
  Flags: ignoreversion
; 默认快捷指令：只写一次，用户改过就不再覆盖；卸载时随 logs 删除，重装会重新生成
Source: "..\_tools\config.default.json"; DestDir: "{app}\logs"; DestName: "config.json"; \
  Flags: onlyifdoesntexist
; 快捷指令链接的基准值：这一份每次安装都覆盖，程序启动时拿它把 config.json 里的旧链接换掉
Source: "..\_tools\config.default.json"; DestDir: "{app}\app"; Flags: ignoreversion
; 需要彻底删防火墙规则时手动跑（一次 UAC）；卸载后仍留在目录里
Source: "清理防火墙规则.bat"; DestDir: "{app}"; Flags: ignoreversion uninsneveruninstall

[InstallDelete]
; 跨 Python 大版本升级时，旧解释器 dll 不会自动消失，这里清一下（可选，删不掉也无害）
Type: files; Name: "{app}\app\python3*.dll"
; 1.1.0 之前的版本把 Edge profile 放在安装目录里，升级时顺手清掉
Type: filesandordirs; Name: "{app}\app-window"

[Dirs]
; 数据目录：卸载永远不删（照片都在里面）
Name: "{app}\收件箱"; Flags: uninsneveruninstall
Name: "{app}\文本";   Flags: uninsneveruninstall

[Icons]
Name: "{group}\{#MyAppName}";       Filename: "{app}\app\{#MyAppExe}"; IconFilename: "{app}\app\{#MyAppExe}"
Name: "{group}\卸载随手传 · DropToWin"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\app\{#MyAppExe}"; IconFilename: "{app}\app\{#MyAppExe}"; Tasks: desktopicon
; 根目录的中文入口：主程序在 app\ 里，用户打开安装目录也能找到
; Inno 会自动补 .lnk，这里不能自己写扩展名（否则变成 .lnk.lnk）
Name: "{app}\随手传 · DropToWin";     Filename: "{app}\app\{#MyAppExe}"; IconFilename: "{app}\app\{#MyAppExe}"
Name: "{app}\卸载随手传 · DropToWin"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\app\{#MyAppExe}"; Description: "Launch {#MyAppName}"; \
  Flags: nowait postinstall skipifsilent

[UninstallRun]
; 删文件之前把服务/托盘停掉，再清 HKCU Run 自启（Inno 自己不会动注册表自启）
Filename: "{app}\app\{#MyAppExe}"; Parameters: "--stop"; \
  Flags: runhidden waituntilterminated; RunOnceId: "StopService"
Filename: "{app}\app\{#MyAppExe}"; Parameters: "--cleanup-autostart"; \
  Flags: runhidden waituntilterminated; RunOnceId: "CleanupAutostart"

[UninstallDelete]
; 数据（收件箱/文本）不在这里 —— 那是留给用户的。
; app\ 也不能整目录删：卸载器 unins000.exe/.dat 就住在里面。
Type: files;          Name: "{app}\.welcomed"
Type: filesandordirs; Name: "{app}\logs"
Type: filesandordirs; Name: "{app}\app-window"
Type: filesandordirs; Name: "{localappdata}\DropToWinCache"

[Code]
{ 覆盖安装：旧版本可能正在跑，先 --stop 再让 Inno 替换 app\ }
procedure CurStepChanged(CurStep: TSetupStep);
var
  RC: Integer;
begin
  if CurStep = ssInstall then
    if FileExists(ExpandConstant('{app}\app\{#MyAppExe}')) then
      Exec(ExpandConstant('{app}\app\{#MyAppExe}'), '--stop', '',
           SW_HIDE, ewWaitUntilTerminated, RC);
end;
