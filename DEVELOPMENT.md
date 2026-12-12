# 开发说明 · DropToWin

这份是给改代码的人看的。普通用户只需要 `README.md`。

- 用户向说明：`README.md`（中文）/ `README.en.md`（英文）
- 交接文档（当前进度、待办、踩过的坑）：**不进仓库**，另存在仓库同级的 `droptowin-md\`（个人运维内容，公开仓库只留本节以下的对外说明）
- 项目结构、接口、打包、必踩的坑都在下面

---

## 实现细节

```
iPhone Safari / 快捷指令
        │  HTTP（局域网）
        ▼
droptowin.py     ← HTTP 服务 0.0.0.0:8899
        │
        ├─ 写 Windows 剪贴板（ctypes，CF_UNICODETEXT）
        ├─ 读 Windows 剪贴板（文字 / 复制的文件路径 / 图片，图片走 Pillow）
        └─ 文件落盘到 base_dir，顺手按魔数补扩展名、HEIC 转 JPG
```

主要接口：

| 接口 | 方法 | 用途 |
|---|---|---|
| `/` | GET | 手机端网页 |
| `/setup` | GET | 配置向导页 |
| `/api/file?name=` | POST | 上传文件（raw body，支持 chunked） |
| `/api/file64?name=` | POST | 上传文件（Base64 走 JSON） |
| `/api/text` | POST | 文本写入电脑剪贴板 |
| `/api/clipboard` | GET | 读电脑剪贴板（文本 / 图片 / 文件） |
| `/api/clipboard/sync` | POST | 双向同步，返回手机剪贴板应变成的内容 |
| `/api/list` | GET | 按文件夹分组列出共享目录 |
| `/download?path=` | GET | 下载共享目录里的文件 |
| `/clip/img.png` | GET | 电脑剪贴板里的图片 |
| `/clip/file?i=&s=` | GET | 下载电脑剪贴板里复制的文件 |

**为什么用 Base64 传文件**：iOS 快捷指令在「请求体 = 文件」时无法绑定循环项，多文件上传会每次都发同一个文件。改成 Base64 塞进 JSON 字段可以绕开，代价是体积 +33%。

**为什么扩展名要猜**：快捷指令的「名称」属性不含扩展名。服务端读文件头魔数判断真实类型（docx/xlsx/pptx 靠 zip 内部目录、HEIC/JPEG/PNG/PDF 靠头字节），比 Content-Type 可靠。

**为什么 HEIC 要在服务端转 JPG**：微信勾「原图」发出来的 iPhone 照片是 HEIC，到快捷指令手里时类型是「文件」、文件名连扩展名都没有（实测 `name=4281`），指令里根本判断不出来。所以转换放在落盘后：魔数认出 HEIC，就另存一份同名 JPG（按 EXIF 摆正方向、质量 92），原文件保留不删。相册直传的照片快捷指令已经转好，不会重复转。装了 `pillow-heif` 才生效，见上面「可选依赖」。

**为什么页面用不了选中**：`user-select:none` 全局关闭，只放行剪贴板文字、输入框、文件名，避免误触选中整块界面。

---

## 开发

主程序是单文件 `_tools\droptowin.py`，四千八百多行：

| 位置 | 内容 |
|---|---|
| 文件头 | 配置读取、路径常量、日志、剪贴板封装 |
| `PAGE` | 手机端互传页面 |
| `SETUP_PAGE` | 配置向导页（含彩纸彩蛋） |
| `Handler` | HTTP 路由与所有接口 |
| `render_setup_page()` | 注入 IP 和快捷指令按钮 |
| `sniff_ext()` / `fix_ext()` | 按文件头魔数补扩展名（docx/xlsx/pptx 还看 zip 目录） |
| `heic_to_jpg()` | HEIC 另存一份 JPG，失败静默 |
| `schedule_alert()` / `_reveal()` | 文件到达提醒与自动开窗 |

页面文案是双语的：`PAGE` 用 JS 词典 `T{key:{zh,en}}`，`SETUP_PAGE` 用 `data-i18n` + 隐藏的英文块。语言优先级：`?lang=` → `localStorage.dtw_lang` → 浏览器语言。

打包成 exe 用 **Nuitka**（不是 PyInstaller —— 后者误报率高，VirusTotal 常见十几个引擎报毒）。脚本里的路径分支同时认 Nuitka 的 `__compiled__` 和 PyInstaller 的 `sys.frozen`：

```cmd
pip install nuitka
python -m nuitka --onefile --windows-console-mode=disable ^
  --include-package=PIL --include-package=pillow_heif ^
  --output-filename=DropToWin.exe droptowin.py
```

产物在 `DropToWin.exe`，数据目录是 exe 所在文件夹的上一级。exe 体积比 PyInstaller 略大，但误报少得多。

---

---

## English (moved from README.en.md)

```
iPhone Safari / Shortcuts
        │  HTTP (LAN)
        ▼
droptowin.py     ← HTTP server on 0.0.0.0:8899
        │
        ├─ writes the Windows clipboard (ctypes, CF_UNICODETEXT)
        ├─ reads the Windows clipboard (text / copied file paths / image via Pillow)
        └─ saves uploads into base_dir, fixing the extension and converting HEIC
