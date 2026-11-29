# _tools 目录文件说明

> 每个文件是干什么的、哪些能删、哪些别动。排错先看最下面"运行产物"一节。

## 代码与安装（6 个）

| 文件 | 作用 |
|---|---|
| `droptowin.py` | **服务主程序**（单文件，约 2000 行）：HTTP 服务 0.0.0.0:8899、网页界面、剪贴板读写（ctypes）、文件落盘、快捷指令配置页 |
| `watchdog.py` | **守护进程 + 托盘宿主**：每 30 秒探测 8899 端口，服务挂了自动拉起；用 8897 端口做单实例锁，重复启动直接退出。托盘也活在这个进程里（它是唯一常驻的东西） |
| `tray.py` | **托盘实现**（纯 ctypes，零第三方依赖）：状态图标（绿/黄/红）、左键面板（地址+二维码+收件箱/重启/退出+自启开关+最近接收）、右键菜单（向导/日志/检查更新/退出）。脚本版和 exe 版共用这一份 |
| `start.vbs` | **手动启动入口**（双击无窗口）：自动在 `%LOCALAPPDATA%\Programs\Python`、`Program Files`、`C:\Python*` 里找最新的 `pythonw.exe`（找不到再退回 PATH），然后拉起 watchdog.py。文件保持纯 ASCII + CRLF 是刻意的——WSH 按 GBK 读 .vbs，混入中文会编译报错 |
| `install.bat` | **安装入口**（双击）：找 Python 后调 `install.py`。不再提权、不调 PowerShell |
| `install.py` | **安装的实际逻辑**：建 收件箱/文本、写 config、写 HKCU Run 自启、放行防火墙（一次 UAC，直接拉 netsh.exe）、启动服务 |
| `allow-firewall.bat` | 单独放行防火墙（安装脚本失败时的备用）|
| `enable-autostart.bat` | 免安装 exe 版用：在启动文件夹建快捷方式（可选） |
| `disable-autostart.bat` | 免安装 exe 版用：删掉上面那个快捷方式 |
| `uninstall.bat` | **卸载入口**（双击，自动请求管理员权限）：停服务 → 删自启 → 撤防火墙 → 问你要不要删数据 |

## 配置（3 个）

| 文件 | 作用 |
|---|---|
| `config.json` | **本机配置**（现在放 `logs\config.json`，随程序删除）：数据目录 `base_dir`、端口 `port`、`advertise_ip`、HEIC 转 JPG 开关、两条快捷指令的中英链接（`url` 中文页用 / `url_en` 英文页用）。含个人信息，**不进仓库**。改完需重启服务（启动时只读一次）。链接若还指向 `icloud.com/shortcuts`，启动时会被自动换成基准值；想锁死加 `"shortcuts_pin": true` |
| `config.default.json` | **随包基准值**：安装时写一份到 `logs\config.json`（只写一次），同时原样放进程序目录（exe 是 `app\`，脚本版是 `_tools\`，每次安装覆盖）。程序启动时拿它把 config 里的旧 iCloud 链接换掉 —— 换链接只改这一个文件 |
| `config.example.json` | **仓库里的配置模板**：新用户复制成 `..\logs\config.json` 再改 |

## 运行产物（4 个，删了会自动重建）

| 文件 | 作用 | 排错用法 |
|---|---|---|
| `access.log` | HTTP 访问日志，每次请求一行，超 500KB 自动轮转 | "传了但电脑没收到"：看对应时间有没有 `POST /api/file`。有记录 → 去 `收件箱\` 找；没记录 → 手机没发出去，查快捷指令里的 IP |
| `watchdog.log` | 守护进程日志：拉起服务的记录 | "服务怎么老不在"：看这里有没有反复「检测到服务不在，正在拉起」 |
| `droptowin.out` | 服务崩溃输出，正常为空 | **服务起不来第一时间看这里**，崩溃时有真实 traceback。2026-11-24 的 GBK 启动崩溃就是靠它定位的 |
| `sync_state.json` | 剪贴板同步状态：手机/电脑两侧内容的哈希 | 用来判断"哪边是新内容"。删掉只会导致下次同步按"两边都新"处理（以手机为准） |

## 快速记忆

- **前 6 个是代码/安装**：日常别动；`config.json` 只有加改快捷指令链接时才碰
- **后 6 个是配置和产物**：`config.json` 别删；4 个运行产物随时可删
- 服务不响应的标准排查顺序：`droptowin.out` → `watchdog.log` → `access.log` → 双击 `allow-firewall.bat`

## 已知的编码坑（改代码前看）

- 中文 Windows 下 stdout/stderr 默认 GBK。`droptowin.py` 文件头已把输出流重配为 UTF-8
  （errors=replace），`watchdog.py` 拉起子进程时也加了 `PYTHONIOENCODING=utf-8` 双保险——
  新加 print 含特殊字符也不会崩，但别删这两处
- `.vbs` 必须纯 ASCII + CRLF，原因见上表 start.vbs 行
- **`netstat` 的输出在中文 Windows 是 GBK**。用 `subprocess.run(..., text=True)` 会按 UTF-8
  解码并抛 `UnicodeDecodeError`，结果被 except 吞掉 → 「重启服务」静默失效。
  `watchdog.pids_on_port()` 用 `raw.decode("mbcs")` 就是为了这个
- `config.json` 读取用 `utf-8-sig`（兼容 BOM），保存保持 UTF-8 即可

## 页面一览（都在 droptowin.py 里，字符串常量）

| 路径 | 常量 | 给谁看 |
|---|---|---|
| `/` | `PAGE` | 手机互传页（日常用） |
| `/setup` | `SETUP_PAGE` | 配置页：装快捷指令、分步教程 |
| `/welcome` | `WIZARD_PAGE` | **首次运行向导**：体检 → 扫配置页 → 认托盘图标 → 就绪。看完写 `.welcomed` 标记，之后走托盘「?」重看 |
| `/api/health` | — | 向导第 1 步的体检数据（版本、端口、IP、防火墙） |
| `/api/wake` | — | 第二次双击 exe 时把已有实例的面板唤起来，然后新进程退出 |
| `/api/allow-firewall` | — | 向导里点「修复」时提权跑 netsh 放行 8899 |
