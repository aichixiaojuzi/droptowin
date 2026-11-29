#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
随手传 DropToWin - iPhone <-> PC 局域网互传
--------------------------------
用途：iPhone Safari 打开 http://<电脑IP>:8899
     1) 粘贴文本 -> 直接写进 Windows 剪贴板（同时存档到 文本/ 目录）
     2) 上传图片/文件 -> 直接落到 收件箱/ 目录
     3) 浏览/下载电脑上共享目录里的文件

核心零依赖，只用 Python 标准库。两个可选依赖：
  Pillow       读电脑剪贴板里的图片
  pillow-heif  把 iPhone 的 HEIC 转成 JPG（微信「原图」也走这条路）
没装也能跑，只是对应功能自动关闭。Ctrl+C 停止。
"""

VERSION = "1.1.0"

import base64
import ctypes
import datetime
import hashlib
import html
import http.server
import io
import json
import mimetypes
import os
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

# 中文 Windows 下 stdout/stderr 默认是 GBK，启动横幅里的 "⇄" 等字符会直接
# UnicodeEncodeError 让服务秒崩（被 pythonw/wd 拉起时表现为"无法启动"）。
# 统一重配为 UTF-8，编码不了的字符用 replace 兜底，print 永不再炸。
for _s in (sys.stdout, sys.stderr):
    if _s is not None and hasattr(_s, "reconfigure"):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

# 可选依赖：pillow-heif。注册后 Pillow 就能直接 Image.open 一个 HEIC。
# 没装（或装坏了）不影响任何核心功能，只关掉 HEIC→JPG 这一步。
try:
    import pillow_heif as _pillow_heif

    _pillow_heif.register_heif_opener()
    HEIC_SUPPORT = True
except Exception:
    HEIC_SUPPORT = False

PORT = 8899
# 打包成 exe 后 __file__ 指向临时解压目录，要用 sys.executable 才拿得到真实位置。
# Nuitka 走 __compiled__、PyInstaller 走 sys.frozen，两个都认。
_COMPILED = bool(getattr(sys, "frozen", False) or "__compiled__" in globals())


def _app_dir() -> str:
    """打包后要拿「用户双击的那个 exe 所在目录」。

    onefile 模式下 sys.executable 指向临时解压目录（Temp\\onefile_xxx），
    拿它当程序目录会把收件箱、日志全丢进临时文件夹，重启就没了。
    """
    if not _COMPILED:
        return os.path.dirname(os.path.abspath(__file__))
    for env_key in ("NUITKA_ONEFILE_BINARY", "NUITKA_ONEFILE_TEMP_BINARY"):
        cand = os.environ.get(env_key)
        if cand and os.path.isfile(cand):
            return os.path.dirname(os.path.abspath(cand))
    arg0 = sys.argv[0]
    if arg0 and arg0.lower().endswith(".exe") and os.path.isfile(arg0):
        return os.path.dirname(os.path.abspath(arg0))
    return os.path.dirname(os.path.abspath(sys.executable))


HERE = _app_dir()


def _exe_path() -> str:
    """用户双击的那个 exe 的完整路径。

    **这是打包后最容易踩的坑**：onefile 模式下 sys.executable 指向临时解压目录里的
    python.exe（实测 %LOCALAPPDATA%\\DropToWin103\\python.exe），拿它写开机自启，
    重启后路径就没了；拿它做"删掉自己"更是删错东西。
    """
    if not _COMPILED:
        return os.path.abspath(__file__)
    for env_key in ("NUITKA_ONEFILE_BINARY", "NUITKA_ONEFILE_TEMP_BINARY"):
        cand = os.environ.get(env_key)
        if cand and os.path.isfile(cand):
            return os.path.abspath(cand)
    arg0 = sys.argv[0]
    if arg0 and arg0.lower().endswith(".exe") and os.path.isfile(arg0):
        return os.path.abspath(arg0)
    return os.path.abspath(sys.executable)


def _self_pids() -> set:
    """本进程 + 它的 onefile 启动器。杀进程时绝不能碰这两个，否则等于自杀。

    Nuitka onefile 是"启动器 exe 拉起临时目录里的 python"两个进程，
    而启动器的镜像路径就是用户目录下的 DropToWin.exe —— 按目录找进程时
    一定会把自家启动器找出来。之前 taskkill /T 一杀，连自己一起死了，
    表现就是"点卸载，什么都没发生"。"""
    pids = {os.getpid()}
    parent = os.environ.get("NUITKA_ONEFILE_PARENT") or ""
    if parent.isdigit():
        pids.add(int(parent))
    if os.name == "nt":
        try:
            # 再往上找一层，防止父进程没写环境变量
            import ctypes.wintypes as wt
            k32 = ctypes.windll.kernel32
            k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
            snap = k32.CreateToolhelp32Snapshot(0x2, 0)     # TH32CS_SNAPPROCESS
            if snap and snap != wt.HANDLE(-1).value:
                class PE32(ctypes.Structure):
                    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
                                ("th32ProcessID", wt.DWORD),
                                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                                ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                                ("th32ParentProcessID", wt.DWORD),
                                ("pcPriClassBase", ctypes.c_long),
                                ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * 260)]
                pe = PE32()
                pe.dwSize = ctypes.sizeof(PE32)
                me = os.getpid()
                if k32.Process32FirstW(snap, ctypes.byref(pe)):
                    while True:
                        if pe.th32ProcessID == me:
                            pids.add(int(pe.th32ParentProcessID))
                            break
                        if not k32.Process32NextW(snap, ctypes.byref(pe)):
                            break
                k32.CloseHandle(snap)
        except Exception:
            pass
    pids.discard(0)
    return pids
# 程序根目录 = 程序文件所在的地方（安装版是 {app}，脚本版是 _tools 的上一层）。
# 日志和 config.json 固定放这里，卸载时随程序一起删 —— 之前日志跟着数据目录、
# 配置留在 {app} 根，结果卸载后总剩点什么。
if _COMPILED and os.path.basename(HERE).lower() != "_tools":
    PROGRAM_ROOT = (os.path.dirname(HERE)
                    if os.path.basename(HERE).lower() == "app" else HERE)
else:
    PROGRAM_ROOT = os.path.dirname(HERE)

# 数据目录（收件箱/文本）默认跟程序走，可被 config.json 的 base_dir 改到别处。
BASE_DIR = PROGRAM_ROOT

CFG = {}

LOG_DIR = os.path.join(PROGRAM_ROOT, "logs")
try:
    os.makedirs(LOG_DIR, exist_ok=True)
except OSError:
    LOG_DIR = tempfile.gettempdir()

BOOT_LOG = os.path.join(LOG_DIR, "DropToWin-启动.log")
CONFIG_PATH = os.path.join(LOG_DIR, "config.json")


def boot_log(msg: str) -> None:
    """启动留痕。

    exe 双击没反应时，这个文件是唯一能说话的证人 —— 没日志就只剩猜。
    记到程序目录，出问题让用户直接发过来。写失败就算了，不能因为日志挂了
    连服务都起不来。
    """
    try:
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(BOOT_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


# ---------------------------------------------------------------- 起子进程
#
# 这里有个只会在"打包成 exe 且从资源管理器双击"时出现的坑：
# 那种进程没有控制台，stdin 句柄是无效的（不是 NULL，是个坏值），
# subprocess.run(capture_output=True) 会让子进程继承它 → CreateProcess 报
# OSError(9, '句柄无效')。用 python.exe 跑永远复现不了，所以之前全测漏了。
# 两个办法一起用：显式给子进程一个空设备当 stdin；用 STARTF_USESHOWWINDOW
# 藏窗口，不再依赖 CREATE_NO_WINDOW（它解决不了句柄问题）。

def _startupinfo():
    try:
        import subprocess as _sp
        si = _sp.STARTUPINFO()
        si.dwFlags |= _sp.STARTF_USESHOWWINDOW
        si.wShowWindow = 0                      # SW_HIDE
        return si
    except Exception:
        return None


def _spawn(args, timeout: float = 20, **kw):
    """跑一个控制台程序，抓回输出。返回 CompletedProcess。"""
    kw.setdefault("stdin", subprocess.DEVNULL)
    si = _startupinfo()
    if si is not None:
        kw.setdefault("startupinfo", si)
    return subprocess.run(args, capture_output=True, timeout=timeout, **kw)


def _popen(args, **kw):
    """起一个不需要收输出的后台程序（浏览器、资源管理器、控制面板）。

    注意：这里**不能**设 STARTF_USESHOWWINDOW + SW_HIDE。实测过一次，explorer
    收到隐藏指令后窗口根本不出现 —— 用户看到的就是"手机传完了，电脑没反应"。
    只给一个空 stdin 就够了，那是为了躲开无控制台时的句柄问题。
    """
    kw.setdefault("stdin", subprocess.DEVNULL)
    return subprocess.Popen(args, **kw)

# 配置：新位置 logs\config.json；没有就读旧位置（程序目录\config.json），
# 读到旧的就顺手搬到新位置，升级用户不用手动改。
_LEGACY_CFG = os.path.join(HERE, "config.json")
_cfg_path = CONFIG_PATH if os.path.isfile(CONFIG_PATH) else _LEGACY_CFG

try:
    if os.path.isfile(_cfg_path):
        with open(_cfg_path, "r", encoding="utf-8-sig") as _f:
            _cfg = json.load(_f)
        if isinstance(_cfg, dict):
            CFG = _cfg
            if _cfg.get("base_dir"):
                BASE_DIR = str(_cfg["base_dir"])
            if _cfg.get("port"):
                PORT = int(_cfg["port"])
            if _cfg_path != CONFIG_PATH:
                try:
                    with open(CONFIG_PATH, "w", encoding="utf-8") as _f:
                        json.dump(CFG, _f, ensure_ascii=False, indent=2)
                except OSError:
                    pass
except Exception:
    pass

# ---------------------------------------------------------------- 快捷指令基准值
#
# 快捷指令是"产品内容"，不是用户设置：链接失效了必须能换，但 config.json 一旦落盘
# 就再也不会被安装包覆盖（onlyifdoesntexist）。所以基准值单独放在程序目录：
#   exe 版  {app}\app\config.default.json
#   脚本版  _tools\config.default.json
# 安装器每次覆盖这一份，启动时按下面的规则把 config.json 里的链接对齐过来。
#
# 只顶"还是产品给的链接"那种（指向 icloud.com/shortcuts 的），用户改成自己地址的不动；
# 想彻底锁死自己的配置就写 {"shortcuts_pin": true}。
_DEFAULTS_PATH = os.path.join(HERE, "config.default.json")


def _is_icloud_shortcut(u) -> bool:
    return isinstance(u, str) and bool(
        re.match(r"https?://(www\.)?icloud\.com/shortcuts/", u.strip(), re.I))


def _shortcuts_sync() -> None:
    """把 config.json 的快捷指令链接对齐到随包基准值。只碰链接，别的字段一律不动。"""
    if CFG.get("shortcuts_pin") is True:
        return
    try:
        with open(_DEFAULTS_PATH, "r", encoding="utf-8-sig") as f:
            base = json.load(f)
    except Exception:                              # 没有基准文件就什么也不做
        return
    want = base.get("shortcuts") if isinstance(base, dict) else None
    if not isinstance(want, list) or not want:
        return

    cur = CFG.get("shortcuts")
    if not isinstance(cur, list) or not cur:
        CFG["shortcuts"] = want
        _shortcuts_flush("首次写入快捷指令")
        return

    changed = False
    for d in want:
        if not isinstance(d, dict):
            continue
        # 按中文名或英文名认人：改了一个名字的也还认得出，不会平白多出一条
        hit = None
        for it in cur:
            if not isinstance(it, dict):
                continue
            if ((it.get("name") and it.get("name") == d.get("name")) or
                    (it.get("name_en") and it.get("name_en") == d.get("name_en"))):
                hit = it
                break
        if hit is None:                            # 新版加的条目，补回去
            cur.append(dict(d))
            changed = True
            continue
        for k in ("url", "url_en"):
            old, new = hit.get(k), d.get(k)
            if not new or old == new:
                continue
            if _is_icloud_shortcut(old):           # 还是产品给的链接 → 换成基准值
                hit[k] = new
                changed = True
    if changed:
        _shortcuts_flush("快捷指令链接已对齐到随包基准值")


def _shortcuts_flush(reason: str) -> None:
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(CFG, f, ensure_ascii=False, indent=2)
        boot_log(reason)
    except OSError as exc:
        boot_log("写 config.json 失败：%r" % (exc,))


_shortcuts_sync()

# 向导授权后要不要跑一次 netsh 确认规则存在（A/B 两种口径，测试期可切换）。
# config.json: {"wizard_fwcheck": false} 或地址栏加 ?fwcheck=0
FWCHECK = bool(CFG.get("wizard_fwcheck", True))

INBOX_DIR = os.path.join(BASE_DIR, "收件箱")
TEXT_DIR = os.path.join(BASE_DIR, "文本")
# 只有这两个目录会出现在手机上、也只有这两个会被创建。
# 【发给我】已彻底移除：电脑→手机走"剪贴板里选中文件"这条路。
SHARE_DIRS = [INBOX_DIR, TEXT_DIR]
SHARE_NAMES = tuple(os.path.basename(d) for d in SHARE_DIRS)

# 日志和配置已经固定在 PROGRAM_ROOT\logs（见文件开头），这里只留数据目录。
# 看过新手向导的标记。放 logs 里随程序一起删，根目录不留隐藏文件。
WELCOMED = os.path.join(LOG_DIR, ".welcomed")
# 旧版本把它放在程序根目录：升级后搬进来，避免向导又弹一次
_WELCOMED_OLD = os.path.join(PROGRAM_ROOT, ".welcomed")
try:
    if os.path.exists(_WELCOMED_OLD):
        if os.path.exists(WELCOMED):
            os.remove(_WELCOMED_OLD)
        else:
            os.replace(_WELCOMED_OLD, WELCOMED)
except OSError:
    pass


def _mark_welcomed() -> None:
    try:
        with open(WELCOMED, "w", encoding="utf-8") as f:
            f.write(datetime.datetime.now().isoformat(timespec="seconds"))
    except OSError:
        pass


def _open_wizard_then_mark(ip: str, port: int) -> bool:
    """开向导，**真的开出来了**才写「已看过」标记。

    以前是先写标记再开窗：Edge 没起来（profile 被占、被杀软拦）时标记已经落了，
    用户从此再也看不到向导 —— 这正是"有时候装了不弹"的来源。
    """
    if _open_wizard(ip, port):
        _mark_welcomed()
        return True
    boot_log("向导窗口没打开，不写标记，下次还能弹")
    return False


for d in SHARE_DIRS:
    os.makedirs(d, exist_ok=True)

# ---------------------------------------------------------------- 剪贴板

def _open_clipboard() -> bool:
    """剪贴板同一时间只能被一个进程打开，资源管理器/输入法常抢，重试几次。"""
    u32 = ctypes.windll.user32
    for _ in range(8):
        if u32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def set_clipboard_text(text: str) -> bool:
    """把文本写进 Windows 剪贴板（Unicode）。"""
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    GMEM_ZEROINIT = 0x0040

    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32

    k32.GlobalAlloc.restype = ctypes.c_void_p
    k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [ctypes.c_void_p]
    k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    k32.GlobalFree.argtypes = [ctypes.c_void_p]
    u32.OpenClipboard.argtypes = [ctypes.c_void_p]
    u32.SetClipboardData.restype = ctypes.c_void_p
    u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

    if not u32.OpenClipboard(None):
        return False
    try:
        u32.EmptyClipboard()
        buf = ctypes.create_unicode_buffer(text)
        size = ctypes.sizeof(buf)
        handle = k32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, size)
        if not handle:
            return False
        ptr = k32.GlobalLock(handle)
        if not ptr:
            k32.GlobalFree(handle)
            return False
        ctypes.memmove(ptr, buf, size)
        k32.GlobalUnlock(handle)
        if not u32.SetClipboardData(CF_UNICODETEXT, handle):
            k32.GlobalFree(handle)
            return False
        return True
    finally:
        u32.CloseClipboard()


def append_text_log(text: str):
    name = datetime.datetime.now().strftime("%Y-%m-%d") + ".md"
    path = os.path.join(TEXT_DIR, name)
    stamp = datetime.datetime.now().strftime("%H:%M:%S")
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"\n--- {stamp} ---\n{text}\n")


def get_clipboard_text():
    """读取 Windows 剪贴板里的文本，没有则返回 None。"""
    CF_UNICODETEXT = 13
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32

    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [ctypes.c_void_p]
    k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    u32.GetClipboardData.restype = ctypes.c_void_p
    u32.GetClipboardData.argtypes = [ctypes.c_uint]

    if not _open_clipboard():
        return None
    try:
        handle = u32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = k32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            k32.GlobalUnlock(handle)
    finally:
        u32.CloseClipboard()


def get_clipboard_files():
    """读剪贴板里被复制的文件/文件夹路径（资源管理器 Ctrl+C）。只读路径，不读内容。"""
    CF_HDROP = 15
    u32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32

    shell32.DragQueryFileW.restype = ctypes.c_uint
    shell32.DragQueryFileW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint,
    ]
    u32.GetClipboardData.restype = ctypes.c_void_p
    u32.GetClipboardData.argtypes = [ctypes.c_uint]
    u32.OpenClipboard.argtypes = [ctypes.c_void_p]

    if not _open_clipboard():
        return []
    try:
        handle = u32.GetClipboardData(CF_HDROP)
        if not handle:
            return []
        count = shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)
        if count <= 0 or count > 500:
            return []
        paths = []
        for i in range(count):
            need = shell32.DragQueryFileW(handle, i, None, 0)
            if need <= 0:
                continue
            buf = ctypes.create_unicode_buffer(need + 1)
            shell32.DragQueryFileW(handle, i, buf, need + 1)
            if buf.value:
                paths.append(buf.value)
        return paths
    finally:
        u32.CloseClipboard()


_clip_lock = threading.Lock()
_clip_cache = {"seq": -1, "png": b"", "size": (0, 0), "files": [], "text": ""}


def clipboard_snapshot():
    """剪贴板快照。核心思想：先用序列号判断有没有变化，变了才真正去读。

    - 没变化 -> 直接返回缓存，一次轮询只花一个计数器调用的时间
    - 变了   -> 只读"文字""路径字符串"或"图片像素"，绝不主动读文件内容
    - 文件   -> 只有手机点下载时才会真的读字节并流式发送
    """
    try:
        seq = ctypes.windll.user32.GetClipboardSequenceNumber()
    except Exception:
        seq = 0

    with _clip_lock:
        if _clip_cache["seq"] == seq:
            return _clip_cache

    text = get_clipboard_text() or ""
    png, size, files = b"", (0, 0), []

    paths = get_clipboard_files()
    if paths:
        for p in paths[:20]:
            try:
                st = os.stat(p)
            except OSError:
                continue
            files.append({
                "name": os.path.basename(p.rstrip("\\/")) or p,
                "path": p,
                "bytes": st.st_size,
                "size": human_size(st.st_size),
                "is_dir": os.path.isdir(p),
            })
    else:
        try:
            from PIL import ImageGrab

            got = ImageGrab.grabclipboard()
            if got is not None and hasattr(got, "save"):
                buf = io.BytesIO()
                got.save(buf, format="PNG")
                png = buf.getvalue()
                size = got.size
        except Exception:
            pass

    with _clip_lock:
        _clip_cache.update({
            "seq": seq, "png": png, "size": size, "files": files, "text": text,
        })
        return _clip_cache

# ---------------------------------------------------------------- 双向同步

SYNC_STATE_PATH = os.path.join(HERE, "sync_state.json")
_sync_lock = threading.Lock()
_sync_state = {"pc_hash": "", "phone_hash": ""}


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]


def _load_sync_state():
    try:
        with open(SYNC_STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            _sync_state["pc_hash"] = str(data.get("pc_hash") or "")
            _sync_state["phone_hash"] = str(data.get("phone_hash") or "")
    except Exception:
        pass


def _save_sync_state():
    try:
        with open(SYNC_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(_sync_state, f)
    except Exception:
        pass


def _record_sync(final_text: str):
    """同步完成后两边内容一致，把双方 hash 都记成同一个。"""
    h = _hash(final_text)
    with _sync_lock:
        _sync_state["pc_hash"] = h
        _sync_state["phone_hash"] = h
    _save_sync_state()


def sync_clipboard(phone_text: str):
    """双向同步裁决。返回 (手机剪贴板最终应该变成的内容, action)。

    判断依据是"上次同步时两边各是什么"，而不是时间戳 —— iOS 拿不到剪贴板的
    修改时间，只能靠差分：谁跟上次不一样，就是谁改了。
    """
    pc_text = get_clipboard_text() or ""
    pc_hash = _hash(pc_text)
    phone_hash = _hash(phone_text)

    if pc_hash == phone_hash:
        _record_sync(pc_text)
        return pc_text, "same"

    # 手机剪贴板为空时绝不推送，否则会把电脑剪贴板清空
    if not phone_text.strip():
        _record_sync(pc_text)
        return pc_text, "pull"

    with _sync_lock:
        last_pc = _sync_state["pc_hash"]
        last_phone = _sync_state["phone_hash"]

    phone_changed = (not last_phone) or (phone_hash != last_phone)
    pc_changed = (not last_pc) or (pc_hash != last_pc)

    if phone_changed and not pc_changed:
        action = "push"
    elif pc_changed and not phone_changed:
        action = "pull"
    else:
        # 两边都变了（或首次同步）：用户正拿着手机操作，默认按"发送"处理。
        # 想从电脑拉到手机，手机就别先改，保持上次同步时的内容即可。
        action = "push"

    if action == "push":
        # 电脑原来的内容会被覆盖，先存档，方便找回
        if pc_text.strip() and pc_hash != last_pc:
            append_text_log(f"[被手机覆盖前，电脑剪贴板内容]\n{pc_text}")
        if set_clipboard_text(phone_text):
            append_text_log(phone_text)
            _record_sync(phone_text)
            file_log(f"    << 同步 手机->电脑 ({len(phone_text)} 字)")
            return phone_text, "push"
        # 写不进电脑剪贴板（被别的程序占着），退化成拉取
        _record_sync(pc_text)
        return pc_text, "pull"

    # 手机会被电脑内容覆盖，但如果手机里有上次同步之后新复制的东西，先存档防丢
    if phone_text.strip() and phone_hash != last_phone and phone_hash != pc_hash:
        append_text_log(f"[被电脑覆盖前，手机剪贴板内容]\n{phone_text}")

    _record_sync(pc_text)
    file_log(f"    << 同步 电脑->手机 ({len(pc_text)} 字)")
    return pc_text, "pull"


# ---------------------------------------------------------------- 工具

BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_name(name: str) -> str:
    name = os.path.basename((name or "").replace("\\", "/"))
    name = BAD_CHARS.sub("_", name).strip().strip(".")
    return name[:120] or "未命名"


def sniff_ext(path: str) -> str:
    """靠文件头魔数判断真实类型，给没有扩展名的文件补上。比 Content-Type 可靠。"""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return ""

    if head[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if head[:4] == b"GIF8":
        return ".gif"
    if head[:4] == b"%PDF":
        return ".pdf"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"heim", b"mif1", b"msf1"):
            return ".heic"
        if brand in (b"avif", b"avis"):
            return ".avif"
        if brand == b"qt  ":
            return ".mov"
        return ".mp4"
    if head[:4] == b"PK\x03\x04":
        # zip 容器，再细分 Office 格式
        try:
            import zipfile

            with zipfile.ZipFile(path) as z:
                names = z.namelist()
            if any(n.startswith("word/") for n in names):
                return ".docx"
            if any(n.startswith("xl/") for n in names):
                return ".xlsx"
            if any(n.startswith("ppt/") for n in names):
                return ".pptx"
        except Exception:
            pass
        return ".zip"
    if head[:4] == b"\xd0\xcf\x11\xe0":
        return ".doc"
    return ""


def unique_path(folder: str, name: str) -> str:
    target = os.path.join(folder, name)
    if not os.path.exists(target):
        return target
    stem, ext = os.path.splitext(name)
    i = 2
    while True:
        cand = os.path.join(folder, f"{stem} ({i}){ext}")
        if not os.path.exists(cand):
            return cand
        i += 1


def fix_ext(folder: str, target: str) -> str:
    """文件没扩展名就按魔数补一个，返回（可能改名后的）路径。

    iOS 相册和微信分享出来的文件经常连扩展名都没有，Content-Type 又不可信，
    只能读文件头。改名失败就保持原样，不打断上传。
    """
    if os.path.splitext(target)[1]:
        return target
    guess = sniff_ext(target)
    if not guess:
        return target
    renamed = unique_path(folder, os.path.basename(target) + guess)
    try:
        os.replace(target, renamed)
        return renamed
    except OSError:
        return target


def heic_to_jpg(target: str) -> str:
    """给落盘的 HEIC/HEIF 另存一份同名 JPG，返回 JPG 路径；没转成就返回 ""。

    为什么放在服务端：微信「原图」发出来的照片，到快捷指令手里时类型是「文件」、
    文件名连扩展名都没有（实测 name=4281），指令里没法判断，只能等落盘后用
    魔数认出 .heic 再转。相册直传的照片快捷指令已转好，不会走到这里。

    - 原文件保留：只是多一份，删不删由用户决定
    - 同名 JPG 已存在（重传）就加 (2)，绝不覆盖已有文件
    - 任何失败都只写 file_log，不影响上传本身
    """
    if not HEIC_SUPPORT or not CFG.get("heic_to_jpg", True):
        return ""
    stem, ext = os.path.splitext(target)
    if ext.lower() not in (".heic", ".heif"):
        return ""

    out = ""
    try:
        from PIL import Image, ImageOps

        with Image.open(target) as im:
            im = ImageOps.exif_transpose(im)  # 按 EXIF 方向摆正，不然手机竖拍会躺着
            if im.mode != "RGB":
                im = im.convert("RGB")  # HEIC 可能带透明通道，JPEG 存不了
            out = unique_path(os.path.dirname(target), os.path.basename(stem) + ".jpg")
            im.save(out, "JPEG", quality=92)
        file_log(f"    .. heic→jpg {os.path.basename(out)} ({human_size(os.path.getsize(out))})")
        return out
    except Exception as exc:  # noqa: BLE001
        # 写到一半失败会留下半张图，删掉，别让用户以为转换成功了
        if out and os.path.exists(out):
            try:
                os.remove(out)
            except OSError:
                pass
        file_log(f"    !! heic→jpg 失败 {os.path.basename(target)}: {exc}")
        return ""


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


# ---------------------------------------------------------------- 到达提醒

LOG_PATH = os.path.join(LOG_DIR, "access.log")


def file_log(line: str):
    """请求日志落盘，带简单轮转。pythonw 无控制台，只能靠文件排错。"""
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 500_000:
            with open(LOG_PATH, "r", encoding="utf-8", errors="ignore") as f:
                tail = f.readlines()[-300:]
            with open(LOG_PATH, "w", encoding="utf-8") as f:
                f.writelines(tail)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  {line}\n")
    except OSError:
        pass


_alert_lock = threading.Lock()
_alert_state = {"count": 0, "last": "", "stamp": 0.0}


# ---------------------------------------------------------------- 资源管理器窗口
# 目的：收件箱窗口已经开着的时候别再开一个新的，直接把它提到前台并选中新文件。
# 只用 ctypes 走 COM（Shell.Application），不引入 pywin32。

class _VARIANT_U(ctypes.Union):
    _fields_ = [
        ("llVal", ctypes.c_longlong),
        ("lVal", ctypes.c_long),
        ("boolVal", ctypes.c_short),
        ("bstrVal", ctypes.c_void_p),
        ("pdispVal", ctypes.c_void_p),
        ("ptr", ctypes.c_void_p),
        ("dblVal", ctypes.c_double),
        ("_pad", ctypes.c_byte * 16),  # VARIANT 的联合体是 16 字节，漏了这行整个结构会短 8 字节
    ]


class _VARIANT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort),
        ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
        ("u", _VARIANT_U),
    ]


class _DISPPARAMS(ctypes.Structure):
    _fields_ = [
        ("rgvarg", ctypes.POINTER(_VARIANT)),
        ("rgdispidNamedArgs", ctypes.POINTER(ctypes.c_long)),
        ("cArgs", ctypes.c_uint),
        ("cNamedArgs", ctypes.c_uint),
    ]


VT_EMPTY, VT_I4, VT_BSTR, VT_DISPATCH, VT_BOOL = 0, 3, 8, 9, 11
DISPATCH_METHOD, DISPATCH_PROPERTYGET, DISPATCH_PROPERTYPUT = 1, 2, 4
DISPID_PROPERTYPUT = -3

_ole32 = ctypes.oledll.ole32      # 这里的函数返回 HRESULT，用 oledll 能自动抛错
_oleaut32 = ctypes.windll.oleaut32  # BSTR 函数返回的是指针，不能用 oledll（它按 HRESULT 解释会溢出）
_oleaut32.SysAllocString.restype = ctypes.c_void_p
_oleaut32.SysAllocString.argtypes = [ctypes.c_wchar_p]
_oleaut32.SysFreeString.restype = None
_oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]


class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_uint), ("d2", ctypes.c_ushort),
                ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]


_GUID_NULL = _GUID(0, 0, 0, (ctypes.c_ubyte * 8)())  # riid 必须给 IID_NULL，传 NULL 会崩


class _Disp:
    """够用就好的 IDispatch 外壳：取属性、调方法、设属性。"""

    def __init__(self, ptr):
        self.ptr = ptr if isinstance(ptr, ctypes.c_void_p) else ctypes.c_void_p(ptr)
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        self._get_ids = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p),
            ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_long))(vtbl[5])
        self._invoke = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p, ctypes.c_uint,
            ctypes.c_ushort, ctypes.POINTER(_DISPPARAMS), ctypes.POINTER(_VARIANT),
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint))(vtbl[6])
        self._release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])

    def _dispid(self, name: str) -> int:
        did = ctypes.c_long()
        names = (ctypes.c_wchar_p * 1)(name)
        self._get_ids(self.ptr, ctypes.byref(_GUID_NULL), names, 1, 0, ctypes.byref(did))
        return did.value

    def _call(self, name: str, args: tuple, flags: int):
        n = len(args)
        arr = (_VARIANT * max(n, 1))()
        bstrs = []
        for i, a in enumerate(reversed(args)):  # COM 的参数是倒序放的
            v = arr[i]
            if isinstance(a, _Disp):
                v.vt, v.pdispVal = VT_DISPATCH, a.ptr
            elif isinstance(a, bool):
                v.vt, v.boolVal = VT_BOOL, -1 if a else 0
            elif isinstance(a, int):
                v.vt, v.lVal = VT_I4, a
            else:
                p = _oleaut32.SysAllocString(str(a))
                bstrs.append(p)
                v.vt, v.bstrVal = VT_BSTR, p
        params = _DISPPARAMS(arr, None, n, 0)
        if flags == DISPATCH_PROPERTYPUT:
            named = (ctypes.c_long * 1)(DISPID_PROPERTYPUT)
            params.rgdispidNamedArgs = named
            params.cNamedArgs = 1
        dispid = self._dispid(name)

        def invoke(mode):
            out = _VARIANT()
            self._invoke(self.ptr, dispid, ctypes.byref(_GUID_NULL), 0, mode,
                         ctypes.byref(params), ctypes.byref(out), None, None)
            return out

        try:
            res = invoke(flags)
            # Shell 对象里有些成员（比如 Windows）只能按方法调，属性取会返回空
            if res.vt == VT_EMPTY and flags == DISPATCH_PROPERTYGET:
                res = invoke(DISPATCH_METHOD)
        finally:
            for p in bstrs:
                _oleaut32.SysFreeString(p)
        if res.vt == VT_DISPATCH and res.pdispVal:
            return _Disp(res.pdispVal)
        if res.vt == VT_I4:
            return res.lVal
        if res.vt == 20:  # VT_I8，x64 上 HWND 可能走这个
            return res.llVal
        if res.vt == VT_BOOL:
            return res.boolVal != 0
        if res.vt == VT_BSTR and res.bstrVal:
            s = ctypes.wstring_at(res.bstrVal)
            _oleaut32.SysFreeString(res.bstrVal)
            return s
        return None

    def get(self, name):
        return self._call(name, (), DISPATCH_PROPERTYGET)

    def put(self, name, value):
        return self._call(name, (value,), DISPATCH_PROPERTYPUT)

    def call(self, name, *args):
        return self._call(name, args, DISPATCH_METHOD)

    def release(self):
        try:
            self._release(self.ptr)
        except Exception:
            pass
        self.ptr = None



_com_local = threading.local()


def _shell():
    """拿 Shell.Application。COM 是「每个线程各自初始化」的，所以用 thread-local 记。"""
    if not getattr(_com_local, "ready", False):
        ctypes.windll.ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        _com_local.ready = True
    clsid = _GUID(0x13709620, 0xC279, 0x11CE,
                  (ctypes.c_ubyte * 8)(0xA4, 0x9E, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00))
    iid = _GUID(0x00020400, 0, 0,
                (ctypes.c_ubyte * 8)(0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46))
    ptr = ctypes.c_void_p()
    _ole32.CoCreateInstance(ctypes.byref(clsid), None, 5, ctypes.byref(iid),
                            ctypes.byref(ptr))  # CLSCTX_INPROC_SERVER | LOCAL_SERVER
    return _Disp(ptr)


def _norm_path(p: str) -> str:
    p = (p or "").replace("/", "\\")
    if p.startswith("\\\\?\\"):
        p = p[4:]
    return os.path.normcase(os.path.normpath(p)).rstrip("\\")


def _window_folder(w, doc) -> str:
    """取窗口当前所在的文件夹。优先 Folder.Self.Path，取不到再退回 LocationURL。"""
    try:
        path = doc.get("Folder").get("Self").get("Path")
        if path:
            return path
    except Exception:
        pass
    try:
        url = w.get("LocationURL")
        if url and url.lower().startswith("file:///"):
            return urllib.parse.unquote(url[8:])
    except Exception:
        pass
    return ""


def _find_window_for(folder: str):
    """找已经打开这个文件夹的资源管理器窗口，返回 (hwnd, document, window) 或 None。"""
    want = _norm_path(folder)
    app = _shell()
    wins = None
    seen = []
    try:
        wins = app.get("Windows")
        count = wins.get("Count") or 0
        for i in range(count):
            w = doc = None
            try:
                w = wins.call("Item", i)
                hwnd = w.get("HWND")
                if not hwnd or not _USER32.IsWindow(hwnd):
                    continue
                doc = w.get("Document")
                if doc is None:
                    continue
                got = _window_folder(w, doc)
                seen.append(got or "?")
                if got and _norm_path(got) == want:
                    return hwnd, doc, w  # 交给调用方释放
                doc.release()
                w.release()
            except Exception as exc:
                seen.append(f"读取失败:{exc}")
                continue
        # 没命中时把看到的窗口路径写进日志，方便现场排查到底差在哪
        file_log(f"    .. 窗口 {count} 个，路径：{' | '.join(seen) if seen else '无'}")
        return None
    finally:
        if wins is not None:
            try:
                wins.release()
            except Exception:
                pass
        try:
            app.release()
        except Exception:
            pass


def _activate(hwnd: int):
    """把窗口提到前台。

    后台进程直接 SetForegroundWindow 会被 Windows 的前台锁挡掉（只闪任务栏），
    得先 AttachThreadInput 挂到当前前台线程上再抢，这是唯一稳定的做法。
    """
    try:
        h = ctypes.c_void_p(hwnd)
        if _USER32.IsIconic(h):
            _USER32.ShowWindow(h, 9)  # SW_RESTORE
        _USER32.BringWindowToTop(h)
        if _USER32.SetForegroundWindow(h) and _USER32.GetForegroundWindow() == h:
            return
        fg = _USER32.GetForegroundWindow()
        tid_fg = _USER32.GetWindowThreadProcessId(fg, None) if fg else 0
        tid_me = _KERNEL32.GetCurrentThreadId()
        if tid_fg and tid_fg != tid_me:
            _USER32.AttachThreadInput(tid_me, tid_fg, True)
            _USER32.BringWindowToTop(h)
            _USER32.SetForegroundWindow(h)
            _USER32.AttachThreadInput(tid_me, tid_fg, False)
        if _USER32.GetForegroundWindow() != h:
            _USER32.SwitchToThisWindow(h, True)
        if _USER32.GetForegroundWindow() != h:
            class FLASHWINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("hwnd", ctypes.c_void_p),
                            ("dwFlags", ctypes.c_uint), ("uCount", ctypes.c_uint),
                            ("dwTimeout", ctypes.c_uint)]
            fi = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0x2 | 0xC, 0, 0)
            _USER32.FlashWindowEx(ctypes.byref(fi))
    except Exception:
        pass


_USER32 = ctypes.windll.user32
_KERNEL32 = ctypes.windll.kernel32

# 64 位下句柄是 8 字节，不声明 argtypes 会被截断，SetForegroundWindow 静默失败
_USER32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
_USER32.SetForegroundWindow.restype = ctypes.c_bool
_USER32.GetForegroundWindow.restype = ctypes.c_void_p
_USER32.BringWindowToTop.argtypes = [ctypes.c_void_p]
_USER32.BringWindowToTop.restype = ctypes.c_bool
_USER32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
_USER32.ShowWindow.restype = ctypes.c_bool
_USER32.IsWindow.argtypes = [ctypes.c_void_p]
_USER32.IsWindow.restype = ctypes.c_bool
_USER32.IsIconic.argtypes = [ctypes.c_void_p]
_USER32.IsIconic.restype = ctypes.c_bool
_USER32.SwitchToThisWindow.argtypes = [ctypes.c_void_p, ctypes.c_bool]
_USER32.SwitchToThisWindow.restype = None
_USER32.AttachThreadInput.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_bool]
_USER32.AttachThreadInput.restype = ctypes.c_bool
_USER32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_USER32.GetWindowThreadProcessId.restype = ctypes.c_uint
_KERNEL32.GetCurrentThreadId.restype = ctypes.c_uint

# 找窗口用（向导抢前台）。64 位下句柄不声明会被截断。
_USER32.IsWindowVisible.argtypes = [ctypes.c_void_p]
_USER32.IsWindowVisible.restype = ctypes.c_bool
_USER32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
_USER32.GetWindowTextLengthW.restype = ctypes.c_int
_USER32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
_USER32.GetWindowTextW.restype = ctypes.c_int
_USER32.EnumWindows.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_USER32.EnumWindows.restype = ctypes.c_bool


def _activate_window_titled(needle: str, timeout: float = 6.0) -> bool:
    """等一个标题里含 needle 的可见窗口，然后抢到最前面。

    为什么需要它：向导窗口是 msedge 进程开的，我们只 Popen 了一下，
    没有任何激活动作；首次启动还要先跑一次 headless 预热，窗口出现得更晚，
    Windows 的前台锁会把"后台服务拉起的窗口"直接压在后面。
    """
    end = time.time() + timeout
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _scan():
        hits = []

        def _cb(hwnd, _lparam):
            try:
                if not _USER32.IsWindowVisible(hwnd):
                    return True
                n = _USER32.GetWindowTextLengthW(hwnd)
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                _USER32.GetWindowTextW(hwnd, buf, n + 1)
                if needle in buf.value:
                    hits.append(hwnd)
                    return False
            except Exception:                      # noqa: BLE001
                pass
            return True

        _USER32.EnumWindows(proto(_cb), 0)
        return hits

    while time.time() < end:
        hits = _scan()
        if hits:
            _activate(hits[0])
            return True
        time.sleep(0.25)
    return False

_reveal_lock = threading.Lock()


def _find_by_title(folder_name: str) -> int:
    """COM 拿不到窗口时的退路：按标题找资源管理器窗口（标题一般就是文件夹名）。

    只能前置、选不中文件，但至少不会因为「查不到」而多开一个窗口。
    """
    hits = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(hwnd, _):
        cls = ctypes.create_unicode_buffer(64)
        _USER32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "CabinetWClass":
            buf = ctypes.create_unicode_buffer(512)
            _USER32.GetWindowTextW(hwnd, buf, 512)
            if folder_name and folder_name in buf.value:
                hits.append(hwnd)
        return True

    try:
        _USER32.EnumWindows(EnumProc(cb), 0)
    except Exception:
        return 0
    return hits[0] if hits else 0


def _select_in(hwnd: int, doc, win, name: str):
    """在已经打开的窗口里选中文件，并把窗口提到前台。

    文件刚落盘时资源管理器视图可能还没刷新，ParseName 会返回空，所以重试几次。
    """
    picked = False
    for attempt in range(4):
        try:
            item = doc.get("Folder").call("ParseName", name)
            if item is not None:
                doc.call("SelectItem", item, 1 | 4 | 8)  # 选中 + 取消其它选中 + 滚到可见
                item.release()
                picked = True
                break
        except Exception as exc:
            file_log(f"    .. 选中第 {attempt + 1} 次失败：{exc}")
        time.sleep(0.25)
    _activate(hwnd)
    file_log(f"    .. {'选中 ' + name if picked else '视图还没刷新出 ' + name + '，只前置窗口'}")
    for obj in (doc, win):
        try:
            obj.release()
        except Exception:
            pass


def _open_folder(folder: str) -> bool:
    """打开一个文件夹窗口（卸载结果窗口的「打开文件夹」用它）。"""
    if not folder or not os.path.isdir(folder):
        folder = BASE_DIR
    try:
        os.startfile(folder)
        return True
    except Exception:
        pass
    try:
        _popen(["explorer", folder])
        return True
    except Exception:
        return False


def _reveal(path: str):
    """让用户看到新文件：收件箱没开就开一个，已经开着就选中新文件并提到前台。"""
    if not os.path.exists(path):
        return
    path = os.path.abspath(path)
    folder = os.path.dirname(path)
    name = os.path.basename(path)

    # 并发上传会起多个线程，串行化之后后面的才能看到前面刚开的窗口
    with _reveal_lock:
        hit = None
        try:
            hit = _find_window_for(folder)
        except Exception as exc:
            file_log(f"    .. 查窗口异常：{exc}")

        if hit:
            _select_in(hit[0], hit[1], hit[2], name)
            return

        # COM 没匹配上，再按标题找一次；找到就前置，绝不再开新窗
        hwnd = _find_by_title(os.path.basename(folder))
        if hwnd:
            file_log("    .. COM 未匹配，按标题找到窗口，只前置")
            _activate(hwnd)
            return

        file_log(f"    .. 没有已开窗口，新开并定位 {name}")
        try:
            _popen(f'explorer /select,"{path}"')
        except Exception as exc:
            file_log(f"    .. 打开资源管理器失败（{exc}）")
            return

        # explorer 从启动到窗口可枚举通常 200-800ms，等它出来再选中并提到前台
        for _ in range(20):
            time.sleep(0.25)
            try:
                hit = _find_window_for(folder)
            except Exception:
                hit = None
            if hit:
                _select_in(hit[0], hit[1], hit[2], name)
                return
        file_log("    .. 等不到新窗口（可能被杀软拦了）")


# 批量传输的合并窗口：1.2 秒内到齐的文件只处理最后一个，避免逐张开窗。
# 注意这里只管「同一批」，不管「开不开新窗口」——那是 _reveal 里按窗口存在与否决定的。
ALERT_QUIET = 1.2


def schedule_alert(path: str):
    """排队一次到达处理。只负责开一个文件夹窗口，不弹系统通知。"""
    with _alert_lock:
        _alert_state["count"] += 1
        _alert_state["last"] = path
        _alert_state["stamp"] = time.time()
    t = threading.Timer(ALERT_QUIET, _fire_alert)
    t.daemon = True
    t.start()


def _fire_alert():
    with _alert_lock:
        if time.time() - _alert_state["stamp"] < 1.0:
            return  # 还有新文件在进来，交给后面那轮处理
        count = _alert_state["count"]
        last = _alert_state["last"]
        _alert_state["count"] = 0
        _alert_state["last"] = ""
        _alert_state["stamp"] = 0.0

    if not last:
        return

    if count > 1:
        file_log(f"    .. 本批 {count} 个文件")

    # 到达反馈就是弹一个资源管理器窗口并选中文件；不弹系统通知。
    if CFG.get("open_folder", True):
        _reveal(last)


# ---------------------------------------------------------------- 二维码
# 只干一件事：把 http://<IP>:<PORT> 画成二维码，手机上扫一下就打开。
# 纯标准库实现（byte 模式、纠错等级 M、版本 1-6，够放局域网地址），
# 输出 SVG，不装 Pillow 也能用。

_QR_BLOCKS = {  # 版本: (块数, 每块数据码字, 每块纠错码字)，纠错等级固定 M
    1: (1, 16, 10),
    2: (1, 28, 16),
    3: (1, 44, 26),
    4: (2, 32, 18),
    5: (2, 43, 24),
    6: (4, 27, 16),
}
_QR_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34]}


def _gf_tables():
    exp = [0] * 512
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_GF_EXP, _GF_LOG = _gf_tables()


def _rs_ec(data: list, ec_len: int) -> list:
    """Reed-Solomon 纠错码字：把 data 当成多项式系数，取 mod 生成多项式后的余式。"""
    gen = [1]
    for i in range(ec_len):
        nxt = [0] * (len(gen) + 1)
        for j, coef in enumerate(gen):
            nxt[j] ^= coef
            if coef:
                nxt[j + 1] ^= _GF_EXP[(_GF_LOG[coef] + i) % 255]
        gen = nxt
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = rem[i]
        if coef:
            lc = _GF_LOG[coef]
            for j in range(1, len(gen)):
                if gen[j]:
                    rem[i + j] ^= _GF_EXP[(lc + _GF_LOG[gen[j]]) % 255]
    return rem[len(data):]


def _qr_bits(text: str):
    """返回 (版本, 交错后的码字位列表)。"""
    data = text.encode("utf-8")
    ver = None
    for v in range(1, 7):
        blocks, dcw, _ = _QR_BLOCKS[v]
        if 4 + 8 + 8 * len(data) <= blocks * dcw * 8:
            ver = v
            break
    if ver is None:
        return None, None
    blocks, dcw, ecw = _QR_BLOCKS[ver]
    total = blocks * dcw

    bits = [0, 1, 0, 0]  # byte 模式
    for i in range(7, -1, -1):
        bits.append((len(data) >> i) & 1)
    for b in data:
        for i in range(7, -1, -1):
            bits.append((b >> i) & 1)
    bits += [0] * min(4, total * 8 - len(bits))
    while len(bits) % 8:
        bits.append(0)
    codewords = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pads = (0xEC, 0x11)
    k = 0
    while len(codewords) < total:
        codewords.append(pads[k % 2])
        k += 1

    groups = [codewords[i * dcw:(i + 1) * dcw] for i in range(blocks)]
    ecs = [_rs_ec(g, ecw) for g in groups]
    out = []
    for i in range(dcw):
        for g in groups:
            out.append(g[i])
    for i in range(ecw):
        for e in ecs:
            out.append(e[i])

    stream = []
    for cw in out:
        for i in range(7, -1, -1):
            stream.append((cw >> i) & 1)
    return ver, stream


def _qr_matrix(text: str, mask: int = None):
    """生成二维码矩阵。mask 传 None 时自动挑惩罚分最低的。"""
    ver, stream = _qr_bits(text)
    if ver is None:
        return None
    size = 17 + 4 * ver

    def blank():
        return [[None] * size for _ in range(size)]

    def build(mask_id: int):
        m = blank()
        func = [[False] * size for _ in range(size)]

        def put(r, c, dark):
            if 0 <= r < size and 0 <= c < size:
                m[r][c] = dark
                func[r][c] = True

        for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
            for i in range(-1, 8):
                for j in range(-1, 8):
                    dark = (0 <= i <= 6 and 0 <= j <= 6) and (
                        i in (0, 6) or j in (0, 6) or (2 <= i <= 4 and 2 <= j <= 4))
                    put(r0 + i, c0 + j, dark)

        for i in range(8, size - 8):
            put(6, i, i % 2 == 0)
            put(i, 6, i % 2 == 0)

        pos = _QR_ALIGN[ver]
        for r in pos:
            for c in pos:
                if (r < 8 and c < 8) or (r < 8 and c > size - 9) or (r > size - 9 and c < 8):
                    continue
                for i in range(-2, 3):
                    for j in range(-2, 3):
                        put(r + i, c + j, max(abs(i), abs(j)) != 1)

        for i in range(9):  # 预留格式信息区（别踩已有的定位/时序图案）
            for r, c in ((8, i), (i, 8)):
                if m[r][c] is None:
                    put(r, c, False)
        for i in range(8):
            put(8, size - 1 - i, False)
            put(size - 1 - i, 8, False)
        put(size - 8, 8, True)  # 固定黑点

        idx = 0
        col = size - 1
        upward = True
        while col > 0:
            if col == 6:
                col -= 1
            rows = range(size - 1, -1, -1) if upward else range(size)
            for row in rows:
                for c in (col, col - 1):
                    if not func[row][c]:
                        bit = stream[idx] if idx < len(stream) else 0
                        idx += 1
                        if mask_bit(mask_id, row, c):
                            bit ^= 1
                        m[row][c] = bool(bit)
            upward = not upward
            col -= 2

        # 格式信息（纠错 M = 00），按标准位置写入：第 8 列上半 + 第 8 行左右两段
        fmt = mask_id
        d = fmt << 10
        g = 0b10100110111
        for i in range(4, -1, -1):
            if d & (1 << (i + 10)):
                d ^= g << i
        fmt = ((fmt << 10) | d) ^ 0b101010000010010
        for i in range(15):
            b = bool((fmt >> i) & 1)
            if i < 6:
                row = i
            elif i < 8:
                row = i + 1
            else:
                row = size - 15 + i
            m[row][8] = b
            if i < 8:
                col = size - i - 1
            elif i == 8:
                col = 7
            else:
                col = 15 - i - 1
            m[8][col] = b
        return m

    if mask is not None:
        return build(mask)

    best, best_score = None, None
    for k in range(8):
        m = build(k)
        s = _qr_penalty(m)
        if best_score is None or s < best_score:
            best, best_score = m, s
    return best


def mask_bit(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask_id == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if mask_id == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _qr_penalty(m) -> int:
    """四条标准惩罚规则，只影响观感，选个不容易糊的图案。"""
    n = len(m)
    score = 0
    for grid in (m, [list(col) for col in zip(*m)]):
        for row in grid:
            run, prev = 1, row[0]
            for v in row[1:]:
                if v == prev:
                    run += 1
                else:
                    if run >= 5:
                        score += run - 2
                    run, prev = 1, v
            if run >= 5:
                score += run - 2
            line = "".join("1" if v else "0" for v in row)
            score += 40 * (line.count("10111010000") + line.count("00001011101"))
    for r in range(n - 1):
        for c in range(n - 1):
            v = m[r][c]
            if m[r][c + 1] == v and m[r + 1][c] == v and m[r + 1][c + 1] == v:
                score += 3
    dark = sum(row.count(True) for row in m)
    total = n * n
    percent = dark * 100.0 / total
    score += int(abs(percent - 50) / 5) * 10
    return score


def qr_svg(text: str, scale: int = 4, quiet: int = 3) -> str:
    """二维码 SVG（页面用）。扫出来就是 text 这个地址。"""
    m = _qr_matrix(text)
    if not m:
        return ""
    n = len(m)
    span = n + quiet * 2
    path = []
    for y in range(n):
        x = 0
        while x < n:
            if not m[y][x]:
                x += 1
                continue
            start = x
            while x < n and m[y][x]:
                x += 1
            path.append(f"M{start + quiet} {y + quiet}h{x - start}v1h{start - x}z")
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {span} {span}" '
        f'width="{span * scale}" height="{span * scale}" shape-rendering="crispEdges" '
        f'role="img" aria-label="QR">'
        f'<rect width="{span}" height="{span}" fill="#fff"/>'
        f'<path d="{"".join(path)}" fill="#000"/></svg>'
    )


def qr_text(text: str) -> str:
    """把二维码画成「半块字符」，一行字符顶两行像素，控制台里不会拉得太长。"""
    m = _qr_matrix(text)
    if not m:
        return ""
    n = len(m)
    quiet = 2
    span = n + quiet * 2

    def dark(r, c):
        rr, cc = r - quiet, c - quiet
        return 0 <= rr < n and 0 <= cc < n and m[rr][cc]

    # 0=上下都白 1=只有上黑 2=只有下黑 3=都黑
    glyph = {0: " ", 1: "\u2580", 2: "\u2584", 3: "\u2588"}
    lines = []
    for r in range(0, span, 2):
        buff = []
        for c in range(span):
            code = (1 if dark(r, c) else 0) | (2 if r + 1 < span and dark(r + 1, c) else 0)
            buff.append(glyph[code])
        lines.append("".join(buff))
    return "\n".join(lines)


def qr_print(text: str):
    """往控制台写二维码。

    连着真实的控制台就按控制台代码页编码（中文 Windows 是 GBK），
    被重定向或管走时用 UTF-8，避免日志里出现乱码块。
    """
    art = qr_text(text)
    if not art:
        return
    try:
        if os.environ.get("DTW_QR_UTF8"):
            enc = "utf-8"
        elif sys.stdout.isatty():
            cp = ctypes.windll.kernel32.GetConsoleOutputCP() or 936
            enc = "utf-8" if cp == 65001 else f"cp{cp}"
        else:
            enc = "utf-8"
        sys.stdout.buffer.write((art + "\n").encode(enc, "replace"))
        sys.stdout.buffer.flush()
    except Exception:
        print(art)


def render_setup_page(ip: str, port: int) -> str:
    """把 config.json 里的 shortcuts 渲染成安装按钮。"""
    items = CFG.get("shortcuts") or []
    parts = []
    for idx, it in enumerate(items, 1):
        if not isinstance(it, dict):
            continue
        name = html.escape(str(it.get("name") or "快捷指令"))
        url = str(it.get("url") or "").strip()
        desc = html.escape(str(it.get("note") or ""))
        # name_en / note_en 可选：填了就支持英文界面，不填则回退到中文
        name_en = html.escape(str(it.get("name_en") or it.get("name") or ""), quote=True)
        desc_en = html.escape(str(it.get("note_en") or it.get("note") or ""), quote=True)
        # url_en 可选：英文页面指到英文版指令的链接，不填则和中文共用同一个 url
        url_en = str(it.get("url_en") or url).strip()
        if not url.lower().startswith(("http://", "https://")):
            continue
        parts.append(
            '<a class="linkbtn" href="{0}" data-href-zh="{0}" data-href-en="{1}" '
            'target="_blank" rel="noopener">'
            '<span class="num">{2}</span>'
            '<span class="body"><span class="name" data-en="{3}">{4}</span>'
            '<span class="desc" data-en="{5}">{6}</span></span>'
            '<span class="go" data-i18n="btn_add">添加</span></a>'.format(
                html.escape(url, quote=True), html.escape(url_en, quote=True),
                idx, name_en, name, desc_en, desc
            )
        )

    if parts:
        block = "".join(parts)
    else:
        block = (
            '<p class="muted" data-i18n="noshort">还没有配置快捷指令链接。在 '
            "<code>config.json</code> 里加上 <code>shortcuts</code> 字段，"
            "这里就会出现添加按钮。</p>"
        )

    # 页面顶部原来还有一块「地址 + 二维码」，跟方式一卡片里的地址重复，已去掉。
    # 二维码还在：电脑端托盘面板里有，工具提示里也是 /setup 地址。
    page = SETUP_PAGE.replace("{{SHORTCUTS}}", block)
    return page.replace("{{IP}}", ip).replace("{{PORT}}", str(port))


_FAVICON = None


def favicon_bytes() -> bytes:
    """站点图标，和托盘图标同一个样子（蓝底 + 状态点）。

    用途是给 Edge 的 app 模式窗口当任务栏图标 —— 不加这个的话，向导窗口
    在任务栏上是 Edge 的图标，跟托盘里那个蓝色小方块对不上。
    """
    global _FAVICON
    if _FAVICON is not None:
        return _FAVICON
    try:
        import io

        from PIL import Image, ImageDraw
        S = 256
        img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 0.23),
                            fill=(29, 78, 216, 255))
        c = int(S * 0.32)
        d.ellipse([S // 2 - c // 2, S // 2 - c // 2,
                   S // 2 + c // 2, S // 2 + c // 2], fill=(192, 221, 151, 255))
        buf = io.BytesIO()
        img.save(buf, format="ICO",
                 sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                        (64, 64), (128, 128), (256, 256)])
        _FAVICON = buf.getvalue()
    except Exception as exc:
        print(f"  生成站点图标失败: {exc}")
        _FAVICON = b""
    return _FAVICON


def render_wizard_page(ip: str, port: int) -> str:
    """首次运行向导。三个二维码：配置页、互传页、以及示意图里那个小面板的。"""
    page = WIZARD_PAGE.replace(
        "{{WQR}}", qr_svg(f"http://{ip}:{port}/setup", scale=5, quiet=2))
    page = page.replace(
        "{{MQR}}", qr_svg(f"http://{ip}:{port}", scale=4, quiet=2))
    page = page.replace(
        "{{MQR1}}", qr_svg(f"http://{ip}:{port}", scale=3, quiet=2))
    page = page.replace(
        "{{PQR}}", qr_svg(f"http://{ip}:{port}", scale=2, quiet=1))
    page = page.replace("{{WVER}}", "v" + VERSION)
    page = page.replace("{{ADDRSHORT}}", f"{ip}:{port}")
    page = page.replace("{{ADDR}}", f"http://{ip}:{port}")
    return page.replace("{{IP}}", ip).replace("{{PORT}}", str(port))


def _pythonw() -> str:
    """无窗口的 python 解释器。脚本版重启服务用它拉起 watchdog。"""
    exe = sys.executable
    if os.path.basename(exe).lower() == "python.exe":
        cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.isfile(cand):
            return cand
    return exe


def do_restart() -> int:
    """「重启服务.vbs」的后台逻辑：停掉旧进程，再把 watchdog 拉起来。

    逻辑放在 Python 里而不是 VBS 里，因为 VBS 没法测也没法留日志；
    这里每一步都能写进 启动.log。
    """
    boot_log("重启服务：开始")
    victims = set(_pids_on_port(PORT)) | set(_pids_on_port(8897))
    victims.discard(os.getpid())
    for pid in sorted(victims):
        # 不用 taskkill：火绒会把它当"程序调用系统进程"拦下来
        _terminate_pid(pid)
    boot_log("重启服务：结束了 %d 个旧进程" % len(victims))
    if victims:
        time.sleep(1.2)                    # 等端口真的松开

    wd = os.path.join(HERE, "watchdog.py")
    if not os.path.isfile(wd):
        boot_log("重启服务：找不到 watchdog.py（%s）" % wd)
        return 1
    try:
        _popen([_pythonw(), wd], cwd=HERE,
               creationflags=(subprocess.DETACHED_PROCESS
                              | subprocess.CREATE_NEW_PROCESS_GROUP))
        boot_log("重启服务：watchdog 已拉起")
    except Exception as exc:                # noqa: BLE001
        boot_log("重启服务：拉起失败 %r" % (exc,))
        return 1
    return 0


_IP_CACHE = {"t": 0.0, "ips": []}


def _ipconfig_ipv4s() -> list:
    """兜底：从 ipconfig 里抠 IPv4。

    只在 getaddrinfo 拿不到可用地址时才调用（典型场景就是 Clash TUN 把默认路由
    抢走、主机名只解析出 198.18.0.1）。ipconfig 是系统自带只读命令。
    """
    try:
        r = _spawn(["ipconfig"], timeout=6, text=True,
                   encoding="mbcs", errors="replace")
        return re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", r.stdout or "")
    except Exception:
        return []


def _ip_ok(ip: str) -> bool:
    if not ip:
        return False
    if ip.startswith(("127.", "169.254.", "0.", "255.")):
        return False
    if ip.startswith(("198.18.", "198.19.")):
        return False          # Clash TUN 的 fake-ip 段，手机根本到不了
    if ip.startswith("100."):
        try:
            if 64 <= int(ip.split(".")[1]) <= 127:
                return False  # CGNAT / Tailscale
        except Exception:
            pass
    return True


def _ip_rank(ip: str) -> int:
    if ip.startswith("192.168."):
        return 0
    if ip.startswith("10."):
        return 1
    if ip.startswith("172."):
        try:
            if 16 <= int(ip.split(".")[1]) <= 31:
                return 2
        except Exception:
            pass
    return 3


def _local_ipv4s() -> list:
    """本机所有 IPv4（含 TUN），10 秒缓存。"""
    now = time.time()
    if _IP_CACHE["ips"] and now - _IP_CACHE["t"] < 10:
        return list(_IP_CACHE["ips"])
    out = []

    def add(ip):
        if ip and ip not in out:
            out.append(ip)

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    # 一个可用地址都没有（TUN 把默认路由抢走）→ 再问 ipconfig
    if not any(_ip_ok(ip) for ip in out):
        for ip in _ipconfig_ipv4s():
            add(ip)
    _IP_CACHE["t"], _IP_CACHE["ips"] = now, list(out)
    return out


def _advertise_ip() -> str:
    fixed = str((CFG or {}).get("advertise_ip") or "").strip()
    ips = _local_ipv4s()
    if fixed and fixed in ips:
        return fixed
    cands = [ip for ip in ips if _ip_ok(ip)]
    if not cands:
        cands = [ip for ip in ips if ip and not ip.startswith("127.")] or ["127.0.0.1"]
    # 同一优先级里保留 getaddrinfo 的顺序（默认网卡通常排前面）
    return sorted(cands, key=lambda ip: (_ip_rank(ip), ips.index(ip)))[0]


def lan_ip() -> str:
    """给手机用的地址：排除 TUN/APIPA，优先 192.168 > 10 > 172.16-31。

    config.json 里写 {"advertise_ip": "192.168.1.10"} 可强制指定。
    """
    return _advertise_ip()


def lan_ips() -> list:
    """本机所有 IPv4，通告地址排第一。

    两处用途：向导里列候选；_note_client() 排除「本机自己」的请求。
    所以这里**不能**过滤掉 198.18.0.1 —— 它也是本机地址。
    """
    ips = _local_ipv4s()
    adv = _advertise_ip()
    out = [adv] if adv else []
    for ip in ips:
        if ip not in out:
            out.append(ip)
    return out


# ---------------------------------------------------------------- 防火墙
#
# 1.0.4 的做法是「后台每 30 秒跑一轮 netsh」—— 那是火绒反复弹窗的唯一来源：
# 每轮 2~3 个 netsh 子进程，一天上千次。而规则是**按端口**持久化的，
# 建一次就一直有效，根本没有"每 30 秒确认一遍"的必要。
#
# 1.1.0 改成三句话：
#   ① 启动不探测，只读 config.json 里上次的结论；
#   ② 用户点「授权放行」才跑一次 netsh（一次 UAC、一次火绒，之后不再问）；
#   ③ 手机只要成功访问过一次，就等于防火墙通了 —— 这比 netsh 更可信，
#      而且零成本、零弹窗。见 Handler._note_client()。

FW_RULE = "DropToWin-%d" % PORT
FW_RULE_OLD = "iPhoneBridge-%d" % PORT   # 旧版本留下的名字，两个都要认
# 执行用的命令不加引号：要塞进 cmd /c 里，引号会把参数切断
FW_DELETE = "netsh advfirewall firewall delete rule name=" + FW_RULE
FW_ADD = ("netsh advfirewall firewall add rule name=%s dir=in action=allow "
          "protocol=TCP localport=%d profile=private,domain" % (FW_RULE, PORT))

# state: True=确认通（手机访问过 / 配置里记着）；False=确认不通；None=还没验证
_FW = {"state": None, "detail": "还没验证过（不影响使用）", "ts": 0.0,
       "how": "", "phone_ip": ""}
_FW_LOCK = threading.Lock()


def firewall_state(force: bool = False):
    """只读内存，毫秒返回。force 参数保留兼容，但**不会**触发任何探测。"""
    return _FW["state"]


def firewall_detail() -> str:
    """没验证 / 没放行时的具体原因，给界面显示用。"""
    return _FW["detail"]


def _cfg_save() -> bool:
    """把 CFG 写回 config.json。防火墙结论要落盘，重启后才不用再问一次。"""
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(CFG, f, ensure_ascii=False, indent=2)
        return True
    except Exception as exc:                       # noqa: BLE001
        boot_log("写 config.json 失败：%r" % (exc,))
        return False


def _fw_remember(ok: bool, how: str, detail: str = "") -> None:
    """记下结论：内存 + config.json。"""
    with _FW_LOCK:
        _FW["state"] = bool(ok)
        _FW["ts"] = time.time()
        _FW["how"] = how
        _FW["detail"] = detail or ("已放行（%s）" % how if ok else "没放行")
        CFG["fw"] = {"rule_ok": bool(ok), "checked_at": int(time.time()), "how": how}
        # phone_ip 故意不落盘：它只代表"这次运行有没有手机连过"，
        # 重启后应该重新等手机，而不是一直显示"已连"。
    _cfg_save()


def _fw_init() -> None:
    """启动时只读配置，**不碰 netsh**。"""
    fw = CFG.get("fw") or {}
    _FW["how"] = str(fw.get("how") or "")
    _FW["phone_ip"] = ""
    if fw.get("rule_ok"):
        _FW["state"] = True
        _FW["detail"] = "上次已确认放行；等手机连一次"
    else:
        _FW["state"] = None
        _FW["detail"] = "还没验证过；手机连不上时点「授权放行」"


# netsh 的输出是本地化文本，中英文两套字段名都得认 —— 换语言就换关键字，
# 硬编码中文是上一个版本的隐患（那版还依赖 PowerShell，直接崩了）。
_NETSH_KEYS = (
    ("rule_name", ("规则名称", "Rule Name")),
    ("enabled", ("已启用", "Enabled")),
    ("direction", ("方向", "Direction")),
    ("profiles", ("配置文件", "Profiles")),
    ("protocol", ("协议", "Protocol")),
    ("localport", ("本地端口", "LocalPort")),
    ("action", ("操作", "Action")),
)


def _split_kv(line: str):
    for sep in ("：", ":"):
        if sep in line:
            k, v = line.split(sep, 1)
            return k.strip(), v.strip()
    return None


def _parse_netsh_rules(text: str):
    """`netsh advfirewall firewall show rule ... verbose` → 每条规则一个 dict。

    同一个名字可能有多条（老版本每点一次放行就加一条，从不去重），全都要收。
    """
    rules, cur = [], {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("-"):
            continue
        kv = _split_kv(line)
        if not kv:
            continue
        k, v = kv
        for key, names in _NETSH_KEYS:
            if k in names:
                if key == "rule_name" and cur:
                    rules.append(cur)
                    cur = {}
                cur[key] = v
                break
    if cur:
        rules.append(cur)
    return rules


def _firewall_all_off():
    """三个配置档是不是全都关着。全关 = 不会有任何拦截，规则可有可无。

    注意 `show currentprofile` 会把专用和公用**都**列出来（实测），根本分不清
    哪个是当前网络，所以不能拿它判断"当前网络类型"。只有这个"是否全关"的问
    题能可靠回答：看 allprofiles 里每段的「状态」。
    """
    try:
        r = _spawn(["netsh", "advfirewall", "show", "allprofiles"], timeout=8)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    states = []
    for line in (r.stdout or b"").decode("mbcs", "replace").splitlines():
        # 这张表是空格对齐的，不是 "键: 值"
        parts = re.split(r"\s{2,}", line.strip())
        if len(parts) >= 2 and parts[0] in ("状态", "State"):
            states.append(parts[1].strip().lower())
    if not states:
        return None
    return all(s in ("禁用", "off", "否", "no", "false") for s in states)


def _rule_ok(rule):
    """这条规则算不算"放行 8899 的入站允许规则"。返回 (ok, 原因, 配置文件)。"""
    prof = str(rule.get("profiles", "")).strip()
    if str(rule.get("enabled", "")).strip().lower() not in ("是", "yes", "true", "启用"):
        return False, "没启用", prof
    if str(rule.get("direction", "")).strip().lower() not in ("入", "in", "inbound"):
        return False, "不是入站", prof
    if str(rule.get("action", "")).strip().lower() not in ("允许", "allow"):
        return False, "不是允许", prof
    ports = str(rule.get("localport", ""))
    if not (str(PORT) in ports or "任何" in ports or ports.strip().lower() == "any"):
        return False, "端口不是 8899", prof
    return True, "", prof


def _covers_all(prof: str) -> bool:
    p = prof.lower()
    if "任何" in prof or "any" in p:
        return True
    return all(k in prof for k in ("域", "专用", "公用"))


def _probe_firewall():
    """只看 netsh：规则在不在、是不是真的放行了 8899。"""
    rules, errs = [], []
    for name in (FW_RULE, FW_RULE_OLD):
        try:
            r = _spawn(["netsh", "advfirewall", "firewall", "show",
                        "rule", "name=" + name, "verbose"], timeout=8)
        except subprocess.TimeoutExpired:
            errs.append("netsh 超时")
            continue
        except Exception as exc:                   # noqa: BLE001
            errs.append("netsh 起不来：%r" % (exc,))
            continue
        if r.returncode == 0:
            rules.extend(_parse_netsh_rules((r.stdout or b"").decode("mbcs", "replace")))

    if errs and not rules:
        return None, "；".join(errs)[:160]

    usable, why_not = [], ""
    for rule in rules:
        ok, why, prof = _rule_ok(rule)
        if ok:
            usable.append(prof)
        elif not why_not:
            why_not = why

    if usable:
        if any(_covers_all(p) for p in usable):
            return True, "已放行 8899（域、专用、公用 都放行）"
        prof = usable[0] or "未知"
        return None, ("规则只覆盖「%s」，当前网络类型读不出来；"
                      "如果手机连不上，点「授权放行」加一条全放行的" % prof)

    if rules:
        return False, "有 %d 条规则但没生效：%s" % (len(rules), why_not or "不匹配")

    if _firewall_all_off() is True:
        return True, "Windows 防火墙整体是关的，不会被拦"

    return False, "没有 %s 放行规则，手机大概率连不上" % FW_RULE


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


MANUAL_STEPS = ("按 Win+X → 选「终端(管理员)」→ 粘贴命令回车 → 回到这里点右上角重试")


def _fwdrop_run():
    """删掉 8899 的防火墙规则，返回 (ok, detail)。

    D2 卸载专用：删规则必须管理员，所以非管理员时直接拉起 netsh.exe（一次 UAC）。
    用 netsh -f 脚本文件，两条命令一次执行，只弹一次授权。
    """
    script = os.path.join(tempfile.gettempdir(), "dtw_fwdrop.txt")
    try:
        with open(script, "w", encoding="mbcs", errors="replace", newline="") as f:
            for name in (FW_RULE, FW_RULE_OLD):
                f.write("advfirewall firewall delete rule name=%s\r\n" % name)
    except OSError as exc:                         # noqa: BLE001
        return False, "写临时脚本失败：%r" % (exc,)

    if _is_admin():
        try:
            r = _spawn(["netsh", "-f", script], timeout=25)
            return r.returncode == 0, "netsh rc=%d" % r.returncode
        except Exception as exc:                   # noqa: BLE001
            return False, "netsh 起不来：%r" % (exc,)

    try:
        rc = int(ctypes.windll.shell32.ShellExecuteW(
            None, "runas", "netsh.exe", '-f "%s"' % script, None, 0))
    except Exception as exc:                       # noqa: BLE001
        return False, "调不起管理员权限：%r" % (exc,)
    if rc == 1223:
        return False, "你取消了管理员授权，规则没删"
    if rc <= 32:
        return False, "提权被拒（%d）" % rc
    return True, "已提交删除（UAC 已通过）"


def do_fwdrop() -> int:
    """`--fwdrop`：只删防火墙规则，别的不动。给"彻底清理"工具调用。"""
    ok, detail = _fwdrop_run()
    boot_log("--fwdrop：%s（%s）" % ("成功" if ok else "失败", detail))
    return 0 if ok else 1


def do_cleanup_autostart() -> int:
    """`--cleanup-autostart`：卸载时删 HKCU Run + 旧版「启动」目录文件。

    不能并进 `--stop`：升级时也会调 `--stop`，那会把用户的自启顺手删掉。
    """
    ok = _run_key_set(False)
    _drop_legacy_autostart()
    boot_log("--cleanup-autostart：%s" % ("成功" if ok else "失败"))
    return 0 if ok else 1


def allow_firewall():
    """用户点了「授权放行」才走这里：一次提权、一条命令，不再反复探测。

    先删同名规则再建：netsh 的 add 不去重，点几次就攒几条。
    返回 (ok, detail, hint)。ok=True 只代表"命令提交成功"，
    真正的确认交给手机 —— 它一访问，_note_client() 就把状态记成已放行。
    """
    cmds = FW_DELETE + " & " + FW_ADD
    if _is_admin():
        try:
            r = _spawn(["cmd.exe", "/c", cmds], timeout=25)
            err = (r.stderr or b"").decode("mbcs", "replace").strip()
            if r.returncode != 0:
                return (False, "netsh 报错（%d）：%s" % (r.returncode, err[:110]),
                        MANUAL_STEPS)
        except subprocess.TimeoutExpired:
            return False, "netsh 卡住了（25 秒没返回）", MANUAL_STEPS
        except Exception as exc:                   # noqa: BLE001
            return False, "netsh 起不来：%r" % (exc,), MANUAL_STEPS
        _fw_remember(True, "user_allow", "已放行 8899（管理员命令执行成功）")
        return True, "已放行 8899", ""

    try:
        rc = int(ctypes.windll.shell32.ShellExecuteW(
            None, "runas", "cmd.exe", "/c " + cmds, None, 0))
    except Exception as exc:                       # noqa: BLE001
        return False, "调不起管理员权限：%r" % (exc,), MANUAL_STEPS
    if rc == 1223:
        return (False, "你取消了管理员授权（UAC 点了「否」），规则没建成",
                "再点一次「授权放行」，这次点「是」")
    if rc <= 32:
        return (False, "提权被拒（返回 %d），多半是安全软件拦了" % rc,
                MANUAL_STEPS)

    # 提权进程是异步的。这里**故意不去 netsh 复查** —— 复查又是一轮子进程，
    # 火绒会再问一次。状态先记成"待确认"，手机一连上就自动变绿。
    with _FW_LOCK:
        _FW["state"] = None
        _FW["detail"] = "已提交放行命令，等手机访问确认"
    return (True, "已提交放行命令，请用手机打开页面确认",
            "手机能打开就说明成功，状态会自动变成「已放行」")


# ---------------------------------------------------------------- 页面

PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="theme-color" content="#f6f7f9">
<title>随手传 · DropToWin</title>
<link rel="icon" href="/favicon.ico">
<style>
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  [hidden]{display:none !important}
  :root{
    --bg:#f6f7f9; --card:#ffffff; --line:#e6e8ec; --txt:#1c1e21;
    --sub:#8a8f98; --brand:#2f6bff; --ok:#18a058; --warn:#f0883e;
    --hdr:#3a4250; --hdrsub:#98a0ad; --sect:#6b7280;
  }
  @media (prefers-color-scheme:dark){
    :root{--bg:#111315;--card:#1a1d21;--line:#2a2f36;--txt:#eef0f3;--sub:#8d949e;--brand:#5b8cff;
      --hdr:#e8ebf0;--hdrsub:#8d949e;--sect:#a3a9b3;}
  }
  body{margin:0;background:var(--bg);color:var(--txt);
    font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",
      "Microsoft YaHei",sans-serif;
    padding:20px 16px calc(28px + env(safe-area-inset-bottom));
    -webkit-user-select:none;-moz-user-select:none;user-select:none;
    -webkit-touch-callout:none}
  /* 这些内容要能长按选中/复制：剪贴板文字、输入框、文件名 */
  .cliptext,textarea,input,.fname{-webkit-user-select:text;-moz-user-select:text;
    user-select:text;-webkit-touch-callout:default}
  .wrap{max-width:600px;margin:0 auto;width:100%}
  /* 顶栏规格与配置页完全一致：高 30px、下留 16px，切页时不会跳动 */
  .topbar{display:flex;align-items:center;justify-content:space-between;gap:12px;
    height:30px;margin:0 0 16px}
  .brand{display:inline-flex;align-items:center;
    font-size:13.5px;font-weight:600;color:var(--hdr);letter-spacing:.2px;
    line-height:1}
  /* 用 CSS 画点：中文下的「·」和英文下的「·」字体回退不同，字形会变 */
  .brand .sep{flex:0 0 auto;display:inline-block;width:4px;height:4px;
    border-radius:50%;background:var(--hdrsub);margin:0 7px}
  .brand .brand-en{font-weight:500;color:var(--hdrsub)}
  .langbtn{transition:transform .14s cubic-bezier(.3,.8,.4,1),box-shadow .14s;
    flex:0 0 auto;width:auto;height:30px;padding:0 14px;border-radius:15px;
    border:1px solid var(--line);background:var(--card);color:var(--brand);
    font-family:inherit;font-size:12.5px;font-weight:600;line-height:1;
    display:inline-flex;align-items:center;justify-content:center;
    min-width:56px;cursor:pointer;
    box-shadow:0 3px 8px -3px rgba(18,32,64,.18),0 1px 2px rgba(18,32,64,.05)}
  .langbtn:active{transform:scale(.94)}
  h1{font-size:20px;margin:0 0 4px;letter-spacing:-.02em;text-align:center}
  .hint{color:var(--sub);font-size:12.5px;margin-bottom:14px;text-align:center}
  .card{background:var(--card);border:1px solid var(--line);border-radius:16px;
    padding:15px;margin-bottom:12px}
  .sec-t{font-size:13px;font-weight:600;color:var(--sect);letter-spacing:.04em;
    margin:0 0 9px}
  .secnote{font-size:12px;color:var(--sub);margin:-3px 0 10px;line-height:1.55}
  textarea{width:100%;min-height:86px;border:1px solid var(--line);border-radius:12px;
    background:var(--bg);color:var(--txt);padding:12px 13px;font-size:16px;
    font-family:inherit;resize:vertical;outline:none}
  textarea:focus{border-color:var(--brand)}
  button{border:0;border-radius:12px;font-size:16px;font-weight:600;font-family:inherit;
    padding:13px;width:100%;cursor:pointer;
    transition:transform .14s cubic-bezier(.3,.8,.4,1),opacity .15s,
      box-shadow .14s cubic-bezier(.3,.8,.4,1);
    touch-action:manipulation;
    box-shadow:0 5px 14px -6px rgba(18,32,64,.28),0 1px 2px rgba(18,32,64,.06)}
  button:active{transform:scale(.96);
    box-shadow:0 2px 6px -3px rgba(18,32,64,.22),0 1px 1px rgba(18,32,64,.05)}
  button:disabled{opacity:.55}
  .primary{background:var(--brand);color:#fff;
    box-shadow:0 6px 16px -5px rgba(47,107,255,.55),0 1px 2px rgba(47,107,255,.22)}
  .primary:active{box-shadow:0 3px 8px -3px rgba(47,107,255,.45)}
  /* 与文件行的「下载」同一套：淡蓝底、品牌色文字、9px 圆角 */
  .ghost{background:rgba(47,107,255,.09);color:var(--brand);border:0;border-radius:9px;
    box-shadow:0 4px 12px -5px rgba(47,107,255,.45),0 1px 2px rgba(47,107,255,.10)}
  .ghost:active{box-shadow:0 2px 6px -3px rgba(47,107,255,.35)}
  .mt10{margin-top:10px}
  .pickbtn{width:100%;padding:16px 8px}
  .pickbtn .sub{display:block;font-size:11.5px;color:var(--brand);opacity:.72;
    font-weight:400;margin-top:3px;letter-spacing:0}
  .hotzone{outline:2px dashed var(--brand);outline-offset:6px;border-radius:16px}
  .cliptext{max-height:116px;overflow:auto;background:var(--bg);border:1px solid var(--line);
    border-radius:12px;padding:12px;font-size:14.5px;white-space:pre-wrap;
    word-break:break-word;-webkit-user-select:text;user-select:text}
  .cliptext.empty{color:var(--sub)}
  .clipimg{width:100%;max-height:58vh;object-fit:contain;border-radius:12px;
    display:block;border:1px solid var(--line);background:var(--bg);
    -webkit-touch-callout:default}
  .cliprow{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:10px}
  .cliprow button{padding:12px 8px;font-size:15px}
  .clipmeta{font-size:12px;color:var(--sub);margin-top:8px;display:none}
  .files{margin-top:12px;font-size:14px}
  .frow{display:flex;align-items:center;gap:10px;padding:9px 0;border-top:1px solid var(--line)}
  .frow:first-child{border-top:0}
  .fmeta{flex:1;min-width:0}
  .fname{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:14.5px}
  .fsize{font-size:12px;color:var(--sub)}
  .fdl{color:var(--brand);font-size:13.5px;font-weight:600;text-decoration:none;
    padding:6px 10px;border-radius:9px;background:rgba(47,107,255,.09);flex-shrink:0;
    transition:transform .14s cubic-bezier(.3,.8,.4,1);touch-action:manipulation;
    box-shadow:0 3px 9px -4px rgba(47,107,255,.5),0 1px 2px rgba(47,107,255,.10);
    -webkit-user-select:none;-moz-user-select:none;user-select:none;
    -webkit-touch-callout:none}
  .fdl:active{transform:scale(.92);box-shadow:0 1px 4px -2px rgba(47,107,255,.4)}
  .empty{color:var(--sub);font-size:13.5px;padding:8px 0}
  .ghead{display:flex;align-items:baseline;justify-content:space-between;
    font-size:12px;color:var(--sub);letter-spacing:.03em;
    padding:14px 0 2px;margin-top:4px}
  .ghead:first-child{padding-top:4px}
  .gname{font-weight:600}
  .gcount{font-size:11.5px;opacity:.8}
  .gwrap{display:block}
  .gwrap + .gwrap .frow:first-child{border-top:1px solid var(--line)}
  .scrollhint{position:fixed;left:0;right:0;bottom:0;z-index:60;pointer-events:none;
    padding:26px 0 14px;text-align:center;font-size:12px;color:var(--sub);
    background:linear-gradient(to top,var(--bg) 42%,rgba(0,0,0,0));
    opacity:0;transition:opacity .35s;-webkit-user-select:none;user-select:none}
  .scrollhint.show{opacity:1}
  .scrollhint span{display:inline-block;padding:5px 14px;border-radius:99px;
    background:var(--card);border:1px solid var(--line);
    box-shadow:0 4px 14px rgba(18,32,64,.12),0 1px 3px rgba(18,32,64,.08)}
  .toast{position:fixed;left:50%;bottom:34px;transform:translate(-50%,20px);
    background:#1c1e21;color:#fff;padding:11px 20px;border-radius:99px;font-size:14px;
    opacity:0;pointer-events:none;transition:.25s;z-index:99;max-width:86vw;text-align:center}
  .toast.show{opacity:1;transform:translate(-50%,0)}
  .toast.err{background:#d03050}
  .url{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;
    color:var(--sub);word-break:break-all}
  /* 深色模式下 9% 的蓝几乎看不见，按钮和「下载」一起提到 18% */
  @media (prefers-color-scheme:dark){
    .ghost,.fdl{background:rgba(91,140,255,.18)}
    button,.fdl,.langbtn{box-shadow:0 6px 16px -8px rgba(0,0,0,.9)}
    .primary{box-shadow:0 6px 18px -6px rgba(91,140,255,.5)}
    .ghost,.fdl{box-shadow:0 4px 12px -6px rgba(0,0,0,.85)}
  }
</style>
</head>
<body>
<div class="wrap">

<div class="topbar">
  <span class="brand">随手传<span class="sep"></span><span class="brand-en">DropToWin</span></span>
  <button type="button" class="langbtn" id="langBtn" onclick="toggleLang()">EN</button>
</div>

<h1 data-i18n="ptitle">局域网互传</h1>
<div class="hint" data-i18n="hint">文本直进电脑剪贴板，文件直落共享文件夹</div>

<div class="card">
  <p class="sec-t" data-i18n="clipT">电脑剪贴板</p>
  <p class="secnote" data-i18n="clipNote">电脑复制的内容会显示在这里，图片可长按保存，文件可点下载。</p>
  <div class="cliptext empty" id="clipText">读取中…</div>
  <img id="clipImg" class="clipimg" hidden alt="电脑剪贴板图片">
  <div class="files" id="clipFiles" hidden></div>
  <div class="clipmeta" id="clipMeta"></div>
  <div class="cliprow">
    <button class="ghost" id="copyBtn">复制到手机</button>
    <button class="ghost" id="clipRefresh" data-i18n="refresh">刷新</button>
  </div>
</div>

<div class="card">
  <p class="sec-t" data-i18n="txtT">文本 / 剪贴板</p>
  <textarea id="txt" placeholder="粘贴或输入要发到电脑的文字…"></textarea>
  <button class="primary mt10" id="send">写入电脑剪贴板</button>
</div>

<div class="card">
  <p class="sec-t" data-i18n="uploadT">发送图片 / 文件</p>
  <button class="ghost pickbtn" id="btnPick"><span data-i18n="btnPick">选择照片或文件</span><span class="sub" data-i18n="btnPickSub">可多选</span></button>
  <input type="file" id="pickAny" multiple hidden>
  <div class="files" id="upl"></div>
</div>

<div class="card">
  <p class="sec-t" data-i18n="filesT">共享文件夹</p>
  <div class="files" id="list"><div class="empty">加载中…</div></div>
  <button class="ghost mt10" id="reload" data-i18n="reload">刷新列表</button>
</div>

</div>

<div class="scrollhint" id="scrollHint"><span data-i18n="scrollHint">上滑查看更多</span></div>
<div class="toast" id="toast"></div>

<script>
var $ = function(s){ return document.querySelector(s); };
document.addEventListener("touchstart", function(){}, {passive:true});

var T = {
  ptitle:      {zh: "局域网互传", en: "LAN transfer"},
  hint:        {zh: "文本直进电脑剪贴板，文件直落共享文件夹", en: "Text goes straight to the PC clipboard, files land in the shared folder"},
  clipT:       {zh: "电脑剪贴板", en: "PC clipboard"},
  clipNote:    {zh: "电脑复制的内容会显示在这里，图片可长按保存，文件可点下载。", en: "Anything you copy on the PC shows up here \u2014 long-press images, download files."},
  refresh:     {zh: "刷新", en: "Refresh"},
  txtT:        {zh: "文本 / 剪贴板", en: "Text / clipboard"},
  ph:          {zh: "粘贴或输入要发到电脑的文字…", en: "Paste or type text to send to the PC…"},
  send:        {zh: "写入电脑剪贴板", en: "Write to PC clipboard"},
  sending:     {zh: "发送中…", en: "Sending…"},
  uploadT:     {zh: "发送图片 / 文件", en: "Send photos / files"},
  btnPick:     {zh: "选择照片或文件", en: "Choose photos or files"},
  btnPickSub:  {zh: "可多选", en: "multi-select"},
  filesT:      {zh: "共享文件夹", en: "Shared folders"},
  reload:      {zh: "刷新列表", en: "Refresh list"},
  loading:     {zh: "加载中…", en: "Loading…"},
  reading:     {zh: "读取中…", en: "Reading…"},
  clipAlt:     {zh: "电脑剪贴板图片", en: "Image from the PC clipboard"},

  clipEmpty:   {zh: "剪贴板是空的", en: "The clipboard is empty"},
  truncated:   {zh: "内容较长，仅显示前 2 万字", en: "Long content — showing the first 20,000 characters"},
  folder:      {zh: "文件夹", en: "Folder"},
  tooBig:      {zh: "较大，建议改用 LocalSend", en: "Large — LocalSend may be a better fit"},
  download:    {zh: "下载", en: "Download"},
  copyToPhone: {zh: "复制到手机", en: "Copy to phone"},
  copyName:    {zh: "复制文件名", en: "Copy file name"},
  copyText:    {zh: "复制文本", en: "Copy text"},
  longPress:   {zh: "长按图片 → 存储到照片", en: "long-press the image → Save to Photos"},

  toastCopied:  {zh: "已复制到手机剪贴板", en: "Copied to the phone clipboard"},
  toastCopyErr: {zh: "复制失败，请长按文字手动选择", en: "Copy failed — long-press to select manually"},
  toastRefresh: {zh: "已读取电脑剪贴板", en: "Clipboard refreshed"},
  toastEmpty:   {zh: "电脑剪贴板是空的", en: "The PC clipboard is empty"},
  toastNeed:    {zh: "先粘点东西吧", en: "Paste something first"},
  toastSent:    {zh: "✓ 已写入电脑剪贴板", en: "✓ Written to the PC clipboard"},
  toastFail:    {zh: "失败：", en: "Failed: "},
  uploading:    {zh: "上传中…", en: "Uploading…"},
  saved:        {zh: "✓ 已保存", en: "✓ Saved"},
  toastDone:    {zh: "传输完成", en: "Transfer complete"},
  emptyFolders: {zh: "文件夹是空的", en: "These folders are empty"},
  readFail:     {zh: "读取失败", en: "Could not read the folder"},
  scrollHint:   {zh: "上滑查看更多", en: "Swipe up for more"},

  fInbox:  {zh: "收件箱", en: "Inbox"},
  fText:   {zh: "文本", en: "Text clips"}
};

var LANG = "zh";

// 手机自己就在这个页面上，再给二维码没意义
if (/iPhone|iPad|iPod|Android/i.test(navigator.userAgent)) {
  var qbox = document.getElementById("readyqr");
  if (qbox) qbox.style.display = "none";
}

function t(k){
  var o = T[k];
  if (!o) return k;
  return o[LANG] || o.zh;
}

function applyLang(lang, persist){
  LANG = (lang === "en") ? "en" : "zh";
  document.documentElement.lang = (LANG === "en") ? "en" : "zh-CN";
  document.querySelectorAll("[data-i18n]").forEach(function(el){
    el.textContent = t(el.getAttribute("data-i18n"));
  });
  var b = document.getElementById("langBtn");
  if (b) {
    b.textContent = (LANG === "en") ? "中文" : "EN";
    b.setAttribute("aria-label", (LANG === "en") ? "Switch to Chinese" : "Switch to English");
  }
  var tx = document.getElementById("txt");
  if (tx) tx.placeholder = t("ph");
  var sb = document.getElementById("send");
  if (sb && !sb.disabled) sb.textContent = t("send");
  var im = document.getElementById("clipImg");
  if (im) im.alt = t("clipAlt");
  if (persist) {
    try { localStorage.setItem("dtw_lang", LANG); } catch(e) {}
  }
  if (typeof pollClip === "function") pollClip(true);
  if (typeof loadList === "function") loadList();
}

function toggleLang(){
  applyLang(LANG === "en" ? "zh" : "en", true);
}

function detectLang(){
  var q = "";
  try { q = new URLSearchParams(location.search).get("lang") || ""; } catch(e) {}
  if (q) return q.indexOf("en") === 0 ? "en" : "zh";
  try {
    var s = localStorage.getItem("dtw_lang");
    if (s) return s === "en" ? "en" : "zh";
  } catch(e) {}
  var n = (navigator.language || navigator.userLanguage || "zh").toLowerCase();
  return n.indexOf("zh") === 0 ? "zh" : "en";
}

var tTimer;
function toast(msg, err){
  var t0 = document.getElementById("toast");
  t0.textContent = msg;
  t0.className = "toast show" + (err ? " err" : "");
  clearTimeout(tTimer);
  tTimer = setTimeout(function(){ t0.className = "toast"; }, 2400);
}

var clipText = "", clipSeq = -1, clipTimer = null;

function copyToPhone(txt){
  var ta = document.createElement("textarea");
  ta.value = txt;
  ta.setAttribute("readonly", "");
  ta.style.cssText = "position:fixed;top:0;left:0;opacity:0;pointer-events:none";
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  ta.setSelectionRange(0, 999999);
  var ok = false;
  try { ok = document.execCommand("copy"); } catch(e){}
  document.body.removeChild(ta);
  if (ok) toast(t("toastCopied"));
  else toast(t("toastCopyErr"), true);
}

async function pollClip(force){
  try{
    var r = await fetch("/api/clipboard", {cache:"no-store"});
    var d = await r.json();
    if (!force && d.seq === clipSeq) return;
    clipSeq = d.seq;
    clipText = d.has_text ? d.text : "";

    var tEl = document.getElementById("clipText"),
        im = document.getElementById("clipImg"),
        meta = document.getElementById("clipMeta"),
        btn = document.getElementById("copyBtn"),
        fl = document.getElementById("clipFiles");
    var LIMIT = 100 * 1024 * 1024;

    if (d.files && d.files.length){
      fl.hidden = false;
      fl.innerHTML = d.files.map(function(f, i){
        var sub;
        if (f.is_dir) sub = t("folder");
        else if (f.bytes > LIMIT) sub = f.size + " · " + t("tooBig");
        else sub = f.size;
        var act = f.is_dir
          ? '<span class="fdl" style="opacity:.4">—</span>'
          : '<a class="fdl" href="/clip/file?i=' + i + '&s=' + d.seq + '">' + t("download") + "</a>";
        return '<div class="frow"><div class="fmeta">' +
          '<div class="fname">' + escapeHtml(f.name) + "</div>" +
          '<div class="fsize">' + sub + "</div>" +
          "</div>" + act + "</div>";
      }).join("");
      im.hidden = true;
      im.removeAttribute("src");
      tEl.hidden = true;
      meta.style.display = "none";
      btn.hidden = false;
      btn.textContent = d.has_text ? t("copyName") : t("copyToPhone");
    } else if (d.has_image){
      fl.hidden = true;
      fl.innerHTML = "";
      im.hidden = false;
      im.src = "/clip/img.png?v=" + d.seq;
      tEl.hidden = true;
      meta.style.display = "block";
      meta.textContent = d.image_size + " · " + d.image_kb + " KB · " + t("longPress");
      // 网页没法把图片写进相册（iOS 只有长按的「存储到照片」），所以纯图片时不摆按钮，
      // 免得点一下又弹一句"请长按"，多一层没用的动作。有文字时按钮还是"复制文本"。
      btn.hidden = !d.has_text;
      if (d.has_text) btn.textContent = t("copyText");
    } else {
      fl.hidden = true;
      fl.innerHTML = "";
      im.hidden = true;
      im.removeAttribute("src");
      tEl.hidden = false;
      meta.style.display = d.truncated ? "block" : "none";
      if (d.truncated) meta.textContent = t("truncated");
      tEl.textContent = d.has_text ? d.text : t("clipEmpty");
      tEl.className = d.has_text ? "cliptext" : "cliptext empty";
      btn.hidden = false;
      btn.textContent = t("copyToPhone");
    }
  }catch(e){}
}

function startPoll(){
  if (clipTimer) return;
  clipTimer = setInterval(function(){ pollClip(false); }, 2000);
}
function stopPoll(){
  clearInterval(clipTimer);
  clipTimer = null;
}

document.getElementById("clipRefresh").onclick = function(){
  pollClip(true); toast(t("toastRefresh"));
};
document.getElementById("copyBtn").onclick = function(){
  if (clipText){
    copyToPhone(clipText);
  } else {
    toast(t("toastEmpty"), true);
  }
};
document.addEventListener("visibilitychange", function(){
  if (document.hidden) stopPoll();
  else { pollClip(true); startPoll(); }
});

document.getElementById("send").onclick = async function(){
  var text = document.getElementById("txt").value;
  if (!text.trim()) return toast(t("toastNeed"), true);
  var btn = document.getElementById("send");
  btn.disabled = true; btn.textContent = t("sending");
  try{
    var r = await fetch("/api/text", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text: text})
    });
    if (!r.ok) throw new Error(await r.text());
    toast(t("toastSent"));
    document.getElementById("txt").value = "";
  }catch(e){
    toast(t("toastFail") + e.message, true);
  }finally{
    btn.disabled = false; btn.textContent = t("send");
  }
};

var pAny = document.getElementById("pickAny");
document.getElementById("btnPick").onclick = function(){ pAny.click(); };
pAny.onchange = function(){ upload([].slice.call(pAny.files)); pAny.value = ""; };

document.addEventListener("dragover", function(e){
  e.preventDefault(); document.body.classList.add("hotzone");
});
document.addEventListener("dragleave", function(e){
  if (e.relatedTarget === null) document.body.classList.remove("hotzone");
});
document.addEventListener("drop", function(e){
  e.preventDefault(); document.body.classList.remove("hotzone");
  if (e.dataTransfer.files.length) upload([].slice.call(e.dataTransfer.files));
});

async function upload(files){
  if (!files.length) return;
  var box = document.getElementById("upl");
  for (var i = 0; i < files.length; i++){
    var f = files[i];
    var row = document.createElement("div");
    row.className = "frow";
    row.innerHTML = '<div class="fmeta"><div class="fname">' + escapeHtml(f.name) +
      '</div><div class="fsize">' + t("uploading") + "</div></div>";
    box.prepend(row);
    var sizeEl = row.querySelector(".fsize");
    try{
      var r = await fetch("/api/file?name=" + encodeURIComponent(f.name), {
        method: "POST",
        headers: {"Content-Type": "application/octet-stream"},
        body: f
      });
      if (!r.ok) throw new Error(await r.text());
      sizeEl.textContent = t("saved");
      sizeEl.style.color = "var(--ok)";
    }catch(e){
      sizeEl.textContent = "✗ " + e.message;
      sizeEl.style.color = "var(--warn)";
    }
  }
  toast(t("toastDone"));
  loadList();
}

function escapeHtml(s){
  return s.replace(/[&<>"']/g, function(c){
    return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];
  });
}

function folderLabel(name){
  if (name === "收件箱") return t("fInbox");
  if (name === "文本")   return t("fText");
  return name;
}

async function loadList(){
  var box = document.getElementById("list");
  try{
    var r = await fetch("/api/list");
    var data = await r.json();
    var groups = data.folders || [];
    var total = groups.reduce(function(n, g){ return n + g.files.length; }, 0);
    if (!total){
      box.innerHTML = '<div class="empty">' + t("emptyFolders") + "</div>";
      return;
    }
    box.innerHTML = groups.map(function(g){
      if (!g.files.length) return "";
      var rows = g.files.map(function(f){
        return '<div class="frow">' +
          '<div class="fmeta"><div class="fname">' + escapeHtml(f.name) + "</div>" +
          '<div class="fsize">' + f.size + " · " + f.time + "</div></div>" +
          '<a class="fdl" href="/download?path=' + encodeURIComponent(f.path) + '">' +
          t("download") + "</a></div>";
      }).join("");
      return '<div class="gwrap"><div class="ghead"><span class="gname">' +
        folderLabel(g.name) + '</span><span class="gcount">' + g.files.length +
        "</span></div>" + rows + "</div>";
    }).join("");
  }catch(e){
    box.innerHTML = '<div class="empty">' + t("readFail") + "</div>";
  }
  updateScrollHint();
}

function updateScrollHint(){
  var el = document.getElementById("scrollHint");
  if (!el) return;
  var doc = document.documentElement;
  var more = doc.scrollHeight - window.innerHeight;
  var y = window.pageYOffset || doc.scrollTop || 0;
  if (more > 80 && y < 40) el.classList.add("show");
  else el.classList.remove("show");
}
window.addEventListener("scroll", updateScrollHint, {passive:true});
window.addEventListener("resize", updateScrollHint);

document.getElementById("reload").onclick = loadList;

applyLang(detectLang(), false);
startPoll();
setTimeout(updateScrollHint, 500);
setTimeout(updateScrollHint, 1600);
</script>
</body>
</html>
"""
SETUP_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>安装完成 · 随手传 · DropToWin</title>
<link rel="icon" href="/favicon.ico">
<style>
  :root{--bg:#f6f7f9;--card:#fff;--line:#e6e8ec;--txt:#1a1c20;--sub:#777d87;--brand:#2f6bff}
  *{box-sizing:border-box;min-width:0;max-width:100%}
  html,body{max-width:100%;overflow-x:hidden;width:100%}
  [hidden]{display:none !important}
  body{margin:0;padding:20px 16px 60px;background:var(--bg);color:var(--txt);
    font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;
    overflow-wrap:break-word;word-break:break-word;
    -webkit-user-select:none;-moz-user-select:none;user-select:none;
    -webkit-touch-callout:none}
  .wrap{max-width:600px;margin:0 auto;width:100%}
  /* 顶栏规格与主页完全一致：高 30px、下留 16px，切页时不会跳动 */
  .topbar{display:flex;align-items:center;justify-content:space-between;gap:12px;
    height:30px;margin:0 0 16px}
  .brand{display:inline-flex;align-items:center;
    font-size:13.5px;font-weight:600;color:#3a4250;letter-spacing:.2px;line-height:1}
  /* 用 CSS 画点：中文下的「·」和英文下的「·」字体回退不同，字形会变 */
  .brand .sep{flex:0 0 auto;display:inline-block;width:4px;height:4px;
    border-radius:50%;background:#98a0ad;margin:0 7px}
  .brand .brand-en{font-weight:500;color:#98a0ad}
  .langbtn{transition:transform .14s cubic-bezier(.3,.8,.4,1);
    flex:0 0 auto;height:30px;padding:0 14px;border-radius:15px;
    border:1px solid #dfe4ec;background:#fff;color:#2f6bff;
    font-family:inherit;font-size:12.5px;font-weight:600;line-height:1;
    display:inline-flex;align-items:center;justify-content:center;
    min-width:56px;cursor:pointer;-webkit-tap-highlight-color:transparent;
    box-shadow:0 3px 8px -3px rgba(18,32,64,.18),0 1px 2px rgba(18,32,64,.05)}
  .langbtn:active{background:#eef3ff;transform:scale(.94)}
  .ok{text-align:center;margin-bottom:26px}
  .ok .dot{display:inline-block;width:46px;height:46px;border-radius:50%;
    background:#e8f7ee;color:#1a9c50;font-size:26px;line-height:46px}
  h1{font-size:21px;margin:14px 0 6px}
  .sub{color:var(--sub);font-size:14px;margin:0}
  .card{background:var(--card);border:1px solid var(--line);border-radius:16px;
    padding:20px;margin-bottom:14px;width:100%;max-width:100%;overflow:hidden}
  .sec{font-size:12.5px;color:var(--sub);margin:0 0 12px;letter-spacing:.4px}
  .url{font:600 15px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace;
    white-space:nowrap;overflow-x:auto;width:100%;max-width:100%;
    letter-spacing:-.2px;-webkit-overflow-scrolling:touch}
  .ipbox{font:700 19px/1.3 ui-monospace,Menlo,monospace;color:var(--brand);
    background:#eef3ff;border:1px solid #d6e0f5;border-radius:12px;
    padding:14px;text-align:center;letter-spacing:.5px}
  .wide{width:100%;margin-top:10px;display:block}
  .example{font:12.5px/1.75 ui-monospace,Menlo,monospace;color:#555;
    margin:0;word-break:break-all;background:#f6f7f9;
    padding:11px 12px;border-radius:9px}
  .example mark{background:#ffe9a8;color:#7a5300;padding:1px 4px;
    border-radius:4px;font-weight:700}
  .exhint{font-size:12px;color:var(--sub);margin:9px 0 0;line-height:1.5}
  .btnrow{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:14px}
  button{border:0;border-radius:12px;padding:13px 10px;font-size:15px;cursor:pointer;
    font-family:inherit;touch-action:manipulation;
    transition:transform .14s cubic-bezier(.3,.8,.4,1),background .14s,
      box-shadow .14s cubic-bezier(.3,.8,.4,1);
    box-shadow:0 5px 14px -6px rgba(18,32,64,.28),0 1px 2px rgba(18,32,64,.06)}
  button:active{transform:scale(.96);
    box-shadow:0 2px 6px -3px rgba(18,32,64,.22),0 1px 1px rgba(18,32,64,.05)}
  .primary{background:var(--brand);color:#fff;
    box-shadow:0 6px 16px -5px rgba(47,107,255,.55),0 1px 2px rgba(47,107,255,.22)}
  .primary:active{box-shadow:0 3px 8px -3px rgba(47,107,255,.45)}
  .ghost{background:rgba(47,107,255,.09);color:var(--brand);border-radius:9px;
    box-shadow:0 4px 12px -5px rgba(47,107,255,.45),0 1px 2px rgba(47,107,255,.10)}
  .ghost:active{box-shadow:0 2px 6px -3px rgba(47,107,255,.35)}
  ol{margin:0;padding-left:19px}
  li{margin-bottom:13px;font-size:14.5px}
  li b{display:block;margin-bottom:2px;font-size:15px}
  .tip{background:#fff8e6;border:1px solid #f5e2b0;border-radius:12px;
    padding:13px 15px;font-size:13.5px;color:#8a6310;line-height:1.6}
  code{background:#eef1f6;padding:1.5px 5px;border-radius:5px;
    font:13px/1 ui-monospace,Menlo,monospace}
  .linkbtn{display:flex;align-items:center;gap:12px;padding:15px 16px;
    border-radius:14px;background:#fff;border:1.5px solid #d6e0f5;
    box-shadow:0 6px 16px -7px rgba(47,107,255,.45),0 2px 5px rgba(47,107,255,.06);
    text-decoration:none;margin-bottom:10px;
    transition:transform .12s ease,background .12s ease,box-shadow .12s ease}
  .linkbtn:last-of-type{margin-bottom:0}
  .linkbtn:active{transform:scale(.97);background:#f4f7ff}
  .linkbtn .num{flex:0 0 26px;width:26px;height:26px;border-radius:50%;
    background:var(--brand);color:#fff;font-size:13.5px;font-weight:600;
    display:flex;align-items:center;justify-content:center}
  .linkbtn .body{flex:1;min-width:0}
  .linkbtn .name{display:block;font-size:15px;font-weight:600;color:var(--txt)}
  .linkbtn .desc{display:block;font-size:12.5px;color:var(--sub);margin-top:2px}
  .linkbtn .go{flex:0 0 auto;font-size:14.5px;font-weight:600;color:#fff;
    background:var(--brand);border-radius:9px;padding:8px 16px;
    white-space:nowrap;line-height:1.25;
    box-shadow:0 2px 6px rgba(47,107,255,.25)}
  .muted{color:var(--sub);font-size:13.5px;margin:0}
  .hintline{font-size:12.5px;color:var(--sub);margin:12px 0 0;line-height:1.6}
  .hl{font-style:normal;color:#1a4fd6;background:#eef3ff;padding:1px 5px;
    border-radius:4px;font-weight:500}
  .hintline .shico{width:15px;height:15px;vertical-align:-2px;margin:0 2px}
  .hintsub{display:inline-block;margin-left:6px;font-size:11.5px;color:var(--sub);
    opacity:.85;background:rgba(120,130,150,.1);padding:1px 6px;border-radius:5px}
  .tag{display:inline-block;font-size:11px;font-weight:700;letter-spacing:.6px;
    padding:3px 9px;border-radius:6px;background:#e8efff;color:#2f6bff;
    margin-bottom:9px}
  .tag.green{background:#e4f7eb;color:#159a4d}
  .tagrow{display:flex;align-items:center;gap:8px;margin-bottom:9px}
  .tagrow .tag{margin-bottom:0}
  .taghint{font-size:11.5px;color:#8a93a2;letter-spacing:.2px}
  .ctitle{font-size:17.5px;font-weight:600;margin:0 0 7px;color:var(--txt)}
  .cdesc{font-size:13px;color:var(--sub);margin:0 0 16px;line-height:1.65}
  .steplabel{font-size:12.5px;font-weight:600;color:#4a5262;margin:18px 0 10px;
    letter-spacing:.2px}
  .subhint{font-size:12.5px;color:var(--sub);margin:-5px 0 12px;line-height:1.6}
  .guide{margin-top:12px;padding:14px 15px;background:#f7f9fc;
    border:1px solid #e4e9f2;border-radius:12px}
  .guide h4{font-size:13px;font-weight:600;color:#3a4250;margin:0 0 9px;
    line-height:1.5}
  .guide .opt{font-size:10.5px;font-weight:600;color:#8e96a3;background:#eceff4;
    padding:1.5px 6px;border-radius:4px;margin-left:5px;vertical-align:1px}
  .guide .must{font-size:10.5px;font-weight:600;color:#c25b00;background:#fff0dd;
    padding:1.5px 6px;border-radius:4px;margin-left:5px;vertical-align:1px}
  .guide .row{font-size:13px;color:#4c5460;line-height:1.85;margin:0}
  .guide .row em{font-style:normal;color:#1a4fd6;background:#eef3ff;
    padding:1px 5px;border-radius:4px;font-weight:500}
  .guide .arrow{color:#b8c0cc;margin:0 3px;font-size:12px}
  .guide .note{font-size:12px;color:#8e96a3;margin:7px 0 0;line-height:1.6}
  .guide .plus{display:inline-block;width:15px;height:15px;line-height:15px;
    text-align:center;background:#34c759;color:#fff;border-radius:4px;
    font-weight:700;font-size:12px;vertical-align:-1px;margin:0 1px}
  .celebrate{margin-top:20px;padding:28px 20px 26px;border-radius:16px;
    background:linear-gradient(135deg,#eef4ff 0%,#f5f0ff 100%);
    border:1px solid #dde5f7;text-align:center;
    -webkit-user-select:none;-moz-user-select:none;user-select:none;
    -webkit-touch-callout:none;-webkit-tap-highlight-color:transparent;
    cursor:default}
  .celebrate .em{display:inline-block;font-size:40px;line-height:1;margin-bottom:12px;
    cursor:pointer;-webkit-tap-highlight-color:transparent;
    transition:transform .18s cubic-bezier(.34,1.56,.64,1)}
  .celebrate .em:active{transform:scale(1.28)}
  .celebrate h3{font-size:17.5px;font-weight:600;margin:0 0 7px;color:#242b39}
  .celebrate p{font-size:13.5px;color:#6b7484;margin:0;line-height:1.6}
  .guide .shico{vertical-align:-3px;margin:0 3px}
  /* 上滑提示：与主页用的是同一份规则，改这里记得同步改主页那份。
     文字颜色取 #8a8f98 而不是 var(--sub) —— 主页 --sub 就是它，
     配置页的 --sub 略深(#777d87)，用变量会让两处看起来不一样。 */
  .scrollhint{position:fixed;left:0;right:0;bottom:0;z-index:60;pointer-events:none;
    padding:26px 0 14px;text-align:center;font-size:12px;color:#8a8f98;
    background:linear-gradient(to top,var(--bg) 42%,rgba(0,0,0,0));
    opacity:0;transition:opacity .35s;-webkit-user-select:none;user-select:none}
  .scrollhint.show{opacity:1}
  .scrollhint span{display:inline-block;padding:5px 14px;border-radius:99px;
    background:var(--card);border:1px solid var(--line);
    box-shadow:0 4px 14px rgba(18,32,64,.12),0 1px 3px rgba(18,32,64,.08)}
</style>
</head>
<body>
<div class="wrap">

  <div class="topbar">
    <span class="brand">随手传<span class="sep"></span><span class="brand-en">DropToWin</span></span>
    <button type="button" class="langbtn" id="langBtn" onclick="toggleLang()">EN</button>
  </div>

  <div class="ok">
    <span class="dot">&#10003;</span>
    <h1 data-i18n="h1">电脑端已就绪</h1>
    <p class="sub" data-i18n="sub">手机连上同一个 Wi-Fi 后有两种传法<br>方式一打开就能用，方式二设置一次更顺手</p>
  </div>

  <div class="card">
    <div class="tagrow">
      <span class="tag" data-i18n="tag1">方式一</span>
      <span class="taghint" data-i18n="tag1hint">打开就能用</span>
    </div>
    <h2 class="ctitle" data-i18n="t1">网页传文件</h2>
    <p class="cdesc" data-i18n="d1">打开网页就能用，不用装任何东西。适合临时传个文件、看看电脑剪贴板。</p>
    <div class="url" id="addr">http://{{IP}}:{{PORT}}</div>
    <div class="btnrow">
      <button class="primary" onclick="location.href='/'"><span data-i18n="open">打开网页</span></button>
      <button class="ghost" onclick="doCopy('addr')"><span data-i18n="copyaddr">复制地址</span></button>
    </div>
    <p class="hintline"><span data-i18n="w1a">① 用<b>相机</b>扫码，或在浏览器里输入上面的地址</span></p>
    <p class="hintline"><span data-i18n="w1w">② 用<b>微信</b>扫的？先点右上角 <b>…</b> → <b>在浏览器打开</b></span><span class="hintsub" data-i18n="w1ws">微信里加不了主屏幕</span></p>
    <p class="hintline"><span data-i18n="w1open">③ 点上面的<b>打开网页</b>，进到传文件页面</span></p>
    <p class="hintline"><span data-i18n="w1b">④ 在 Safari 里点底部这个</span><svg class="shico" viewBox="0 0 24 24" aria-hidden="true"><path d="M9.5 9.6 H6.7 A1.7 1.7 0 0 0 5 11.3 V18.9 A1.7 1.7 0 0 0 6.7 20.6 H17.3 A1.7 1.7 0 0 0 19 18.9 V11.3 A1.7 1.7 0 0 0 17.3 9.6 H14.5" fill="none" stroke="#0a84ff" stroke-width="1.9" stroke-linecap="round"/><path d="M12 3.2 V14.6" stroke="#0a84ff" stroke-width="1.9" stroke-linecap="round"/><path d="M8.7 6.4 L12 3.1 L15.3 6.4" fill="none" stroke="#0a84ff" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg></p>
    <p class="hintline" data-i18n="w1c">⑤ 选<span class="hl">添加到主屏幕</span>，以后像个 App 一样用</p>
  </div>

  <div class="card">
    <div class="tagrow">
      <span class="tag green" data-i18n="tag2">方式二</span>
      <span class="taghint" data-i18n="tag2hint">进阶 · 设置一次，之后更顺手</span>
    </div>
    <h2 class="ctitle" data-i18n="t2">快捷指令</h2>
    <p class="cdesc" data-i18n="d2">装一次，以后从微信、相册直接分享过来，或者一键同步剪贴板。适合天天用。</p>

    <p class="steplabel" data-i18n="s1">① 添加这两个快捷指令</p>
    <p class="subhint" data-i18n="s1hint">点「添加」会跳到 iCloud 页面，再点「添加快捷指令」。</p>
    {{SHORTCUTS}}

    <p class="steplabel" data-i18n="s2">② 把里面的 IP 换成这台电脑的</p>
    <div class="ipbox" id="ipv">{{IP}}</div>
    <button class="primary wide" onclick="doCopy('ipv')"><span data-i18n="copyip">复制 IP</span></button>
    <p class="example">http://<mark>{{IP}}</mark>:{{PORT}}/api/&hellip;</p>
    <p class="exhint" data-i18n="s2hint">只换黄色那段，<code>http://</code> 和 <code>/api/&hellip;</code> 保持原样。两个快捷指令各改一次。</p>

    <div class="guide">
      <h4><span data-i18n="g3t">③ 让「发到电脑」出现在分享菜单</span><span class="must" data-i18n="must">不做这步找不到</span></h4>
      <p class="row" data-i18n="g3r1">回到快捷指令<em>首页</em>，长按刚装好的<em>发到电脑</em></p>
      <p class="row" data-i18n="g3r2">点<em>详细信息</em><span class="arrow">&rarr;</span>打开<em>在共享表单中显示</em><span class="arrow">&rarr;</span>点<em>完成</em></p>
      <p class="note" data-i18n="g3n">打开后，在微信或相册里点分享，就能看到「发到电脑」。</p>
    </div>

    <div class="guide">
      <h4><span data-i18n="g4t">④ 把它顶到分享菜单第一屏</span><span class="opt" data-i18n="opt">可选</span></h4>
      <p class="row"><span data-i18n="g4r1a">就在这个网页，点底部中间这个</span><svg class="shico" viewBox="0 0 24 24" width="19" height="19" aria-hidden="true"><path d="M9.5 9.6 H6.7 A1.7 1.7 0 0 0 5 11.3 V18.9 A1.7 1.7 0 0 0 6.7 20.6 H17.3 A1.7 1.7 0 0 0 19 18.9 V11.3 A1.7 1.7 0 0 0 17.3 9.6 H14.5" fill="none" stroke="#0a84ff" stroke-width="1.9" stroke-linecap="round"/><path d="M12 3.2 V14.6" stroke="#0a84ff" stroke-width="1.9" stroke-linecap="round"/><path d="M8.7 6.4 L12 3.1 L15.3 6.4" fill="none" stroke="#0a84ff" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg><span data-i18n="g4r1b">共享按钮</span></p>
      <p class="row" data-i18n="g4r2">面板划到最底点<em>编辑操作</em><span class="arrow">&rarr;</span>找到<em>发到电脑</em></p>
      <p class="row" data-i18n="g4r3">点左边绿色<span class="plus">+</span><span class="arrow">&rarr;</span>点<em>完成</em></p>
      <p class="note" data-i18n="g4n">设置完，以后分享时第一屏就能直接看到「发到电脑」，不用往下滑。</p>
    </div>
  </div>

  <div class="tip" data-i18n="tip">
    <b>两种方式互不影响，可以都用。</b>手机打不开网页时，先确认连的是同一个 Wi-Fi，再检查电脑上的服务（脚本版双击 <code>重启服务.vbs</code>，安装版点托盘面板的「重启服务」）。
  </div>

  <div class="celebrate">
    <span class="em" id="confettiBtn">&#127881;</span>
    <h3 data-i18n="cdone">大功告成</h3>
    <p data-i18n="cdonep">传个文件或照片试试吧</p>
  </div>
</div>

<div class="scrollhint" id="scrollHint"><span data-i18n="scrollHint">上滑查看更多</span></div>

<div id="L-en" hidden>
  <div data-k="h1">The PC side is ready</div>
  <div data-k="sub">Once your phone is on the same Wi-Fi, you can pick either way<br>Way 1 works right now &middot; Way 2 needs a one-time setup</div>
  <div data-k="tag1">Way 1</div>
  <div data-k="tag1hint">No setup needed</div>
  <div data-k="t1">Transfer in the browser</div>
  <div data-k="d1">Open a web page and you are set &mdash; nothing to install. Handy for a quick file or for checking the PC clipboard.</div>
  <div data-k="open">Open page</div>
  <div data-k="copyaddr">Copy address</div>
  <div data-k="w1a">① Scan it with the <b>Camera</b> app, or type the address above</div>
  <div data-k="w1w">② Scanned in <b>WeChat</b>? Tap <b>…</b> top-right &rarr; <b>Open in Browser</b></div>
  <div data-k="w1ws">WeChat cannot add to the home screen</div>
  <div data-k="w1open">③ Tap <b>Open page</b> above to get to the transfer page</div>
  <div data-k="w1b">④ In Safari, tap this</div>
  <div data-k="w1c">⑤ Choose <span class="hl">Add to Home Screen</span> and it works like an app</div>
  <div data-k="tag2">Way 2</div>
  <div data-k="tag2hint">Advanced &middot; set up once, smoother after</div>
  <div data-k="t2">Shortcuts</div>
  <div data-k="d2">Add them once, then share straight from WeChat or Photos, or sync the clipboard in one tap. Made for daily use.</div>
  <div data-k="s1">1. Add both shortcuts</div>
  <div data-k="s1hint">&ldquo;Add&rdquo; opens an iCloud page &mdash; tap &ldquo;Add Shortcut&rdquo; there.</div>
  <div data-k="btn_add">Add</div>
  <div data-k="noshort">No shortcut links configured yet. Add a <code>shortcuts</code> field to <code>config.json</code> and the add buttons will show up here.</div>
  <div data-k="s2">2. Swap the IP for this computer&rsquo;s</div>
  <div data-k="copyip">Copy IP</div>
  <div data-k="s2hint">Replace only the yellow part. Leave <code>http://</code> and <code>/api/&hellip;</code> untouched. Do this once per shortcut.</div>
  <div data-k="g3t">3. Make &ldquo;Send to PC&rdquo; appear in the share sheet</div>
  <div data-k="must">Required</div>
  <div data-k="g3r1">Go back to the Shortcuts <em>home screen</em> and long-press <em>Send to PC</em></div>
  <div data-k="g3r2">Tap <em>Details</em><span class="arrow">&rarr;</span>turn on <em>Show in Share Sheet</em><span class="arrow">&rarr;</span>tap <em>Done</em></div>
  <div data-k="g3n">After that, tapping Share in WeChat or Photos will show &ldquo;Send to PC&rdquo;.</div>
  <div data-k="g4t">4. Pin it to the first screen of the share sheet</div>
  <div data-k="opt">Optional</div>
  <div data-k="g4r1a">Right here on this page, tap this</div>
  <div data-k="g4r1b">share button</div>
  <div data-k="g4r2">Scroll to the bottom and tap <em>Edit Actions</em><span class="arrow">&rarr;</span>find <em>Send to PC</em></div>
  <div data-k="g4r3">Tap the green <span class="plus">+</span><span class="arrow">&rarr;</span>tap <em>Done</em></div>
  <div data-k="g4n">Next time &ldquo;Send to PC&rdquo; sits on the first screen &mdash; no more scrolling.</div>
  <div data-k="tip"><b>The two ways are independent &mdash; use either or both.</b> If the phone cannot open the page, make sure it is on the same Wi-Fi, then check the service on the PC (script build: double-click <code>重启服务.vbs</code>; exe build: Restart service in the tray panel).</div>
  <div data-k="cdone">All done</div>
  <div data-k="cdonep">Try sending a file or photo</div>
  <div data-k="scrollHint">Swipe up for more</div>
</div>

<script>
var LANG = 'zh';
var ZH = {}, EN = {}, SC = [];

function collectI18n(){
  document.querySelectorAll('[data-i18n]').forEach(function(el){
    ZH[el.getAttribute('data-i18n')] = el.innerHTML;
  });
  var box = document.getElementById('L-en');
  if (box) {
    box.querySelectorAll('[data-k]').forEach(function(n){
      EN[n.getAttribute('data-k')] = n.innerHTML;
    });
  }
  document.querySelectorAll('[data-en]').forEach(function(el){
    SC.push([el, el.innerHTML]);
  });
}

function applyLang(lang, persist){
  var dict = (lang === 'en') ? EN : ZH;
  document.querySelectorAll('[data-i18n]').forEach(function(el){
    var k = el.getAttribute('data-i18n');
    if (dict[k] != null) el.innerHTML = dict[k];
  });
  SC.forEach(function(pair){
    pair[0].innerHTML = (lang === 'en')
      ? (pair[0].getAttribute('data-en') || pair[1])
      : pair[1];
  });
  document.documentElement.lang = (lang === 'en') ? 'en' : 'zh-CN';
  document.title = (lang === 'en') ? 'Setup complete - DropToWin' : '安装完成 · 随手传 · DropToWin';
  // 快捷指令按钮：中文页面指中文版指令，英文页面指英文版指令
  document.querySelectorAll('a[data-href-en]').forEach(function(a){
    a.href = (lang === 'en')
      ? a.getAttribute('data-href-en')
      : (a.getAttribute('data-href-zh') || a.getAttribute('href'));
  });
  var b = document.getElementById('langBtn');
  if (b) {
    b.textContent = (lang === 'en') ? '中文' : 'EN';
    b.setAttribute('aria-label', (lang === 'en') ? 'Switch to Chinese' : 'Switch to English');
  }
  LANG = (lang === 'en') ? 'en' : 'zh';
  if (persist) {
    try { localStorage.setItem('dtw_lang', LANG); } catch(e) {}
  }
}

function toggleLang(){
  applyLang(LANG === 'en' ? 'zh' : 'en', true);
}

function detectLang(){
  var q = '';
  try { q = new URLSearchParams(location.search).get('lang') || ''; } catch(e) {}
  if (q) { return q.indexOf('en') === 0 ? 'en' : 'zh'; }
  try {
    var s = localStorage.getItem('dtw_lang');
    if (s) { return s === 'en' ? 'en' : 'zh'; }
  } catch(e) {}
  var n = (navigator.language || navigator.userLanguage || 'zh').toLowerCase();
  return n.indexOf('zh') === 0 ? 'zh' : 'en';
}

function doCopy(id){
  var t = document.getElementById(id).textContent.trim();
  var ta = document.createElement('textarea');
  ta.value = t;
  ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0';
  document.body.appendChild(ta);
  ta.select();
  var ok = false;
  try { ok = document.execCommand('copy'); } catch(e) {}
  document.body.removeChild(ta);
  if (ok) {
    alert(LANG === 'en' ? 'Copied: ' + t : '\u5df2\u590d\u5236\uff1a' + t);
  } else {
    alert(LANG === 'en' ? 'Copy failed - please select it manually' : '\u590d\u5236\u5931\u8d25\uff0c\u8bf7\u624b\u52a8\u9009\u4e2d');
  }
}

var __cv = null, __ctx = null, __parts = [], __raf = null;
var __W = 0, __H = 0, __dpr = 1;
var COLORS = ['#ff3b30','#ff9500','#ffcc00','#34c759','#00c7be',
              '#007aff','#af52de','#ff2d55'];
var PER_CLICK = 130, MAX_PARTS = 750;

function ensureCanvas(){
  if (__cv) return;
  __dpr = window.devicePixelRatio || 1;
  __W = window.innerWidth;
  __H = window.innerHeight;
  __cv = document.createElement('canvas');
  __cv.style.cssText = 'position:fixed;left:0;top:0;width:100%;height:100%;'
    + 'pointer-events:none;z-index:99999';
  __cv.width = __W * __dpr;
  __cv.height = __H * __dpr;
  document.body.appendChild(__cv);
  __ctx = __cv.getContext('2d');
  __ctx.scale(__dpr, __dpr);
}

function spawn(n, ox, oy){
  ensureCanvas();
  var now = performance.now();
  for (var i = 0; i < n; i++) {
    var ang = -Math.PI / 2 + (Math.random() - 0.5) * 1.7;
    var sp  = 9 + Math.random() * 13;
    __parts.push({
      x: ox + (Math.random() - 0.5) * 90,
      y: oy,
      vx: Math.cos(ang) * sp,
      vy: Math.sin(ang) * sp,
      w: 5 + Math.random() * 6,
      h: 7 + Math.random() * 7,
      rot: Math.random() * Math.PI * 2,
      vr: (Math.random() - 0.5) * 0.34,
      c: COLORS[(Math.random() * COLORS.length) | 0],
      born: now
    });
  }
  if (__parts.length > MAX_PARTS) {
    __parts.splice(0, __parts.length - MAX_PARTS);
  }
  if (!__raf) __raf = requestAnimationFrame(loop);
}

function loop(now){
  __ctx.clearRect(0, 0, __W, __H);

  for (var i = __parts.length - 1; i >= 0; i--) {
    var p = __parts[i];
    p.vy += 0.42;
    p.vx *= 0.992;
    p.vy *= 0.995;
    p.x += p.vx;
    p.y += p.vy;
    p.rot += p.vr;

    var age = (now - p.born) / 1000;
    var fade = age > 2.3 ? Math.max(0, 1 - (age - 2.3) / 0.9) : 1;

    if (p.y > __H + 60 || fade <= 0) {
      __parts.splice(i, 1);
      continue;
    }

    __ctx.save();
    __ctx.globalAlpha = fade;
    __ctx.translate(p.x, p.y);
    __ctx.rotate(p.rot);
    __ctx.fillStyle = p.c;
    __ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h);
    __ctx.restore();
  }

  if (__parts.length > 0) {
    __raf = requestAnimationFrame(loop);
  } else {
    cancelAnimationFrame(__raf);
    __raf = null;
    __cv.remove();
    __cv = null;
    __ctx = null;
  }
}

function fireConfetti(){
  var el = document.getElementById('confettiBtn');
  var r = el.getBoundingClientRect();
  spawn(PER_CLICK, r.left + r.width / 2, r.top + r.height / 2);
}

var __cb = document.getElementById('confettiBtn');
if (__cb) __cb.addEventListener('click', fireConfetti);

document.addEventListener('touchstart', function(){}, {passive:true});
collectI18n();
applyLang(detectLang(), false);

/* 上滑提示：逻辑与主页完全一致 —— 下面还有 80px 以上没滚到、且停在顶部时才出现 */
function updateScrollHint(){
  var el = document.getElementById("scrollHint");
  if (!el) return;
  var doc = document.documentElement;
  var more = doc.scrollHeight - window.innerHeight;
  var y = window.pageYOffset || doc.scrollTop || 0;
  if (more > 80 && y < 40) el.classList.add("show");
  else el.classList.remove("show");
}
window.addEventListener("scroll", updateScrollHint, {passive:true});
window.addEventListener("resize", updateScrollHint);
/* 首屏元素（二维码 SVG、卡片）是逐步排完版的，滚高会变，所以多测两次 */
setTimeout(updateScrollHint, 500);
setTimeout(updateScrollHint, 1600);
</script>
</body>
</html>
"""

WIZARD_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>随手传 · DropToWin · 配置向导</title>
<link rel="icon" href="/favicon.ico">
<style>
  :root{--bg:#f6f7f9;--card:#fff;--line:#e6e8ec;--txt:#1a1c20;--sub:#777d87;
    --brand:#2f6bff;--ok:#1a9c50;--warn:#b4761a;--bad:#c0392b}
  *{box-sizing:border-box;min-width:0;max-width:100%}
  [hidden]{display:none !important}
  body::-webkit-scrollbar{width:0;height:0}
  body{margin:0;padding:16px 20px 18px;background:var(--bg);color:var(--txt);
    font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;
    -webkit-user-select:none;user-select:none;overflow:hidden;
    height:100vh;display:flex;justify-content:center}
  /* 底栏永远钉在窗口底部，内容区自己滚 —— 以前内容一长就把「下一步」挤到屏幕外 */
  .wrap{width:100%;max-width:480px;display:flex;flex-direction:column;
    height:calc(100vh - 34px);min-height:0}
  .topbar{display:flex;align-items:center;gap:12px;height:26px;margin-bottom:14px;flex:0 0 auto}
  .brand{display:inline-flex;align-items:center;font-size:13px;font-weight:600;color:#3a4250}
  .brand .sep{display:inline-block;width:4px;height:4px;border-radius:50%;
    background:#98a0ad;margin:0 7px}
  .brand .en{font-weight:500;color:#98a0ad}
  .dots{margin-left:auto;display:flex;gap:6px;align-items:center}
  .dots i{width:6px;height:6px;border-radius:50%;background:#d5d9e0;transition:.25s}
  .dots i.on{background:var(--brand);width:18px;border-radius:3px}
  .langbtn{height:26px;padding:0 12px;border-radius:13px;border:1px solid #dfe4ec;
    background:#fff;color:var(--brand);font:600 12px/1 inherit;cursor:pointer}

  h1{font-size:20px;margin:0 0 6px;letter-spacing:-.2px}
  .step[data-step="1"] h1{font-size:19px;margin-bottom:4px}
  .step[data-step="1"] .sub{margin-bottom:10px}
  .sub{color:var(--sub);font-size:13.5px;margin:0 0 20px;line-height:1.6}
  .stage{flex:1;min-height:0;overflow-y:auto;overflow-x:hidden;padding-right:2px}
  .stage::-webkit-scrollbar{width:6px}
  .stage::-webkit-scrollbar-thumb{background:#d6dae2;border-radius:3px}
  .stage::-webkit-scrollbar-track{background:transparent}

  .checks{list-style:none;margin:0 0 12px;padding:0;border:1px solid var(--line);
    border-radius:14px;background:var(--card);overflow:hidden}
  .checks li{display:flex;align-items:center;gap:10px;padding:8px 14px;font-size:13px}
  .checks li + li{border-top:1px solid var(--line)}
  .checks li.sep{border-top-color:#d9dee7}
  .checks .ico{width:16px;height:16px;border-radius:50%;flex:0 0 16px;
    background:#e9ecf1;position:relative}
  .checks .ico::after{content:"";position:absolute;left:5px;top:2px;width:4px;height:8px;
    border:solid #fff;border-width:0 2px 2px 0;transform:rotate(40deg);opacity:0}
  .checks li.ok .ico{background:var(--ok)}
  .checks li.ok .ico::after{opacity:1}
  .checks li.wait .ico{background:var(--warn)}
  .checks li.wait .ico::after{opacity:0}
  .checks li.wait em{color:var(--warn)}
  .checks li.bad .ico{background:var(--bad)}
  .checks li.bad .ico::after{opacity:0}
  .checks li em{margin-left:auto;font-style:normal;font-size:12.5px;color:var(--sub);
    font-family:ui-monospace,Menlo,monospace}
  .checks li.bad em{color:var(--bad)}

  .note{background:#fff;border:1px solid var(--line);border-radius:11px;
    padding:11px 13px;font-size:12.5px;color:var(--sub);line-height:1.65;margin:0 0 12px}
  /* 三块卡片之间统一 12px：检查卡 / 防火墙提示 / 扫码卡，谁在中间都不贴边 */
  .note.warn{background:#fdf6e8;border-color:#f2e2c2;color:var(--warn);padding:7px 11px}
  /* 修失败才是"真出事了"，用红；黄只表示"还没弄好，点一下就行" */
  .note.bad{background:#fdf0f0;border-color:#f3d2d2;color:#b02a2a}
  .note .why{display:block;margin-top:5px;font-size:12px;opacity:.9}
  .note code{font-family:ui-monospace,Menlo,monospace;font-size:11.5px;
    background:rgba(0,0,0,.05);border-radius:4px;padding:1px 4px;overflow-wrap:anywhere}
  .note b{color:inherit}
  .note .fwrow{display:flex;align-items:center;gap:10px}
  .note .fwrow #fwText{flex:1 1 auto;min-width:0}
  .note .fwhint{margin-top:4px;font-size:11.5px;line-height:1.5}
  .fwbts{margin-left:auto;display:flex;gap:8px;flex:0 0 auto}

  /* 向导里只有这一套按钮：高度/字号/内边距统一，宽度按字数自己长 */
  .wbtn{height:28px;padding:0 12px;border-radius:7px;border:1px solid transparent;
    font-family:inherit;font-size:12px;font-weight:600;line-height:1;
    display:inline-flex;align-items:center;justify-content:center;
    box-sizing:border-box;white-space:nowrap;cursor:pointer}
  .wbtn-primary{background:var(--brand);color:#fff;border-color:var(--brand)}
  .wbtn-line{background:#fff;color:var(--txt);border-color:rgba(0,0,0,.14)}
  .wbtn:disabled{opacity:.55;cursor:default}

  .qrwrap{display:flex;gap:16px;align-items:center;margin:0 0 10px}
  .qrbox{background:#fff;border:1px solid var(--line);border-radius:12px;padding:9px;
    flex:0 0 auto}
  .qrbox svg{width:132px;height:132px;display:block}
  .qrbox.small svg{width:86px;height:86px}
  .qrbox.tiny{padding:0;width:fit-content}
  .qrbox.tiny svg{width:68px;height:68px}
  .qrwrap.card{display:flex;gap:14px;align-items:flex-start;padding:8px;
    border:1px solid var(--line);border-radius:10px;background:#fff;margin:0 0 10px}
  .qrleft{flex:0 0 auto}
  .qrleft .lbl{font-size:12px;color:var(--sub);margin-bottom:5px}
  .qrright{flex:1;min-width:0;margin-top:23px;height:70px;
    display:flex;flex-direction:column;justify-content:space-between}
  .addrline{display:flex;align-items:center;gap:8px}
  .addrline .addr{flex:1;min-width:0;font:600 11.5px/1.4 ui-monospace,Menlo,monospace;
    color:var(--brand);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .qrright .hint{font-size:11.5px;color:var(--sub);line-height:1.3;
    white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .qrmeta{min-width:0}
  .qrmeta .lbl{font-size:12px;color:var(--sub);margin-bottom:6px}
  .qrmeta .addr{font:600 13px/1.5 ui-monospace,Menlo,monospace;color:var(--brand);
    overflow-wrap:anywhere}
  .qrmeta .hint{font-size:12px;color:var(--sub);margin-top:6px;line-height:1.55}
  .copybtn{margin-top:10px;border:1px solid var(--line);background:#fff;color:var(--txt);
    font:500 12.5px/1 inherit;padding:8px 12px;border-radius:8px;cursor:pointer}

  /* 任务栏示意图：上半截当桌面，下半截是任务栏条，面板浮在条的上方。
     一整块 overflow:hidden 的话，面板会被裁掉一半。 */
  .tb{position:relative;height:170px;background:#fbfbfb;border:1px solid #e2e2e2;
    border-radius:10px;overflow:hidden;margin-bottom:16px}
  .tb-bar{position:absolute;left:0;right:0;bottom:0;height:44px;background:#f3f3f3;
    border-top:1px solid #e6e6e6;display:flex;align-items:center;
    justify-content:flex-end;padding-right:12px;z-index:1}
  .tb-r{display:flex;align-items:center;gap:10px}
  .tb-r svg{display:block}
  .appico{width:18px;height:18px;border-radius:4px;background:#1d4ed8;
    display:flex;align-items:center;justify-content:center;
    animation:icoTap 6s ease-in-out infinite}
  .appico i{width:6px;height:6px;border-radius:50%;background:#c0dd97}
  .ime{font-size:12px;color:#1a1a18;border:1px solid #b9b9b6;border-radius:3px;
    padding:0 4px;line-height:15px}
  .clock{text-align:right;font-size:11px;line-height:1.25;color:#1a1a18;margin-right:2px}
  .clock span{display:block;font-size:10.5px}

  /* 弹出的是「真实面板」的缩小版，不是三根灰条。
     右边缘贴着屏幕右边，跟真机上面板的落点一致。 */
  .pop{position:absolute;right:108px;bottom:50px;width:262px;height:172px;
    transform:scale(.62);transform-origin:100% 100%;opacity:0;
    animation:popFade 6s ease-in-out infinite}
  .pop .p-body{background:#fff;border:1px solid #dcdcd9;border-radius:10px;
    padding:12px;height:100%;box-shadow:0 12px 26px rgba(18,32,64,.13);
    animation:popLift 6s ease-in-out infinite}
  .p-head{display:flex;align-items:center;gap:7px;margin-bottom:10px}
  .p-head i{width:8px;height:8px;border-radius:50%;background:#639922}
  .p-head b{font-size:13px;font-weight:500;color:#2c2c2a}
  .p-head span{margin-left:auto;font-size:11px;color:#888780}
  .p-head em{font-style:normal;width:18px;height:18px;border-radius:50%;
    border:1px solid #dcdcd9;color:#5f5e5a;font-size:11px;line-height:16px;
    text-align:center;margin-left:6px}
  .p-addr{display:flex;align-items:center;background:#f5f5f3;border-radius:6px;
    padding:6px 8px;margin-bottom:10px}
  .p-addr span{font:12px/1 ui-monospace,Menlo,monospace;color:#2c2c2a}
  .p-addr u{margin-left:auto;text-decoration:none;font-size:11px;color:#185fa5}
  .p-mid{display:flex;gap:10px;align-items:center;margin-bottom:10px}
  .p-qr{width:58px;height:58px;flex:0 0 58px;border:1px solid #e4e4e2;
    border-radius:4px;padding:4px;box-sizing:border-box}
  .p-qr svg{width:100%;height:100%;display:block}
  .p-txt b{display:block;font-size:12px;font-weight:500;color:#2c2c2a;margin-bottom:3px}
  .p-txt span{font-size:11px;color:#888780}
  .p-btns{display:flex;gap:6px}
  .p-btns span{flex:1;text-align:center;font-size:12px;color:#444441;
    border:1px solid #e4e4e2;border-radius:6px;padding:5px 0}

  .cur{position:absolute;right:250px;bottom:6px;width:16px;height:25px;opacity:0;
    filter:drop-shadow(0 1px 1.5px rgba(0,0,0,.28));z-index:3;
    animation:curMove 6s ease-in-out infinite}
  @keyframes popFade{
    0%,19%{opacity:0}
    25%,74%{opacity:1}
    84%,100%{opacity:0}}
  @keyframes popLift{
    0%,19%{transform:translateY(10px) scale(.96)}
    28%,74%{transform:translateY(0) scale(1)}
    84%,100%{transform:translateY(10px) scale(.96)}}
  @keyframes icoTap{
    0%,17%{transform:scale(1)}
    20%{transform:scale(.86)}
    24%,100%{transform:scale(1)}}
  @keyframes curMove{
    0%{opacity:1;transform:translate(0,0)}
    6%{opacity:1;transform:translate(8px,-2px)}
    16%{opacity:1;transform:translate(64px,-2px)}
    20%{opacity:1;transform:translate(64px,-2px)}
    24%{opacity:1;transform:translate(64px,-2px)}
    74%{opacity:1;transform:translate(64px,-2px)}
    84%,100%{opacity:0;transform:translate(64px,-2px)}}

  .acts{list-style:none;margin:0 0 14px;padding:0;font-size:13px}
  .acts li{padding:7px 0;border-bottom:1px solid var(--line);line-height:1.55}
  .acts li:last-child{border-bottom:0}
  .acts b{font-weight:600}

  .done{text-align:center;margin-bottom:6px}
  .done .dot{display:inline-block;width:44px;height:44px;border-radius:50%;
    background:#e8f7ee;color:var(--ok);font-size:24px;line-height:44px}
  ol.steps4{margin:12px 0;padding:0 0 0 0;list-style:none;counter-reset:n}
  ol.steps4 li{counter-increment:n;position:relative;padding:8px 0 8px 30px;
    font-size:13.5px;line-height:1.6;border-bottom:1px solid var(--line)}
  ol.steps4 li:last-child{border-bottom:0}
  ol.steps4 li::before{content:counter(n);position:absolute;left:0;top:11px;
    width:19px;height:19px;border-radius:50%;background:#eef3ff;color:var(--brand);
    font:600 11.5px/19px inherit;text-align:center}
  ol.steps4 i{display:inline-block;font-style:normal;font-size:11.5px;color:var(--warn);
    background:#fdf6e8;border-radius:5px;padding:1px 6px;margin-left:5px;vertical-align:1px}
  .mini{display:flex;gap:14px;align-items:center;background:#fff;border:1px solid var(--line);
    border-radius:12px;padding:9px 12px;font-size:12.5px;color:var(--sub);line-height:1.6}

  .foot{display:flex;align-items:center;gap:10px;margin-top:auto;padding-top:14px}
  .foot .ghost{border:1px solid var(--line);background:#fff;color:var(--txt);
    font:500 14px/1 inherit;padding:12px 20px;border-radius:10px;cursor:pointer}
  .foot .primary{margin-left:auto;border:0;background:var(--brand);color:#fff;
    font:600 14px/1 inherit;padding:13px 26px;border-radius:10px;cursor:pointer}
  .foot button:active{transform:translateY(1px)}
</style>
</head>
<body>
<div class="wrap">

  <div class="topbar">
    <span class="brand">随手传<span class="sep"></span><span class="en">DropToWin</span></span>
    <div class="dots" id="dots"><i class="on"></i><i></i><i></i><i></i></div>
    <button class="langbtn" id="langBtn">EN</button>
  </div>

  <div class="stage">

    <section class="step" data-step="1">
      <h1 data-k="s1t">正在准备</h1>
      <p class="sub" data-k="s1s">检查这台电脑能不能被手机访问</p>
      <ul class="checks">
        <li id="ck-svc"><span class="ico"></span><span data-k="ckSvc">服务</span><em id="v-svc">…</em></li>
        <li id="ck-port"><span class="ico"></span><span data-k="ckPort">端口</span><em id="v-port">…</em></li>
        <li id="ck-ip"><span class="ico"></span><span data-k="ckIp">局域网地址</span><em id="v-ip">…</em></li>
        <li id="ck-fw" class="sep"><span class="ico"></span><span data-k="ckFw">Windows 防火墙</span><em id="v-fw">…</em></li>
        <li id="ck-phone"><span class="ico"></span><span data-k="ckPhone">手机连接</span><em id="v-phone">…</em></li>
      </ul>

      <div class="note warn" id="fwNote" hidden>
        <div class="fwrow">
          <span id="fwText" data-k="fwFix">Windows 防火墙没放行，手机连不上。</span>
          <span class="fwbts">
            <button class="wbtn wbtn-primary" id="fixFw" data-k="fix">授权放行</button>
            <button class="wbtn wbtn-line" id="fwSettings" data-k="openFw" hidden>打开防火墙设置</button>
          </span>
        </div>
        <div class="fwhint" id="fwWhy"></div>
      </div>

      <div class="qrwrap card">
        <div class="qrleft">
          <div class="lbl" data-k="s1qr">手机扫码打开</div>
          <div class="qrbox tiny">{{MQR1}}</div>
        </div>
        <div class="qrright">
          <div class="addrline">
            <span class="addr" id="mainAddr">{{ADDR}}</span>
            <button class="wbtn wbtn-line" id="copyMain" data-k="copy">复制地址</button>
          </div>
          <div class="hint" data-k="s1hint">同一 Wi-Fi，打开后自动变绿；公司/酒店网络可能隔离设备。</div>
        </div>
      </div>
    </section>

    <section class="step" data-step="2" hidden>
      <h1 data-k="s2t">添加快捷指令</h1>
      <p class="sub" data-k="s2s">扫这个码，把快捷指令加到手机，后续用着更便捷。</p>
      <div class="qrwrap">
        <div class="qrbox">{{WQR}}</div>
        <div class="qrmeta">
          <div class="lbl" data-k="s2lbl">配置页</div>
          <div class="addr" id="setupAddr">{{ADDR}}/setup</div>
          <button class="copybtn" id="copyAddr" data-k="copy">复制地址</button>
        </div>
      </div>
      <div class="note" data-k="s2n">用 iPhone 自带的「相机」扫码，或者在 Safari 里打开这个地址。微信扫码也能配快捷指令，只是加不了主屏幕图标。</div>
    </section>

    <section class="step" data-step="3" hidden>
      <h1 data-k="s3t">认识右下角这个图标</h1>
      <p class="sub" data-k="s3s">服务会一直待在后台，这个小图标就是它的入口</p>
      <div class="tb">
        <div class="pop">
          <div class="p-body">
            <div class="p-head"><i></i><b>服务运行中</b><span>{{WVER}}</span><em>?</em></div>
            <div class="p-addr"><span>{{ADDRSHORT}}</span><u>复制</u></div>
            <div class="p-mid">
              <div class="p-qr">{{PQR}}</div>
              <div class="p-txt"><b>扫码传文件</b><span>忘了网址就扫一下</span></div>
            </div>
            <div class="p-btns"><span>收件箱</span><span>重启服务</span><span>退出</span></div>
          </div>
        </div>
        <div class="cur">
          <svg width="16" height="25" viewBox="0 0 13 20" aria-hidden="true">
            <path d="M1 1 L1 16.2 L4.6 12.6 L7.1 18.4 L9.6 17.3 L7.2 11.6 L11.6 11.6 Z"
              fill="#ffffff" stroke="#1a1a18" stroke-width="1.05" stroke-linejoin="round"/>
          </svg>
        </div>
        <div class="tb-bar">
          <div class="tb-r">
            <svg width="13" height="9" viewBox="0 0 13 9" aria-hidden="true"><path d="M1.5 7.4 L6.5 2.3 L11.5 7.4" fill="none" stroke="#1a1a18" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"/></svg>
            <div class="appico"><i></i></div>
            <svg width="15" height="13" viewBox="0 0 16 14" aria-hidden="true"><g fill="none" stroke="#1a1a18" stroke-width="1.2" stroke-linecap="round"><path d="M1.6 9.6 Q8 2.2 14.4 9.6"/><path d="M4.4 11.4 Q8 7.4 11.6 11.4"/></g><circle cx="8" cy="13" r="1" fill="#1a1a18"/></svg>
            <svg width="15" height="13" viewBox="0 0 16 14" aria-hidden="true"><path d="M2 5.2h2.6L8 2.4v9.2L4.6 8.8H2z" fill="#1a1a18"/><path d="M10.4 5a3.4 3.4 0 0 1 0 4M12.2 3.2a6 6 0 0 1 0 7.6" fill="none" stroke="#1a1a18" stroke-width="1.1" stroke-linecap="round"/></svg>
            <span class="ime">中</span>
            <div class="clock"><b>20:42</b><span>2026/11/26</span></div>
            <svg width="15" height="14" viewBox="0 0 16 15" aria-hidden="true"><path d="M2.2 5.4h11.6v8.4H2.2z" fill="#1a1a18"/><path d="M3.4 1.2h9.2v3.6H3.4z" fill="#1a1a18"/></svg>
          </div>
        </div>
      </div>
      <ul class="acts">
        <li><b data-k="s3l">左键单击</b><span data-k="s3lv"> 打开面板：网址、二维码、打开收件箱、重启服务、退出</span></li>
        <li><b data-k="s3r">右键单击</b><span data-k="s3rv"> 更多：打开向导、打开日志、检查更新、退出</span></li>
      </ul>
      <div class="note warn" data-k="s3n">没看到图标？点任务栏的 <b>^</b> 展开隐藏区域，拖到任务栏上就固定住了。</div>
    </section>

    <section class="step" data-step="4" hidden>
      <div class="done"><span class="dot">&#10003;</span></div>
      <h1 style="text-align:center" data-k="s4t">电脑端已就绪</h1>
      <p class="sub" style="text-align:center" data-k="s4s">下面这些在手机上操作</p>
      <ol class="steps4">
        <li><span data-k="s4a">手机打开互传页，选照片或文件，直接上传 —— 不用装任何东西</span></li>
        <li><span data-k="s4b">微信 / 相册里点「分享」，选「发到电脑」</span><i data-k="s4bTag">需先添加快捷指令</i></li>
        <li><span data-k="s4c">收到的东西都在电脑的「收件箱」文件夹里</span></li>
      </ol>
      <div class="mini">
        <div class="qrbox small">{{MQR}}</div>
        <div data-k="s4n">忘了互传页网址？随时回来点托盘图标，扫这个码就行。</div>
      </div>
    </section>

  </div>

  <div class="foot">
    <button class="ghost" id="prev" data-k="prev">上一步</button>
    <button class="primary" id="next" data-k="next">下一步</button>
  </div>
</div>

<script>
var T = {
  zh: {}, en: {
    s1t:"Getting ready", s1s:"Checking whether your phone can reach this PC",
    ckSvc:"Service", ckPort:"Port", ckFw:"Windows Firewall", ckIp:"LAN address",
    ckPhone:"Phone", s1qr:"Scan with your phone",
    s1hint:"Same Wi-Fi — it turns green once opened; office/hotel networks may isolate devices.",
    fwFix:"Windows Firewall is blocking your phone",
    fwUnknown:"Could not read the firewall state. Just allow it once.",
    fix:"Grant access", openFw:"Open firewall settings",
    failed:"failed", failHead:"Could not allow it: ", netErr:"No response from the service: ",
    s1n:"Your phone and PC must be on the same Wi-Fi. Office and hotel networks often isolate devices — tethering to your phone's hotspot also works.",
    s2t:"Add the shortcuts", s2s:"Scan this to add the shortcuts — everything gets easier afterwards.",
    s2lbl:"Setup page", copy:"Copy address",
    s2n:"Scan it with the iPhone Camera app, or open the address in Safari. WeChat can set up the shortcuts too — it just cannot add the page to your Home Screen.",
    s3t:"Meet the icon in your tray", s3s:"The service stays in the background; this little icon is its door",
    s3l:"Left click", s3lv:" opens the panel: address, QR, inbox, restart, quit",
    s3r:"Right click", s3rv:" more: wizard, log, check for updates, quit",
    s3n:"Cannot see it? Click <b>^</b> on the taskbar to expand hidden icons, then drag it onto the taskbar to pin it.",
    s4t:"The PC side is ready", s4s:"Now do the rest on your phone",
    s4a:"Open the transfer page and upload photos or files directly — nothing to install",
    s4b:"In WeChat or Photos tap Share, then pick \u201cSend to PC\u201d",
    s4bTag:"needs the shortcut first",
    s4c:"Everything you send lands in the Inbox folder on the PC",
    s4n:"Forgot the address? Click the tray icon anytime and scan this code.",
    prev:"Back", next:"Next", done:"Done", closeTip:"You can close this window now",
    running:"running", available:"reachable", allowed:"allowed", blocked:"blocked",
    unknown:"unknown", copied:"Copied", checking:"checking…"
  }
};
var LANG = 'zh', STEP = 1;
var ZH = {};
document.querySelectorAll('[data-k]').forEach(function(el){ ZH[el.getAttribute('data-k')] = el.innerHTML; });

function applyLang(lang){
  LANG = lang;
  document.querySelectorAll('[data-k]').forEach(function(el){
    var k = el.getAttribute('data-k');
    var v = (lang === 'en') ? T.en[k] : ZH[k];
    if (v != null) el.innerHTML = v;
  });
  document.documentElement.lang = (lang === 'en') ? 'en' : 'zh-CN';
  document.title = (lang === 'en') ? 'DropToWin · Setup' : '随手传 · DropToWin · 配置向导';
  document.getElementById('langBtn').textContent = (lang === 'en') ? '中文' : 'EN';
  syncFoot();
}

function show(n){
  STEP = Math.max(1, Math.min(4, n));
  document.querySelectorAll('.step').forEach(function(s){
    s.hidden = (+s.getAttribute('data-step') !== STEP);
  });
  document.querySelectorAll('#dots i').forEach(function(d, i){
    d.className = (i === STEP - 1) ? 'on' : '';
  });
  document.getElementById('prev').style.visibility = (STEP === 1) ? 'hidden' : 'visible';
  syncFoot();
}
function syncFoot(){
  var b = document.getElementById('next');
  if (STEP === 4) { b.textContent = (LANG === 'en') ? T.en.done : '完成'; b.onclick = finish; }
  else { b.textContent = (LANG === 'en') ? T.en.next : '下一步'; b.onclick = function(){ show(STEP + 1); }; }
}
function finish(){
  try { window.close(); } catch(e) {}
  setTimeout(function(){
    var b = document.getElementById('next');
    b.textContent = (LANG === 'en') ? T.en.closeTip : '可以关掉这个窗口了';
    b.disabled = true; b.style.opacity = .6;
  }, 260);
}

document.getElementById('prev').onclick = function(){ show(STEP - 1); };
document.getElementById('langBtn').onclick = function(){ applyLang(LANG === 'en' ? 'zh' : 'en'); };
function copyFrom(id, btn){
  var el = document.getElementById(id);
  if (!el) return;
  var t = el.textContent.trim();
  var ta = document.createElement('textarea');
  ta.value = t; ta.style.cssText = 'position:fixed;opacity:0';
  document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); } catch(e) {}
  document.body.removeChild(ta);
  var old = btn.innerHTML;
  btn.innerHTML = (LANG === 'en') ? T.en.copied : '已复制';
  setTimeout(function(){ btn.innerHTML = old; }, 900);
}
document.getElementById('copyAddr').onclick = function(){ copyFrom('setupAddr', this); };
document.getElementById('copyMain').onclick = function(){ copyFrom('mainAddr', this); };

/* 第一步是真体检，不是写死的对勾 */
function mark(id, state, text){
  var li = document.getElementById(id);
  if (!li) return;
  li.className = state;
  var em = li.querySelector('em');
  if (em && text != null) em.textContent = text;
}

/* 防火墙提示条。三档：
   warn = 还没弄好，黄色，给按钮（原先是死胡同：失败啥也不说）
   bad  = 刚试过没成功，红色，把原因和建议一起摊开
   ok   = 不显示这条 */
function esc(s){
  return String(s).replace(/[&<>"]/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];
  });
}
function fwShow(kind, title, why, hint, withBtns){
  var note = document.getElementById('fwNote');
  var ft = document.getElementById('fwText');
  var wy = document.getElementById('fwWhy');
  var fs = document.getElementById('fwSettings');
  var b = document.getElementById('fixFw');
  var lines = [];
  if (why) lines.push(esc(why));
  if (hint) lines.push(esc(hint));
  ft.textContent = title;
  wy.innerHTML = lines.join('；');
  wy.hidden = !lines.length;
  fs.hidden = !withBtns;                 /* 已经"等手机"的时候不给按钮，免得乱点 */
  b.hidden = false;
  b.disabled = false;
  b.style.opacity = 1;
  b.textContent = (LANG === 'en') ? T.en.fix : '授权放行';
  note.className = 'note ' + (kind === 'bad' ? 'bad' : 'warn');
  note.hidden = false;
}
function fwHide(){
  document.getElementById('fwNote').hidden = true;
}

var healthBusy = false, FWCHECK = true, fwWait = false;

function urlFwcheck(){
  var q = new URLSearchParams(location.search).get('fwcheck');
  return q === '0' ? false : (q === '1' ? true : null);
}

function setPhone(d){
  if (d.phone_seen) {
    mark('ck-phone', 'ok', d.phone_ip || (LANG === 'en' ? 'connected' : '已连接'));
  } else {
    mark('ck-phone', '', LANG === 'en' ? 'not connected yet' : '还没连过');
  }
}

function loadHealth(){
  if (healthBusy) return;
  healthBusy = true;
  fetch('/api/health', {cache:'no-store'}).then(function(r){ return r.json(); }).then(function(d){
    healthBusy = false;
    mark('ck-svc', 'ok', 'v' + d.version);
    mark('ck-port', 'ok', d.port + '');
    mark('ck-ip', 'ok', d.ip || '');
    var q = urlFwcheck();
    FWCHECK = (q === null) ? (d.fwcheck !== false) : q;
    setPhone(d);
    var why = d.fw_detail || '';
    if (d.firewall === true) {
      fwWait = false;
      mark('ck-fw', 'ok', LANG === 'en' ? 'allowed (private)' : '已放行（专用）');
      fwHide();
    } else if (d.firewall === false) {
      fwWait = false;
      mark('ck-fw', 'bad', LANG === 'en' ? T.en.blocked : '未放行');
      fwShow('warn', LANG === 'en' ? T.en.fwFix : '防火墙没放行',
             why, LANG === 'en' ? '' : '点「授权放行」就行，会弹一次管理员授权。', true);
    } else if (fwWait) {
      /* 刚授权过：保留"已放行/等手机"，别被 2 秒轮询打回"未验证" */
    } else {
      mark('ck-fw', '', LANG === 'en' ? T.en.unknown : '未验证');
      fwShow('warn', LANG === 'en' ? T.en.fwUnknown : '防火墙还没验证过',
             '', LANG === 'en' ? '' : '不影响使用；连不上再点「授权放行」。', true);
    }
    if (!document.hidden) setTimeout(loadHealth, 2000);
  }).catch(function(){
    healthBusy = false;
    mark('ck-svc', 'bad', '×');
    mark('ck-port', 'bad', '×');
    if (!document.hidden) setTimeout(loadHealth, 3000);
  });
}
loadHealth();
document.addEventListener('visibilitychange', function(){ if (!document.hidden) loadHealth(); });

function checkRule(tries){
  fetch('/api/fwcheck', {cache:'no-store'}).then(function(r){ return r.json(); }).then(function(d){
    if (d.exists === true) {
      mark('ck-fw', 'wait', LANG === 'en' ? 'allowed (private) · waiting for the phone'
                                          : '已放行（专用）· 等手机连一次');
      fwShow('warn', LANG === 'en' ? 'Rule confirmed' : '规则已确认', '',
             LANG === 'en' ? '' : '手机打开上面的二维码，2 秒内会自动变绿。', false);
    } else if (d.disabled) {
      mark('ck-fw', 'wait', LANG === 'en' ? 'granted · waiting for the phone'
                                          : '已授权 · 等手机连一次');
    } else if (tries < 3) {
      setTimeout(function(){ checkRule(tries + 1); }, 700);
    } else {
      fwWait = false;
      mark('ck-fw', 'bad', LANG === 'en' ? 'not granted' : '授权没生效');
      fwShow('bad', LANG === 'en' ? 'The rule was not created' : '规则没建成功', '',
             LANG === 'en' ? '' : '可能是 UAC 被取消，或被安全软件拦了。点「授权放行」再试一次。', true);
    }
  }).catch(function(){
    if (tries < 3) setTimeout(function(){ checkRule(tries + 1); }, 700);
    else mark('ck-fw', '', LANG === 'en' ? 'granted · waiting for the phone' : '已授权 · 等手机连一次');
  });
}

document.getElementById('fixFw').onclick = function(){
  var b = this;
  b.disabled = true; b.style.opacity = .55;
  b.textContent = (LANG === 'en') ? 'Working…' : '正在申请授权…';
  fetch('/api/allow-firewall', {method:'POST'}).then(function(r){ return r.json(); }).then(function(d){
    if (d.ok) {
      if (d.pending) {
        /* 提权命令是异步的：先给"已授权"的确定态，再决定要不要跑一次自检 */
        fwWait = true;
        if (FWCHECK) {
          mark('ck-fw', 'wait', LANG === 'en' ? 'granted · checking the rule…' : '已授权 · 确认规则…');
          fwShow('warn', LANG === 'en' ? 'Checking the firewall rule' : '正在确认防火墙规则', '',
                 LANG === 'en' ? '' : '马上就好，不用再点。', false);
          checkRule(0);
        } else {
          mark('ck-fw', 'wait', LANG === 'en' ? 'granted · waiting for the phone' : '已授权 · 等手机连一次');
          fwShow('warn', LANG === 'en' ? 'Granted' : '已授权放行', '',
                 LANG === 'en' ? '' : '手机打开上面的二维码，2 秒内会自动变绿。', false);
        }
      } else {
        fwWait = false;
        mark('ck-fw', 'ok', LANG === 'en' ? T.en.allowed : '已放行');
        fwHide();
      }
    } else {
      fwWait = false;
      /* 失败必须说明白：UAC 取消了 / netsh 报错 / 权限不足，三种情况修法不同 */
      mark('ck-fw', 'bad', LANG === 'en' ? T.en.failed : '没成功');
      fwShow('bad',
        (LANG === 'en' ? T.en.failHead : '放行没成功：') + (d.detail || ''),
        '', (d.hint || ''), true);
    }
  }).catch(function(e){
    mark('ck-fw', 'bad', LANG === 'en' ? T.en.failed : '没成功');
    fwShow('bad', (LANG === 'en' ? T.en.netErr : '服务没响应：') + e, '', '', true);
  });
};

document.getElementById('fwSettings').onclick = function(){
  fetch('/api/open-fwsettings', {cache:'no-store'}).catch(function(){});
};

var q = '';
try { q = new URLSearchParams(location.search).get('lang') || ''; } catch(e) {}
applyLang(q.indexOf('en') === 0 ? 'en' : 'zh');
var st = 1;
try { st = parseInt(new URLSearchParams(location.search).get('step') || '1', 10) || 1; } catch(e) {}
show(st);
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- 服务

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "DropToWin/1.0"

    def log_message(self, fmt, *args):
        line = f"{self.address_string()} {fmt % args}"
        sys.stdout.write(f"[{datetime.datetime.now():%H:%M:%S}] {line}\n")
        file_log(line)

    def handle_error(self, request, client_address):
        """客户端提前断开是常态（iOS 发完就走），不要刷一堆 traceback。"""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)



    # -------- 响应助手
    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    # -------- GET
    def _note_client(self):
        """手机能访问到我们，就说明防火墙根本没挡住 —— 这是最硬的证据。

        比跑 netsh 查规则可信得多，而且零成本。每次进程只写一次 config。
        """
        try:
            ip = self.client_address[0]
        except Exception:                          # noqa: BLE001
            return
        if ip in ("127.0.0.1", "::1", "localhost"):
            return
        # 本机也有 LAN IP：电脑自己用 http://192.168.x.x:8899 打开向导时，
        # 来源就是本机 LAN IP —— 那不是"外部设备连上了"，不能当放行证据。
        try:
            if ip in lan_ips():
                return
        except Exception:                          # noqa: BLE001
            pass
        # 先记"谁连过"，再判断要不要写 config：授权/规则确认后 state 已经是
        # True，以前在这里直接 return，phone_ip 永远记不上，面板就一直"未连"。
        _FW["phone_ip"] = ip
        if _FW["state"] is True:
            return
        _fw_remember(True, "phone_access",
                     "已放行（手机 %s 访问成功）" % ip)

    def do_GET(self):
        self._note_client()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            self._send(200, PAGE, "text/html; charset=utf-8")
            return
        if path == "/setup":
            self._send(200, render_setup_page(lan_ip(), PORT),
                       "text/html; charset=utf-8")
            return
        if path == "/welcome":
            self._send(200, render_wizard_page(lan_ip(), PORT),
                       "text/html; charset=utf-8")
            return
        if path == "/favicon.ico":
            data = favicon_bytes()
            if not data:
                self._send(404, "no icon")
            else:
                self._send(200, data, "image/x-icon")
            return
        if path == "/api/fwcheck":
            # 授权后的一次性自检：只判规则在不在，不解析本地化文本。
            # 非管理员也能跑（实测 rc=0/1），不会弹 UAC。
            if not FWCHECK:
                self._json({"ok": False, "disabled": True, "exists": None})
                return
            try:
                r = _spawn(["netsh", "advfirewall", "firewall", "show",
                            "rule", "name=" + FW_RULE], timeout=8)
                self._json({"ok": True, "exists": r.returncode == 0})
            except Exception as exc:               # noqa: BLE001
                self._json({"ok": False, "exists": None, "detail": str(exc)})
            return
        if path == "/api/health":
            self._json({
                "ok": True, "version": VERSION, "port": PORT,
                "ip": lan_ip(), "ips": lan_ips(),
                "heic": HEIC_SUPPORT,
                # 只读内存：不再有任何后台探测，也就不会有"检查中"卡住的情况
                "firewall": firewall_state(),
                "fw_detail": firewall_detail(),
                "fw_pending": False,              # 兼容老前端：永远不是"检查中"
                "fw_verified": _FW["state"] is not None,
                "phone_seen": bool(_FW.get("phone_ip")),
                "phone_ip": _FW.get("phone_ip") or "",
                "fwcheck": FWCHECK,
            })
            return
        if path == "/api/quit":
            # --stop 用：优雅退出（托盘和服务在同一个进程里，退出即全停）
            self._json({"ok": True})
            threading.Timer(0.3, lambda: os._exit(0)).start()
            return
        if path == "/api/open-fwsettings":
            # 修不动的时候，至少让用户能自己看一眼防火墙设置
            try:
                _popen(["control.exe", "firewall.cpl"])
                self._json({"ok": True})
            except Exception as exc:                # noqa: BLE001
                self._json({"ok": False, "detail": str(exc)})
            return
        if path == "/api/wake":
            # 已经有一个实例在跑：把它的托盘面板唤起来，然后新进程自己退出
            try:
                import tray
                tray.wake()
            except Exception:
                pass
            self._json({"ok": True})
            return
        if path == "/api/list":
            self._json({"folders": self._collect()})
            return
        if path == "/api/clipboard":
            self._json(self._clip_info())
            return
        if path == "/clip/img.png":
            snap = clipboard_snapshot()
            if not snap["png"]:
                self._send(404, "no image")
            else:
                self._send(200, snap["png"], "image/png")
            return
        if path == "/clip/file":
            q = urllib.parse.parse_qs(parsed.query)
            self._clip_file(q.get("i", ["0"])[0], q.get("s", ["0"])[0])
            return
        if path == "/download":
            self._download(urllib.parse.parse_qs(parsed.query).get("path", [""])[0])
            return
        self._send(404, "Not found")

    def do_HEAD(self):
        self.do_GET()

    # -------- POST
    def do_POST(self):
        self._note_client()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/text":
                self._post_text()
            elif path == "/api/clipboard/sync":
                self._post_sync()
            elif path == "/api/file64":
                self._post_file64(parsed.query)
            elif path == "/api/file":
                self._post_file(parsed.query)
            elif path == "/api/allow-firewall":
                ok, detail, hint = allow_firewall()
                self._json({"ok": ok, "detail": detail, "hint": hint,
                            # 提权是异步的：命令提交成功、但还没被手机证实
                            "pending": bool(ok and _FW["state"] is None)})
            else:
                self._send(404, "Not found")
        except Exception as e:  # noqa: BLE001
            self._send(500, f"服务端错误: {e}")

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return b""
        remaining, chunks = length, []
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _post_text(self):
        raw = self._read_body()
        if not raw:
            self._send(400, "内容为空")
            return
        text = ""
        try:
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict):
                text = (data.get("text") or "").strip()
            elif isinstance(data, str):
                text = data.strip()
        except Exception:
            # 不是 JSON 就当纯文本收，快捷指令可以直接把剪贴板丢过来
            try:
                text = raw.decode("utf-8").strip()
            except UnicodeDecodeError:
                text = raw.decode("gbk", errors="replace").strip()
        if not text:
            self._send(400, "内容为空")
            return
        ok = set_clipboard_text(text)
        append_text_log(text)
        print(f"  ↳ 收到文本 {len(text)} 字，剪贴板写入{'成功' if ok else '失败'}")
        if ok:
            self._send(200, "ok")
        else:
            self._send(500, "剪贴板被其他程序占用，稍后再试")

    def _post_sync(self):
        """双向剪贴板同步：直接返回手机剪贴板应该变成的纯文本。"""
        raw = self._read_body()
        text = ""
        try:
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict):
                text = data.get("text") or ""
                if not isinstance(text, str):
                    text = str(text)
            elif isinstance(data, str):
                text = data
        except Exception:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("gbk", errors="replace")

        result, action = sync_clipboard(text)
        self._send(200, result, "text/plain; charset=utf-8",
                   {"X-Sync-Action": action})

    def _save_stream(self, target):
        """流式写盘。同时兼容 Content-Length 和 chunked —— iOS 快捷指令常用后一种。"""
        received = 0
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        with open(target, "wb") as f:
            if "chunked" in te:
                while True:
                    line = self.rfile.readline(128).strip()
                    if not line:
                        break  # 连接已断，不能 continue，否则死循环
                    try:
                        size = int(line.split(b";")[0], 16)
                    except ValueError:
                        break
                    if size == 0:
                        while True:
                            trailer = self.rfile.readline(256)
                            if trailer in (b"\r\n", b"\n", b""):
                                break
                        break
                    remaining = size
                    while remaining > 0:
                        chunk = self.rfile.read(min(remaining, 1 << 20))
                        if not chunk:
                            break
                        f.write(chunk)
                        received += len(chunk)
                        remaining -= len(chunk)
                    # 用 readline 吃掉块尾换行：read(2) 在客户端只发 \n 时会多吞一个字节，
                    # 导致后续复用连接的请求全部错位
                    self.rfile.readline(8)
            else:
                length = int(self.headers.get("Content-Length") or 0)
                while received < length:
                    chunk = self.rfile.read(min(length - received, 1 << 20))
                    if not chunk:
                        break
                    f.write(chunk)
                    received += len(chunk)
        return received

    def _post_file(self, query):
        params = urllib.parse.parse_qs(query)
        raw_name = (params.get("name", [""])[0] or "").strip()
        if not raw_name:
            # 快捷指令没带文件名时的兜底：用时间戳，扩展名等落盘后靠魔数补
            raw_name = "share_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        name = safe_name(raw_name)
        target = unique_path(INBOX_DIR, name)
        received = self._save_stream(target)

        # 没有扩展名的补一个，认出 HEIC 就顺手存份 JPG（Windows 双击才打得开）
        jpg = ""
        if received > 0:
            target = fix_ext(INBOX_DIR, target)
            jpg = heic_to_jpg(target)

        print(f"  ↳ 收到文件 {os.path.basename(target)} ({human_size(received)})")
        file_log(f"    >> saved {os.path.basename(target)} ({human_size(received)})")
        self._json({"ok": True, "saved": os.path.basename(target), "bytes": received})

        # 先回响应再提醒，手机端不会被弹窗拖慢
        if received > 0:
            try:
                schedule_alert(jpg or target)
            except Exception:
                pass

    def _post_file64(self, query):
        """接收 Base64 编码的文件，走 JSON 传递。

        iOS 快捷指令在「请求体 = 文件」时无法把循环项绑进去，改用 Base64
        塞进 JSON 字段可以完全绕开那个变量槽。
        """
        raw = self._read_body()
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send(400, "不是合法 JSON")
            return
        if not isinstance(data, dict):
            self._send(400, "JSON 必须是对象")
            return

        b64 = str(data.get("data") or "")
        if not b64:
            self._send(400, "data 为空")
            return
        if b64.startswith("data:") and "," in b64[:200]:
            b64 = b64.split(",", 1)[1]

        try:
            payload = base64.b64decode(b64, validate=False)
        except Exception as exc:  # noqa: BLE001
            self._send(400, f"base64 解码失败: {exc}")
            return
        if not payload:
            self._send(400, "解码后内容为空")
            return

        params = urllib.parse.parse_qs(query)
        raw_name = (params.get("name", [""])[0] or "").strip()
        if not raw_name:
            raw_name = str(data.get("name") or "").strip()
        if not raw_name:
            raw_name = "share_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

        target = unique_path(INBOX_DIR, safe_name(raw_name))
        try:
            with open(target, "wb") as f:
                f.write(payload)
        except OSError as exc:
            self._send(500, f"写入失败: {exc}")
            return

        # 没有扩展名的补一个，认出 HEIC 就顺手存份 JPG
        target = fix_ext(INBOX_DIR, target)
        jpg = heic_to_jpg(target)

        size = os.path.getsize(target)
        print(f"  ↳ 收到文件(b64) {os.path.basename(target)} ({human_size(size)})")
        file_log(f"    >> saved {os.path.basename(target)} ({human_size(size)}) [b64]")
        self._json({"ok": True, "saved": os.path.basename(target), "bytes": size})

        try:
            schedule_alert(jpg or target)
        except Exception:
            pass

    # -------- 剪贴板
    def _clip_info(self):
        snap = clipboard_snapshot()
        text = snap["text"]
        w, h = snap["size"]
        clipped = text[:20000]
        return {
            "seq": snap["seq"],
            "has_text": bool(text.strip()),
            "text": clipped,
            "truncated": len(text) > len(clipped),
            "length": len(text),
            "has_image": bool(snap["png"]),
            "image_size": f"{w} × {h}" if snap["png"] else "",
            "image_kb": round(len(snap["png"]) / 1024, 1) if snap["png"] else 0,
            "files": [
                {
                    "name": f["name"],
                    "size": f["size"],
                    "bytes": f["bytes"],
                    "is_dir": f["is_dir"],
                }
                for f in snap["files"]
            ],
        }

    def _clip_file(self, idx_str, seq_str):
        """仅在手机点击下载时才真正读取文件字节。"""
        snap = clipboard_snapshot()
        try:
            if int(seq_str) != snap["seq"]:
                self._send(409, "剪贴板已经变了，请刷新页面后再试")
                return
            item = snap["files"][int(idx_str)]
        except (ValueError, IndexError):
            self._send(404, "文件不存在或已失效")
            return

        target = item["path"]
        if item["is_dir"]:
            self._send(400, "这是文件夹，请用 LocalSend 发送")
            return
        if not os.path.isfile(target):
            self._send(404, "文件已被移动或删除")
            return
        print(f"  ↳ 手机取走剪贴板文件 {item['name']} ({item['size']})")
        self._stream_file(target, item["name"])

    def _stream_file(self, target: str, filename: str = ""):
        size = os.path.getsize(target)
        ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header(
            "Content-Disposition",
            f"inline; filename*=UTF-8''{urllib.parse.quote(filename or os.path.basename(target))}",
        )
        self.end_headers()
        with open(target, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                self.wfile.write(chunk)

    # -------- 文件列表 / 下载
    def _collect(self):
        """按文件夹分组返回，前端分段显示。每组内部按修改时间倒序。"""
        groups = []
        for folder in SHARE_DIRS:
            if not os.path.isdir(folder):
                continue
            tag = os.path.basename(folder)
            files = []
            for entry in os.scandir(folder):
                if not entry.is_file():
                    continue
                st = entry.stat()
                files.append({
                    "name": entry.name,
                    "size": human_size(st.st_size),
                    "mtime": st.st_mtime,
                    "time": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%m-%d %H:%M"),
                    "path": f"{tag}/{entry.name}",
                })
            files.sort(key=lambda x: x["mtime"], reverse=True)
            for it in files:
                it.pop("mtime", None)
            groups.append({"name": tag, "files": files[:40]})
        return groups

    def _download(self, rel):
        rel = urllib.parse.unquote(rel)
        parts = [p for p in rel.replace("\\", "/").split("/") if p not in ("", ".", "..")]
        if len(parts) != 2 or parts[0] not in SHARE_NAMES:
            self._send(400, "路径不合法")
            return
        folder = os.path.join(BASE_DIR, parts[0])
        target = os.path.join(folder, parts[1])
        if os.path.commonpath([os.path.abspath(folder), os.path.abspath(target)]) != os.path.abspath(folder):
            self._send(403, "拒绝访问")
            return
        if not os.path.isfile(target):
            self._send(404, "文件不存在")
            return
        self._stream_file(target)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ---------------------------------------------------------------- 卸载
def _run(cmd, timeout=25):
    try:
        r = _spawn(cmd, timeout=timeout, text=True, encoding="mbcs", errors="replace")
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as exc:
        return 1, str(exc)


def _pids_on_port(port: int) -> list:
    """谁在监听这个端口。用 netstat 而不是 WMI，免得依赖被精简掉的组件。"""
    code, out = _run(["netstat", "-ano", "-p", "TCP"])
    pids = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3] == "LISTENING" and parts[1].endswith(f":{port}"):
            if parts[4].isdigit():
                pids.add(int(parts[4]))
    return list(pids)


def _pids_running(*needles: str) -> list:
    """程序路径里带这些关键字的进程。

    以前用 PowerShell 查命令行，两个毛病：慢（每个 pid 起一次），而且在打包后的
    exe 里根本起不来。改成 EnumProcesses + QueryFullProcessImageName，几百毫秒。
    """
    import ctypes.wintypes as wt
    k32 = ctypes.windll.kernel32
    psapi = ctypes.WinDLL("psapi")
    k32.OpenProcess.restype = wt.HANDLE
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD,
                                               wt.LPWSTR, ctypes.POINTER(wt.DWORD)]

    arr = (wt.DWORD * 4096)()
    used = wt.DWORD()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr),
                               ctypes.byref(used)):
        return []
    total = used.value // ctypes.sizeof(wt.DWORD)
    nds = [n.lower() for n in needles if n]
    me = os.getpid()
    out = []
    for i in range(total):
        pid = int(arr[i])
        if not pid or pid == me:
            continue
        h = k32.OpenProcess(0x1000, False, pid)      # QUERY_LIMITED_INFORMATION
        if not h:
            continue
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wt.DWORD(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                path = buf.value.lower()
                if nds and any(n in path for n in nds):
                    out.append(pid)
        except Exception:
            pass
        finally:
            k32.CloseHandle(h)
    return out


UNINSTALL_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>卸载完成 · 随手传 · DropToWin</title>
<link rel="icon" href="/favicon.ico">
<style>
  :root{--bg:#f6f7f9;--card:#fff;--line:#e6e8ec;--txt:#1a1c20;--sub:#777d87;--brand:#2f6bff;--ok:#1a9c50}
  *{box-sizing:border-box;min-width:0;max-width:100%}
  body{margin:0;padding:26px 24px;background:var(--bg);color:var(--txt);
    font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;
    -webkit-user-select:none;user-select:none}
  .wrap{max-width:440px;margin:0 auto}
  h1{font-size:19px;margin:0 0 4px}
  .sub{color:var(--sub);font-size:13px;margin:0 0 18px}
  ul{list-style:none;margin:0 0 16px;padding:0;border:1px solid var(--line);
    border-radius:12px;background:var(--card);overflow:hidden}
  li{display:flex;gap:9px;align-items:flex-start;padding:10px 14px;font-size:13px}
  li + li{border-top:1px solid var(--line)}
  li i{flex:0 0 15px;height:15px;margin-top:1px;border-radius:50%;background:var(--ok);
    position:relative;font-style:normal}
  li i::after{content:"";position:absolute;left:5px;top:2px;width:4px;height:7px;
    border:solid #fff;border-width:0 2px 2px 0;transform:rotate(40deg)}
  li.warn i{background:#c99a2e}
  li.warn i::after{display:none}
  .note{background:#fff;border:1px solid var(--line);border-radius:11px;
    padding:12px 14px;font-size:12.5px;color:var(--sub);line-height:1.7;margin-bottom:16px}
  code{font-family:ui-monospace,Menlo,monospace;background:#f2f4f7;
    padding:1px 5px;border-radius:4px;font-size:12px;color:#3a4250;overflow-wrap:anywhere}
  .foot{display:flex;gap:10px}
  button{border:1px solid var(--line);background:#fff;color:var(--txt);
    font:500 14px/1 inherit;padding:12px 18px;border-radius:10px;cursor:pointer}
  button.primary{margin-left:auto;border:0;background:var(--brand);color:#fff;font-weight:600}
  button:active{transform:translateY(1px)}
</style></head>
<body><div class="wrap">
  <h1>{{TITLE}}</h1>
  <p class="sub">{{SUB}}</p>
  <ul>{{STEPS}}</ul>
  {{NOTE}}
  <div class="foot">
    <button id="open">打开这个文件夹</button>
    <button class="primary" id="done">完成</button>
  </div>
</div>
<script>
document.getElementById('open').onclick = function(){
  fetch('/open', {method:'POST'});
};
/* 点完成 = 关掉这个窗口（以前只改文字，用户以为按钮坏了） */
document.getElementById('done').onclick = function(){
  this.disabled = true; this.textContent = '正在关闭…';
  try { fetch('/done', {method:'POST'}); } catch(e) {}
  setTimeout(function(){ try { window.close(); } catch(e) {} }, 120);
};
</script>
</body></html>
"""


def _uninstall_window(steps, data_dir, keep_data=True, ok_all=True) -> None:
    """卸载结果的小窗口。服务已经停了，所以现起一个只管这一个页面的临时服务。"""
    rows = []
    for text, ok in steps:
        rows.append('<li%s><i></i><span>%s</span></li>'
                    % ("" if ok else ' class="warn"', html.escape(text)))
    title = "已卸载" if ok_all else "卸载未完成"
    if keep_data:
        sub = ("程序和服务都清掉了，你的文件一个没动" if ok_all
               else "有几项没做成，文件都还在，可以重启后再试一次")
        note = ('<div class="note">收件箱、文本这两个文件夹还留着，'
                '里面的东西都在：<br><code>%s</code><br>'
                '确认不要了，就把这个文件夹删掉。</div>' % html.escape(data_dir))
    else:
        sub = "程序、服务、文件和配置都清掉了"
        note = ('<div class="note">整个文件夹会在关掉这个窗口后删除：'
                '<br><code>%s</code><br>'
                '如果有文件正被别的程序占用，会留到重启后再清。</div>'
                % html.escape(data_dir))
    page = (UNINSTALL_PAGE.replace("{{STEPS}}", "".join(rows))
            .replace("{{TITLE}}", title)
            .replace("{{SUB}}", sub)
            .replace("{{NOTE}}", note))
    body = page.encode("utf-8")

    srv = _MiniServer(body)
    _open_window("http://127.0.0.1:%d/" % srv.port, "520,680")
    srv.wait(180)


class _MiniServer:
    """只服务卸载结果页的临时 HTTP 服务，两个 POST 接口，用完就关。"""

    def __init__(self, body: bytes):
        import http.server
        self._body = body
        self._stop = False
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, code=200, ctype="text/plain; charset=utf-8"):
                data = b"ok"
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path.startswith("/favicon"):
                    data = favicon_bytes()
                    self.send_response(200 if data else 404)
                    self.send_header("Content-Type", "image/x-icon")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    if data:
                        self.wfile.write(data)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(outer._body)))
                self.end_headers()
                self.wfile.write(outer._body)

            def do_POST(self):
                # 这两个按钮以前是死的：open_path 只定义在 tray.py 里，
                # 这里直接 NameError（用户看到的"点了没反应"）。
                if self.path == "/open":
                    _open_folder(BASE_DIR)
                elif self.path == "/done":
                    outer._stop = True
                self._reply()

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def wait(self, seconds: float):
        end = time.time() + seconds
        while time.time() < end and not self._stop:
            time.sleep(0.2)
        try:
            self.httpd.shutdown()
        except Exception:
            pass


# 卸载时保留的条目。【发给我】已经废弃，但老机器上可能还留着用户的文件，
# 这里只做"别删用户东西"的保护；config.json 已移到 logs 里，随程序删除。
DATA_NAMES = ("收件箱", "文本", "发给我")


def _wipe_program_files(root: str, keep_data: bool):
    """删程序文件。返回删不掉的条目名（正在运行的 .bat、被占用的目录）。

    目录用 ignore_errors 递归删：先把里面能删的都删掉，最后卡在目录本身上，
    退出后由批处理补一刀，比整个 rmtree 抛异常留下一堆文件强。
    """
    failed = []
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return ["(unreadable)"]
    for name in entries:
        if keep_data and name in DATA_NAMES:
            continue
        fp = os.path.join(root, name)
        if os.path.isdir(fp):
            shutil.rmtree(fp, ignore_errors=True)
            if os.path.isdir(fp):
                failed.append(name)
            continue
        try:
            os.remove(fp)
        except Exception:
            failed.append(name)
    return failed


def _schedule_cleanup(leftovers, keep_data: bool, root: str, wait_path: str = "") -> None:
    """本进程退出后补刀：删掉刚才删不掉的残余。

    为什么必须有这一步：
      · exe 版 —— 正在运行的 exe 文件自己删不掉；
      · 脚本版 —— 正在运行的 卸载.bat / 安装.bat 删不掉，`_tools` 目录也删不掉
        （Windows 不允许删掉任何进程的当前目录）。
    批处理必须纯 ASCII（cmd 按 OEM 代码页读），所以里面一句中文都没有。
    """
    if not leftovers:
        return
    # 先写日志再生成批处理：不然这篇日志是批处理生成之后才出现的，会被漏掉
    boot_log("卸载收尾：留给批处理 %d 项" % len(leftovers))
    if not any(os.path.normcase(p) == os.path.normcase(BOOT_LOG) for p, _ in leftovers):
        leftovers = list(leftovers) + [(BOOT_LOG, False)]
    bat = os.path.join(tempfile.gettempdir(), "dtw_cleanup_%d.bat" % os.getpid())
    lines = [
        "@echo off",
        "rem generated by DropToWin uninstaller - deletes what we could not",
        "ping -n 3 127.0.0.1 >nul",
    ]
    if wait_path:
        # 边删边等：只有本批处理会删这个文件，等"它自己消失"会死循环
        lines += [
            ":wait",
            'del /f /q "%s" >nul 2>&1' % wait_path,
            'if exist "%s" goto wait' % wait_path,
        ]
    rest = [(p, d) for p, d in leftovers if not (wait_path and
                                                 os.path.normcase(p) == os.path.normcase(wait_path))]
    for path, is_dir in rest:
        lines.append(('rmdir /s /q "%s"' if is_dir else 'del /f /q "%s"') % path + " >nul 2>&1")
    lines.append("ping -n 2 127.0.0.1 >nul")
    for path, is_dir in rest:
        lines.append(('rmdir /s /q "%s"' if is_dir else 'del /f /q "%s"') % path + " >nul 2>&1")
    if not keep_data:
        lines.append('rmdir /s /q "%s" >nul 2>&1' % root)
    lines += ['del /f /q "%~f0" >nul 2>&1', "exit"]
    try:
        # 用 mbcs（中文系统就是 GBK）：cmd 也按这个代码页读 bat，
        # 而路径里可能有中文（比如 DropToWin-启动.log），写成 ascii 会直接抛异常
        with open(bat, "w", encoding="mbcs", errors="replace", newline="") as f:
            f.write("\r\n".join(lines) + "\r\n")
        _popen(["cmd.exe", "/c", bat],
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
               creationflags=(subprocess.DETACHED_PROCESS
                              | subprocess.CREATE_NEW_PROCESS_GROUP))
    except Exception as exc:                       # noqa: BLE001
        boot_log("卸载收尾失败：%r" % (exc,))



def do_uninstall(dry: bool = False, ui: bool = True, deep: bool = False) -> int:
    """卸载：关自启 → 停进程 →（可选）撤防火墙 → 删程序 → 交给退出后的批处理收尾。

    顺序不能反：先关自启再杀进程。全程不需要管理员：不删防火墙规则，
    杀进程用 TerminateProcess 而不是 taskkill（后者会被火绒当"调用系统进程"拦）。
    """
    tag = "[试运行] " if dry else ""
    steps = []
    boot_log("开始卸载：dry=%s ui=%s 目录=%s" % (dry, ui, HERE))

    def add(text, ok=True):
        steps.append((text, ok))
        try:
            print(tag + text)
        except Exception:
            pass

    def stage(name, fn, ok_text, fail_text):
        """每一步单独兜住：某一步炸了不能让后面的清理全不干。"""
        try:
            fn()
        except Exception as exc:                   # noqa: BLE001
            boot_log("卸载步骤失败 %s：%r" % (name, exc))
            add("%s（%s）" % (fail_text, exc), False)
            return False
        boot_log("卸载步骤完成 %s" % name)
        add(ok_text)
        return True

    # 程序根目录：脚本版的 HERE 是 _tools、安装版是 {app}\app，都要往上退一层。
    # 之前这里写成 HERE，结果脚本版卸载只清了 _tools 里面，外面的安装.bat、
    # 卸载.bat、使用说明.txt 一个没动 —— 用户看到的就是"卸载没删东西"。
    _base = os.path.basename(HERE).lower()
    root = os.path.dirname(HERE) if _base in ("_tools", "app") else HERE
    # 卸载只删程序和服务，收件箱/文本一律保留 —— 不给用户做选择题。
    keep_data = True

    had = False
    try:
        had = _run_key_get() != "" or any(
            os.path.exists(os.path.join(STARTUP_DIR, n))
            for n in ("DropToWin.lnk", "DropToWin.vbs"))
    except Exception as exc:                       # noqa: BLE001
        boot_log("读自启状态失败：%r" % (exc,))

    def _kill_autostart():
        _run_key_set(False)
        _drop_legacy_autostart()

    if dry:
        add("已关闭开机自启" if had else "没有开机自启，跳过")
    else:
        stage("autostart", _kill_autostart,
              "已关闭开机自启" if had else "没有开机自启，跳过",
              "关闭开机自启失败")

    victims = set()
    if not dry:
        try:
            victims.update(_pids_on_port(PORT))
            victims.update(_pids_on_port(8897))    # 脚本版 watchdog 的锁端口
            victims.update(_pids_running(HERE))
            # 自己和 onefile 启动器绝对不能杀：taskkill /T 会把我们也带走
            victims -= _self_pids()
        except Exception as exc:                   # noqa: BLE001
            boot_log("找进程失败：%r" % (exc,))

    def _kill_procs():
        for pid in sorted(victims):
            # 不用 taskkill：那是外部 exe，火绒会弹「程序调用系统进程」，
            # 用户点了阻止 → 进程还在 → 文件锁着 → 卸载残留。
            _terminate_pid(pid)

    if dry:
        add("后台进程：将结束 %d 个" % len(victims) if victims else "没有别的进程在跑")
    else:
        stage("kill", _kill_procs,
              "已结束 %d 个后台进程" % len(victims) if victims else "没有别的进程在跑",
              "结束进程失败")

    def _drop_rules():
        # 只有 --deep 会走到这里：一次 UAC，删完两条规则
        ok, why = _fwdrop_run()
        if not ok:
            raise RuntimeError(why)

    if deep:
        # 只有显式 --deep 才删规则：删规则需要管理员，会把"一路点下一步"变成
        # UAC + 火绒两个弹窗。留着完全无害 —— 规则按端口走，没有进程监听
        # 它就是一条死规则，重装还能直接复用。
        if dry:
            add("已撤销防火墙规则")
        else:
            stage("firewall", _drop_rules, "已撤销防火墙规则", "撤销防火墙规则失败")
    else:
        # 规则保留，但不再写进用户可见的文案 —— 卸载结果只说"端口已关闭"
        boot_log("防火墙规则保留（未删除）：%s" % FW_RULE)

    failed = []
    if dry:
        add("程序文件：将删除" if keep_data else "程序文件和数据：将全部删除")
    elif os.path.exists(os.path.join(root, ".git")):
        add("这是源码仓库（有 .git），程序文件没删，免得把代码删了", False)
    else:
        # 先把自己的工作目录挪出程序目录，否则 _tools 删不掉
        try:
            os.chdir(tempfile.gettempdir())
        except OSError:
            pass
        try:
            failed = _wipe_program_files(root, keep_data)
        except Exception as exc:                   # noqa: BLE001
            boot_log("删程序文件失败：%r" % (exc,))
            add("删除程序文件失败：%s" % exc, False)
        else:
            if failed:
                add("有 %d 项正在使用，退出后自动清理" % len(failed))
            else:
                add("已删除程序文件" if keep_data else "已删除程序文件和全部数据")

    if keep_data:
        add("你的文件都留着：%s" % BASE_DIR)
    else:
        add("文件和配置已一并删除")

    # ---------------- 自检：这四项过了才敢说"卸载完成"
    # 以前标题恒为"卸载完成"，即使 taskkill 被拦、文件全锁着也照样报成功 ——
    # 用户关掉窗口才发现什么都没删。现在用事实说话。
    leftovers = []
    for name in failed:
        fp = os.path.join(root, name)
        leftovers.append((fp, os.path.isdir(fp)))
    exe = _exe_path() if _COMPILED else ""
    if _COMPILED and not any(os.path.normcase(p) == os.path.normcase(exe)
                             for p, _ in leftovers):
        leftovers.append((exe, False))

    # ---------------- 自检：结果窗口只显示这四项（F1）
    # 执行过程照旧打控制台/写日志，但不再塞进结果窗口 —— 之前"已删除程序文件"
    # 和"程序文件已清理"说的是同一件事，9 行里有 4 行是重复的。
    checks = []
    ok_all = True
    if not dry:
        def check(text, ok, detail=""):
            nonlocal ok_all
            line = text + (("（%s）" % detail) if detail else "")
            checks.append((line, bool(ok)))
            try:
                print(tag + line)
            except Exception:                      # noqa: BLE001
                pass
            if not ok:
                ok_all = False
            return bool(ok)

        check("端口已关闭（%d 无监听）" % PORT, not _port_open(PORT))

        try:
            alive = sorted(set(_pids_running(HERE)) - _self_pids())
        except Exception:                          # noqa: BLE001
            alive = []
        check("后台进程已退出", not alive,
              ("还剩 %d 个" % len(alive)) if alive else "")

        try:
            auto_off = _run_key_get() == ""
        except Exception:                          # noqa: BLE001
            auto_off = False
        check("开机自启已移除", auto_off)

        pending = set(failed)
        try:
            rest = [n for n in os.listdir(root)
                    if n not in DATA_NAMES and n not in pending]
        except OSError:
            rest = []
        check("程序文件已清理", not rest,
              ("还剩：" + "、".join(rest[:4])) if rest else
              (("%d 项退出后删除" % len(pending)) if pending else ""))

        if os.path.exists(os.path.join(root, ".git")):
            check("程序文件没删（这是源码仓库）", False)

    print()
    print("=" * 46)
    print("  卸载完成" if (not dry and ok_all) else
          ("  试运行结束，什么都没改" if dry else "  卸载未完成，看下面的清单"))
    print("=" * 46)
    if keep_data:
        print("  文件和配置在：%s" % BASE_DIR)

    if ui and not dry:
        try:
            # 只把四项自检给用户看；数据目录用 BASE_DIR（py 版可能自定义到别处）
            _uninstall_window(checks, BASE_DIR, keep_data, ok_all)
        except Exception as exc:
            print("  弹结果窗口失败：%s" % exc)

    if not dry:
        # 窗口关掉之后再补刀：批处理等本进程退出，再删掉刚才删不掉的残余
        # （exe 版是自己那个 exe；脚本版是正在跑的 .bat 和 _tools 目录）
        if _COMPILED:
            _schedule_cleanup(leftovers, keep_data, root, wait_path=exe)
        else:
            _schedule_cleanup(leftovers, keep_data, root)
    return 0


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


_DPI_READY = False


def _ensure_dpi_aware():
    """声明 DPI 感知，只做一次。不声明的话所有度量都是被缩放过的逻辑值。"""
    global _DPI_READY
    if _DPI_READY:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    _DPI_READY = True


def _work_area():
    """屏幕工作区（已排除任务栏），返回 (left, top, width, height)，物理像素。"""
    _ensure_dpi_aware()
    rc = _RECT()
    try:
        ok = ctypes.windll.user32.SystemParametersInfoW(
            0x0030, 0, ctypes.byref(rc), 0)              # SPI_GETWORKAREA
    except Exception:
        return None
    if not ok:
        return None
    w, h = rc.right - rc.left, rc.bottom - rc.top
    if w <= 0 or h <= 0:
        return None
    return rc.left, rc.top, w, h


def _dpi_scale() -> float:
    """系统缩放比例（125% → 1.25）。取不到就当 1.0，最坏是稍微偏一点。"""
    _ensure_dpi_aware()
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
        if dpi:
            return dpi / 96.0
    except Exception:
        pass
    try:
        hdc = ctypes.windll.user32.GetDC(None)
        dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)   # LOGPIXELSX
        ctypes.windll.user32.ReleaseDC(None, hdc)
        if dpi:
            return dpi / 96.0
    except Exception:
        pass
    return 1.0


def _window_center(size: str):
    """把 "560,600" 换算成居中摆放的左上角坐标。算不出来就返回 None。

    单位坑（实测踩了）：Edge/Chrome 的 --window-size 和 --window-position 收的是
    **DIP（逻辑像素）**，不是物理像素。125% 缩放下把物理坐标直接递进去，
    窗口会跑到 1.25 倍的位置（给 680 结果落在 850），看着就是不居中。
    所以这里先把工作区换算成 DIP，再算中心。
    """
    try:
        w, h = [int(float(x)) for x in str(size).split(",")[:2]]
    except Exception:
        return None
    wa = _work_area()
    if not wa:
        return None
    left, top, aw, ah = wa                       # 物理像素
    s = _dpi_scale() or 1.0
    left, top, aw, ah = left / s, top / s, aw / s, ah / s
    x = int(round(left + max(0.0, (aw - w) / 2.0)))
    y = int(round(top + max(0.0, (ah - h) / 2.0)))
    return x, y


def _open_window(url: str, size: str = "560,900", title_hint: str = "") -> bool:
    """用 Edge/Chrome 的 app 模式开一个没有地址栏的窗口，看起来就像自己弹的。
    找不到浏览器就退回默认浏览器（会带地址栏，但至少能看）。

    title_hint：窗口标题里的关键字。给了就起个线程去把它抢到前台 ——
    Popen 只负责"开"，不负责"顶到最前"，那是两件事。
    """
    # 必须用独立的配置目录：Edge 已经有进程在跑时，新命令会被转发给那个进程，
    # --window-size 直接被吞掉（实测 1050×804）。放在 DropToWinCache 而不是安装目录，
    # 是因为安装目录会被覆盖升级/整体删除，profile 混在里面既会被锁又清不干净。
    prof = os.path.join(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(),
                        "DropToWinCache", "app-window")
    try:
        os.makedirs(prof, exist_ok=True)
    except OSError:
        prof = ""
    for exe in (
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), r"Microsoft\Edge\Application\msedge.exe"),
        os.path.join(os.environ.get("PROGRAMFILES", ""), r"Microsoft\Edge\Application\msedge.exe"),
        os.path.join(os.environ.get("PROGRAMFILES", ""), r"Google\Chrome\Application\chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), r"Google\Chrome\Application\chrome.exe"),
    ):
        if exe and os.path.isfile(exe):
            # 不走系统代理：开了 Clash/公司代理时，127.0.0.1 也可能被劫走
            args = [exe, "--no-proxy-server"]
            if prof:
                # 全新 profile 第一次会弹 Edge 的欢迎页，压在向导窗口上面。
                # 先用无头模式跑一次把它初始化掉，之后就不会再出现。
                mark = os.path.join(prof, ".dtw_warm")
                if not os.path.exists(mark):
                    try:
                        _spawn(
                            [exe, "--headless=new", "--disable-gpu",
                             "--user-data-dir=" + prof, "--no-first-run",
                             "--virtual-time-budget=1200", "about:blank"],
                            timeout=40)
                        with open(mark, "w", encoding="utf-8") as f:
                            f.write("1")
                    except Exception:
                        pass
                args += ["--user-data-dir=" + prof, "--no-first-run",
                         "--no-default-browser-check"]
            args += [f"--app={url}", f"--window-size={size}"]
            # 居中：只给尺寸的话 Edge 会扔在左上角，看着像自己乱弹的广告窗口。
            pos = _window_center(size)
            if pos:
                args.append("--window-position=%d,%d" % pos)
            try:
                _popen(args)
                if title_hint:
                    threading.Thread(target=_activate_window_titled,
                                     args=(title_hint,), daemon=True).start()
                return True
            except Exception:
                continue
    try:
        os.startfile(url)  # 没有 Edge/Chrome 就交给默认浏览器
        return True
    except Exception as exc:
        print(f"  打开页面失败：{exc}，请手动访问 {url}")
        return False


def _open_setup(ip: str, port: int):
    # 同样走回环：配置页是给电脑看的，没必要经过局域网/TUN
    return _open_window(f"http://127.0.0.1:{port}/setup", "560,900", "随手传")


def _wizard_size() -> str:
    """610 宽；高度 690，屏幕装不下时按可用高度收紧（小屏仍能滚动看全）。"""
    try:
        h = int(ctypes.windll.user32.GetSystemMetrics(1))
    except Exception:                              # noqa: BLE001
        h = 1080
    return "610,%d" % max(600, min(690, h - 80))


def _open_wizard(ip: str = "", port: int = 0, lang: str = ""):
    """新手向导。窗口大小按最长那一步定，四步都放得下、不出滚动条。

    窗口**永远走 127.0.0.1**：开 TUN/系统代理时，用 198.18.x 或 LAN IP 都可能被
    代理接管（实测 502）。页面里的二维码是服务端按 lan_ip() 渲染的，手机扫到的
    仍然是真实局域网地址。
    """
    port = port or PORT
    url = f"http://127.0.0.1:{port}/welcome"
    if lang.lower().startswith("en"):
        url += "?lang=en"
    boot_log("打开向导：" + url)
    return _open_window(url, _wizard_size(), "配置向导")


# ---------------------------------------------------------------- 托盘宿主

class _TrayHost:
    """把服务自己的东西交给 tray.py。exe 版托盘就靠这个接进来的。"""

    title = "随手传 · DropToWin"

    def __init__(self):
        self.port = PORT
        self.version = VERSION
        self.base_dir = BASE_DIR
        self.inbox_dir = INBOX_DIR
        self.log_path = LOG_PATH

    @staticmethod
    def qr_matrix(text):
        return _qr_matrix(text)

    def lan_ip(self):
        """托盘面板/二维码用的地址：和主程序同一套 TUN 规避逻辑。"""
        return lan_ip()

    def phone_seen(self):
        """有没有手机成功访问过。用来把"服务就绪"和"手机已连"分开显示。"""
        return bool(_FW.get("phone_ip"))

    def probe(self):
        s = socket.socket()
        s.settimeout(1.5)
        try:
            return s.connect_ex(("127.0.0.1", PORT)) == 0
        finally:
            s.close()

    def restart_service(self):
        """单进程版的重启 = 把自己换掉。

        先起一个新进程（它会等端口释放），然后当前进程直接退场。
        不走 os.exec，是因为 Windows 上没法原地替换正在运行的 exe。
        """
        try:
            if _COMPILED:
                cmd = [_exe_path()]
            else:
                cmd = [sys.executable, os.path.abspath(__file__)]
            cmd += [a for a in sys.argv[1:] if a not in ("--restarting",)]
            cmd.append("--restarting")
            subprocess.Popen(
                cmd, cwd=HERE, close_fds=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=(subprocess.DETACHED_PROCESS
                               | subprocess.CREATE_NEW_PROCESS_GROUP),
            )
        except Exception as exc:
            print(f"  重启失败: {exc}")
            return False
        threading.Timer(0.3, lambda: os._exit(0)).start()
        return True

    def autostart_enabled(self):
        return _run_key_get() != ""

    def set_autostart(self, on):
        """exe 版写 HKCU\\...\\Run。

        以前用 PowerShell 建启动文件夹快捷方式，实测在打包后的 exe 里直接失败
        （PowerShell 起不来，异常被吞），用户看到的就是"勾不上"。注册表这条路
        不用起进程、不用提权、不会被安全软件当脚本拦，最稳。
        """
        ok = _run_key_set(on)
        if not on:
            _drop_legacy_autostart()          # 顺手清掉老版本留下的 .lnk/.vbs
        return ok

    def open_wizard(self):
        return _open_wizard()

    def net_ok(self):
        """托盘问的是「手机能不能连上」，读防火墙缓存就行，毫秒级。
        以前这里没实现，tray 里 hasattr 判断直接为假 —— 面板永远绿着，
        那条「手机连不上？」的提示从来没出现过（问题 3）。"""
        return firewall_state()

    def fix_firewall(self):
        ok, detail, _hint = allow_firewall()
        self.fw_last_detail = detail          # 托盘把它写进气泡，别只说"失败了"
        boot_log("托盘修复防火墙：%s（%s）" % ("成功" if ok else "失败", detail))
        return ok

    def quit_all(self):
        # 单进程：托盘就是服务，退托盘等于停服务
        threading.Timer(0.3, lambda: os._exit(0)).start()


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "DropToWin"
STARTUP_DIR = os.path.join(os.environ.get("APPDATA", ""),
                           r"Microsoft\Windows\Start Menu\Programs\Startup")


def _autostart_cmd() -> str:
    """写进 Run 键的命令行。带 --quiet：开机时只起服务，不弹浏览器。

    必须用 _exe_path()，不能用 sys.executable —— 打包后那是个临时目录里的
    python.exe，重启就没了，自启等于没设。
    """
    if _COMPILED:
        return '"%s" --quiet' % _exe_path()
    return '"%s" "%s" --quiet' % (sys.executable, os.path.abspath(__file__))


def _run_key_get() -> str:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            v, _ = winreg.QueryValueEx(k, RUN_VALUE)
            return str(v or "")
    except OSError:
        return ""


def _run_key_set(on: bool) -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, _autostart_cmd())
            else:
                try:
                    winreg.DeleteValue(k, RUN_VALUE)
                except FileNotFoundError:
                    pass
        return True
    except FileNotFoundError:
        return True          # 键不存在，等于本来就没有自启
    except Exception as exc:                       # noqa: BLE001
        boot_log("写开机自启失败：%r" % (exc,))
        return False


def _drop_legacy_autostart() -> None:
    """老版本用启动文件夹放 .lnk/.vbs，升级后要一起清掉，不然开机会起两份。"""
    for name in ("DropToWin.lnk", "DropToWin.vbs"):
        fp = os.path.join(STARTUP_DIR, name)
        if os.path.isfile(fp):
            try:
                os.remove(fp)
            except OSError:
                pass


def _wake_existing() -> bool:
    """8899 上已经有实例在跑？把它的面板叫出来，返回 True 让本进程退出。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/wake",
                                    timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def _bind_server(timeout: float = 12.0):
    """绑端口。刚重启时上一个进程可能还没完全放手，给它一点时间。"""
    end = time.time() + timeout
    while True:
        try:
            return Server(("0.0.0.0", PORT), Handler)
        except OSError:
            if time.time() > end:
                raise
            time.sleep(0.4)


def _port_open(port: int) -> bool:
    s = socket.socket()
    s.settimeout(0.4)
    try:
        return s.connect_ex(("127.0.0.1", int(port))) == 0
    finally:
        s.close()


def _terminate_pid(pid: int) -> bool:
    """用 TerminateProcess 结束进程。

    不走 taskkill：那是个外部 exe，火绒的「程序调用系统进程」规则会拦，
    而这一拦，卸载就变成"进程还在 → 文件锁着 → 卸不干净"。
    """
    try:
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.argtypes = [ctypes.c_uint, ctypes.c_bool, ctypes.c_uint]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        k32.TerminateProcess.restype = ctypes.c_bool
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_bool
        h = k32.OpenProcess(0x0001, False, int(pid))   # PROCESS_TERMINATE
        if not h:
            return False
        try:
            return bool(k32.TerminateProcess(h, 1))
        finally:
            k32.CloseHandle(h)
    except Exception as exc:                       # noqa: BLE001
        boot_log("结束进程 %s 失败：%r" % (pid, exc))
        return False


def do_stop() -> int:
    """让正在跑的实例干净退出。安装 / 升级 / 卸载都走这里。

    顺序：先请求 /api/quit（它会连带把托盘一起退掉）→ 等端口释放 →
    还没退就 TerminateProcess。全程不调用 taskkill / powershell。
    """
    boot_log("--stop：请求退出")
    try:
        urllib.request.urlopen("http://127.0.0.1:%d/api/quit" % PORT,
                               timeout=2).read()
    except Exception:
        pass
    end = time.time() + 6
    while time.time() < end:
        if not _port_open(PORT):
            break
        time.sleep(0.3)
    left = []
    if _port_open(PORT):
        left += _pids_on_port(PORT)
    if _port_open(8897):
        left += _pids_on_port(8897)                # 脚本版 watchdog 的锁端口
    for pid in set(left):
        if pid and pid != os.getpid():
            boot_log("--stop：结束 pid=%s" % pid)
            _terminate_pid(pid)
    return 0


def main():
    boot_log("--- 启动 --- 编译版=%s 端口=%d 目录=%s 参数=%s"
             % (_COMPILED, PORT, HERE, " ".join(sys.argv[1:]) or "(无)"))
    _load_sync_state()
    # 只读 config.json 里上次的防火墙结论 —— 启动阶段绝不调用 netsh。
    # （1.0.4 在这里起了个每 30 秒跑 netsh 的线程，正是火绒反复弹窗的来源。）
    _fw_init()

    ip = lan_ip()
    quiet = "--quiet" in sys.argv
    restarting = "--restarting" in sys.argv
    boot_log("局域网地址=%s 数据目录=%s" % (ip, BASE_DIR))

    # 已经在跑了：把已有实例的面板唤起来，自己悄悄退场。
    # 不这么做的话，用户再双击一次 exe 就是「端口被占 → 进程直接死」，看着像没反应。
    if not restarting and _wake_existing():
        # 例外：刚装完第一次双击，用户要看的是配置向导。
        # 原来这里直接 return —— 只要服务已经在跑（开机自启、上次没退），
        # 向导就永远弹不出来，表现就是"有时候装了没反应"。
        if not quiet and not os.path.exists(WELCOMED):
            boot_log("已有实例在跑，但还没看过向导，补弹一次")
            threading.Timer(0.5, lambda: _open_wizard_then_mark(ip, PORT)).start()
        else:
            boot_log("已有实例在跑，唤出它的面板后退出")
        return

    print("=" * 52)
    print(f"  局域网互传服务 v{VERSION} 已启动")
    print("=" * 52)
    print(f"  手机浏览器打开:  http://{ip}:{PORT}/setup")
    print(f"  共享目录:        {BASE_DIR}")
    print(f"  收件箱:          {INBOX_DIR}")
    # 装没装可选依赖，看这一行就知道；没装也不用管，其他功能都正常
    if not HEIC_SUPPORT:
        heic = "关（未装 pillow-heif，HEIC 原样保留）"
    elif not CFG.get("heic_to_jpg", True):
        heic = "关（config.json 里 heic_to_jpg 为 false）"
    else:
        heic = "开"
    print(f"  HEIC→JPG:        {heic}")
    print("  停止: Ctrl+C")
    print("=" * 52)

    try:
        httpd = _bind_server()
    except Exception as exc:
        boot_log("绑定端口 %d 失败：%r" % (PORT, exc))
        # 双击启动时没有控制台，raise 出去就是"什么都没发生"。
        # 这里必须把原因说出来，否则用户只会以为软件坏了。
        try:
            ctypes.windll.user32.MessageBoxW(
                None,
                "端口 %d 被别的程序占用了（最常见的是上一个 DropToWin 没退干净）。\n\n"
                "可以：\n"
                "1. 等 10 秒再双击一次\n"
                "2. 在任务管理器里结束 DropToWin.exe 再试\n"
                "3. 重启电脑\n\n"
                "详细记录：\n%s" % (PORT, BOOT_LOG),
                "随手传 · 启动失败", 0x10)
        except Exception:                          # noqa: BLE001
            pass
        raise
    boot_log("端口 %d 已绑定" % PORT)

    # 托盘。
    # 只有 exe 版才在这里起：exe 是单进程，没有 watchdog，它自己就是那个常驻的东西。
    # 脚本版的常驻进程是 watchdog.py，托盘归它管 —— 两边都起的话任务栏会冒出
    # 两个图标，用户不知道点哪个。
    boot_log("托盘开始初始化")
    if _COMPILED:
        try:
            import tray
            threading.Thread(target=tray.run, args=(_TrayHost(),), daemon=True).start()
            boot_log("托盘线程已启动")
        except Exception as exc:
            boot_log("托盘不可用：%r" % (exc,))
            print(f"  托盘不可用: {exc}")

    # 首次运行直接弹向导：新装的人不知道接下来干什么，得有人领着走一遍。
    # 看过一次就写标记，之后开机自启不再打扰；想重看走托盘里的「?」。
    if not quiet and not restarting:
        if not os.path.exists(WELCOMED):
            # 首次运行默认开自启：新用户最容易犯的错就是关机后忘了双击，
            # 第二天以为软件坏了。想关就在面板里取消勾选。
            if _COMPILED:
                ok = _TrayHost().set_autostart(True)
                boot_log("首次运行，写开机自启：%s" % ("成功" if ok else "失败"))
                if not ok:
                    print("  开机自启没设上（不影响使用，面板里可以再勾）")
            threading.Timer(0.8, lambda: _open_wizard_then_mark(ip, PORT)).start()
            boot_log("首次运行，1 秒后打开向导")

    try:
        with httpd:
            httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")


def do_selftest(ui: bool = True) -> int:
    """打包后自检：把「只有 exe 才会坏的那几样」挨个跑一遍。

    用法：`DropToWin.exe --selftest`（加 `--no-ui` 不弹窗）。
    刻意不碰托盘和浏览器，所以可以无人值守跑。结果同时写进 启动.log，
    出问题时把日志发过来就行，不用猜。
    """
    boot_log("=== 自检开始 v%s 编译版=%s ===" % (VERSION, _COMPILED))
    rows = []

    def chk(name, fn):
        try:
            ok, detail = fn()
        except Exception as exc:                   # noqa: BLE001
            ok, detail = False, "%r" % (exc,)
        rows.append((name, bool(ok), detail))
        boot_log("自检 %-14s %s  %s" % (name, "通过" if ok else "失败", detail))

    def _child():
        # 这条专抓「从资源管理器双击 → 没有控制台 → 子进程句柄无效」。
        # 用 cmd echo，不碰 netsh：netsh 会触发火绒「调用系统进程」弹窗，
        # 自检不该反过来吓用户。
        r = _spawn(["cmd.exe", "/c", "echo ok"], timeout=10)
        return (r.returncode == 0 and b"ok" in (r.stdout or b"")), \
            "cmd rc=%d，%d 字节输出" % (r.returncode, len(r.stdout or b""))

    def _fw():
        # 自检**不探测**（探测=起 netsh=弹窗）。只报告 config 里的结论。
        st = _FW["state"]
        if st is True:
            return True, "记录：已放行（%s）" % _FW["detail"]
        if st is False:
            return True, "记录：没放行（%s）" % _FW["detail"]
        return True, "未验证（不影响使用；启动不探测）"

    def _port():
        s = socket.socket()
        try:
            s.bind(("0.0.0.0", PORT))
            return True, "端口 %d 空闲" % PORT
        except OSError:
            owners = _pids_on_port(PORT)
            return bool(owners), "端口被占用（pid=%s，应该就是正在跑的服务）" % owners
        finally:
            s.close()

    def _page():
        html = render_wizard_page(lan_ip(), PORT)
        return len(html) > 2000 and "配置向导" in html, "%d 字节" % len(html)

    def _qr():
        svg = qr_svg("http://%s:%d/" % (lan_ip(), PORT))
        return "<svg" in svg, "%d 字节" % len(svg)

    def _log():
        return os.path.isfile(BOOT_LOG), BOOT_LOG

    def _paths():
        ok = os.path.isdir(BASE_DIR) and all(os.path.isdir(d) for d in SHARE_DIRS)
        return ok, "程序目录=%s 数据目录=%s 日志=%s" % (HERE, BASE_DIR, LOG_DIR)

    def _autostart():
        try:
            cmd = _run_key_get()
        except Exception:                          # noqa: BLE001
            cmd = ""
        if not cmd:
            return True, "没有设置自启（跳过）"
        m = re.search(r'"([^"]+\.exe)"', cmd) or re.search(r"(\S+\.exe)", cmd)
        path = m.group(1) if m else ""
        return (bool(path) and os.path.isfile(path)), "指向 %s" % (path or cmd)

    chk("子进程", _child)
    chk("防火墙探测", _fw)
    chk("端口", _port)
    chk("向导页面", _page)
    chk("二维码", _qr)
    chk("写日志", _log)
    chk("目录", _paths)
    chk("自启路径", _autostart)

    passed = sum(1 for _, ok, _ in rows if ok)
    total = len(rows)
    head = "自检通过 %d/%d" % (passed, total)
    boot_log("=== 自检结束：%s ===" % head)
    print()
    print("=" * 46)
    print("  " + head)
    print("=" * 46)
    for name, ok, detail in rows:
        print("  [%s] %-12s %s" % ("OK" if ok else "!!", name, detail))

    if ui:
        body = "\n".join("%s %s：%s" % ("✓" if ok else "✗", n, d)
                         for n, ok, d in rows)
        try:
            ctypes.windll.user32.MessageBoxW(
                None, head + "\n\n" + body + "\n\n详细记录：\n" + BOOT_LOG,
                "随手传 · 自检",
                0x40 if passed == total else 0x30)
        except Exception:
            pass
    return 0 if passed == total else 1


if __name__ == "__main__":
    # 给安装脚本用：python droptowin.py --qr "http://<ip>:8899/setup"
    if len(sys.argv) >= 3 and sys.argv[1] == "--qr":
        qr_print(sys.argv[2])
    # 给安装脚本用：把新手向导弹成窗口（和 exe 双击时一致的形态）
    if len(sys.argv) >= 2 and sys.argv[1] == "--open-wizard":
        _open_wizard(lang=(sys.argv[2] if len(sys.argv) > 2 else ""))
    elif len(sys.argv) >= 2 and sys.argv[1] == "--restart":
        # 给「重启服务.vbs」/ 安装脚本用
        sys.exit(do_restart())
    elif len(sys.argv) >= 2 and sys.argv[1] == "--fwcheck":
        # 唯一会主动跑 netsh 的入口：用户/支持人员显式要求"查一下"。
        # 平时启动、健康检查、托盘都不会调它。
        st, detail = _probe_firewall()
        print("防火墙：%s  %s" % ("已放行" if st is True else
                                  ("没放行" if st is False else "查不到"), detail))
        sys.exit(0 if st is not None else 1)
    elif len(sys.argv) >= 2 and sys.argv[1] == "--selftest":
        # 打包后自检：专抓"只有 exe 才会坏"的几类问题
        sys.exit(do_selftest(ui="--no-ui" not in sys.argv))
    elif len(sys.argv) >= 2 and sys.argv[1] == "--cleanup-autostart":
        sys.exit(do_cleanup_autostart())
    elif len(sys.argv) >= 2 and sys.argv[1] == "--first-run":
        # 脚本版安装器用：打开四步向导，成功才写 .welcomed
        sys.exit(0 if _open_wizard_then_mark(lan_ip(), PORT) else 1)
    elif len(sys.argv) >= 2 and sys.argv[1] == "--fwdrop":
        # D2 版卸载：只删防火墙规则（一次 UAC）
        sys.exit(do_fwdrop())
    elif len(sys.argv) >= 2 and sys.argv[1] == "--stop":
        # 安装 / 升级 / 卸载都先调这个：不 taskkill、不弹火绒
        sys.exit(do_stop())
    elif len(sys.argv) >= 2 and sys.argv[1] == "--uninstall":
        # 卸载失败绝不能静默：exe 没有控制台，异常栈谁都看不见，只表现为
        # "点了卸载，然后什么都没有"。所以异常写日志 + 弹窗。
        try:
            code = do_uninstall(dry="--dry-run" in sys.argv,
                                ui="--no-ui" not in sys.argv,
                                deep="--deep" in sys.argv)
        except Exception:
            import traceback
            tb = traceback.format_exc()
            boot_log("卸载失败：\n" + tb)
            try:
                ctypes.windll.user32.MessageBoxW(
                    None, "卸载时出错了：\n\n" + tb[-700:], "随手传 · 卸载失败", 0x10)
            except Exception:
                pass
            code = 1
        sys.exit(code)
    # 排查「窗口复用不生效」用：列出资源管理器窗口和它们所在的文件夹
    elif len(sys.argv) >= 3 and sys.argv[1] == "--check-windows":
        folder = sys.argv[2]
        print("目标文件夹:", _norm_path(folder))
        try:
            app = _shell()
            wins = app.get("Windows")
            total = wins.get("Count") or 0
            print("资源管理器窗口数:", total)
            for i in range(total):
                try:
                    w = wins.call("Item", i)
                    doc = w.get("Document")
                    got = _window_folder(w, doc) if doc else ""
                    print(f"  [{i}] hwnd={w.get('HWND')} 路径={got!r} 归一化={_norm_path(got)!r}")
                except Exception as exc:
                    print(f"  [{i}] 读取失败: {exc}")
            hit = _find_window_for(folder)
            print("是否命中:", "是" if hit else "否")
        except Exception as exc:
            print("COM 不可用:", exc)
    else:
        try:
            main()
        except SystemExit:
            raise
        except BaseException as exc:
            import traceback
            boot_log("启动失败：%r" % (exc,))
            boot_log(traceback.format_exc())
            raise