```

| Endpoint | Method | Purpose |
|---|---|---|
| `/` | GET | Phone web page |
| `/setup` | GET | Setup wizard |
| `/api/file?name=` | POST | Upload (raw body, chunked supported) |
| `/api/file64?name=` | POST | Upload (Base64 in JSON) |
| `/api/text` | POST | Write text to the PC clipboard |
| `/api/clipboard` | GET | Read the PC clipboard (text / image / files) |
| `/api/clipboard/sync` | POST | Two-way sync |
| `/api/list` | GET | Shared files, grouped by folder |
| `/download?path=` | GET | Download a shared file |
| `/clip/img.png` | GET | Image from the PC clipboard |
| `/clip/file?i=&s=` | GET | Download a file copied on the PC |

**Why Base64 for uploads**: in Shortcuts, a "File" request body cannot bind to the repeat item, so multi-file uploads send the same file every time. Base64 in a JSON field sidesteps it, at +33% size.

**Why the extension is sniffed**: the Shortcuts "Name" field has no extension. The server reads magic bytes to determine the real type (docx/xlsx/pptx via the zip index, HEIC/JPEG/PNG/PDF via headers), which beats trusting Content-Type.

**Why HEIC is converted on the server**: a photo sent from WeChat as "Original" is HEIC, and by the time it reaches Shortcuts the item type is "File" with no extension at all (observed `name=4281`), so the shortcut cannot tell what it is. The server therefore converts after saving: once the magic bytes say HEIC, it writes a JPG with the same name (EXIF orientation applied, quality 92) and keeps the original. Photos shared straight from the library are already converted by the shortcut, so they are not converted twice. Requires `pillow-heif`, see "Optional dependencies" above.

**Why text cannot be selected**: `user-select:none` is global, with exceptions for clipboard text, inputs and file names.

---

## Development

The whole server is one file, `_tools\droptowin.py` (just over 2000 lines):

| Part | Contents |
|---|---|
| Header | config loading, paths, logging, clipboard helpers |
| `PAGE` | Phone web page |
| `SETUP_PAGE` | Setup wizard (with the confetti easter egg) |
| `Handler` | HTTP routing and all endpoints |
| `render_setup_page()` | Injects IP and shortcut buttons |
| `sniff_ext()` / `fix_ext()` | Recover the extension from magic bytes (docx/xlsx/pptx also check the zip index) |
| `heic_to_jpg()` | Save a JPG copy of a HEIC, silently on failure |
| `schedule_alert()` / `_reveal()` | Arrival notification and window reveal |

UI text is bilingual: `PAGE` uses a JS dictionary `T{key:{zh,en}}`, `SETUP_PAGE` uses `data-i18n` plus a hidden English block. Language priority: `?lang=` → `localStorage.dtw_lang` → browser language.

Build a single exe with **Nuitka** (not PyInstaller — its bootloader triggers far more antivirus false positives). The path branch in the script handles both Nuitka's `__compiled__` and PyInstaller's `sys.frozen`:

```cmd
pip install nuitka
python -m nuitka --onefile --windows-console-mode=disable ^
  --include-package=PIL --include-package=pillow_heif ^
  --output-filename=DropToWin.exe droptowin.py
```

The result is `DropToWin.exe`; the data folder is the parent of wherever the exe sits.

---


---

## 打包（Windows）

### exe 版（Nuitka standalone + Inno Setup）

一条命令：双击根目录 `打包.bat`（约 8–12 分钟）。它做三件事：

1. `--standalone` 编译到 `_build\droptowin.dist\`（`DTW_BUILD` 可覆盖，默认仓库内 `_build\`）
2. `iscc` 把 dist 打成 `..\droptowin-releases\DropToWin-Setup-<版本>.exe`（没装 Inno 就跳过）
3. `pack.py` 打脚本版 `..\droptowin-releases\DropToWin-v<版本>.zip`

不再有 onefile / 绿色版。单文件每次启动都要解压到 `%LOCALAPPDATA%\DropToWin1xx`，
在杀软眼里就是"往 AppData 写 exe 再调 netsh"，火绒会反复弹（实测勾了"记住"也没用）；
而且每次解压产生两个进程，卸载时删自己删不干净。

几个必须记住的点：

- `--include-module=winreg` 不能省，函数内 import 的模块 Nuitka 收集不到
- `--windows-console-mode=attach` → 双击无控制台，子进程必须走 `_spawn/_popen`
- 安装布局：程序在 `{app}\app\`，数据在 `{app}\`（`BASE_DIR` 认 `basename == "app"`）
- 安装包默认 `{localappdata}\DropToWin`、`PrivilegesRequired=lowest`、`AppId` 固定
- `[UninstallRun]` 先 `--stop` 再删文件；`收件箱/文本` 加 `uninsneveruninstall`

### 产物

| 包 | 内容 |
|---|---|
| `DropToWin-Setup-x.y.z.exe` | 唯一的 EXE 分发形态；装完是 `{app}\app\` + 数据 |
| `DropToWin-vx.y.z.zip` | 脚本版（入口 + 使用说明 + `_tools/`） |

### 验证清单（每次打包后）

1. 解压到空目录（不要解到源码仓库里）
2. **从资源管理器双击** exe（不要用命令行，命令行有控制台，会掩盖句柄问题）
3. 首次启动要弹「配置向导」，防火墙那行要给出真实结论
4. 手机传一张图，电脑要自动弹出收件箱窗口并选中文件
5. 设置-应用卸载：进程 0、自启 0，`收件箱/文本` 要留着
6. 挂 10 分钟，任务管理器里**不应该**出现 netsh.exe（1.1.0 起不再周期探测）
