# -*- coding: utf-8 -*-
"""DropToWin（随手传）托盘：状态图标 + 左键面板 + 右键菜单。

纯 ctypes 调 user32 / gdi32 / shell32，**不引任何第三方依赖** —— 脚本版用户
可能只装了 Pillow（服务本身要），没有 pystray / pywin32。代价是消息循环、
自绘面板、托盘右键菜单都得自己写。

对外只暴露两个东西：
    class Host   调用方继承它，提供端口/版本/路径和几个动作
    run(host)    建窗口、加图标、进消息循环（阻塞，直到退出）

几个必须记住的坑（都是踩出来的）：
  * 所有 user32 函数都要设 argtypes，64 位句柄不声明会被截断成 32 位，
    调用静默失败、看不出报错。
  * 资源管理器重启后会发 TaskbarCreated 广播，不处理的话图标凭空消失。
  * 进程不声明 DPI 感知，125%/150% 缩放下整个面板会发虚。
  * 托盘只能活在常驻进程里，所以这个模块是给 watchdog.py 用的。
"""

import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from ctypes import wintypes as wt

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

# ------------------------------------------------------------------ 常量

WM_APP = 0x8000
WM_TRAY = WM_APP + 1          # 托盘图标回调
WM_PROBE = WM_APP + 2         # 探测线程 -> UI 线程
WM_UPDATE = WM_APP + 3        # 检查更新线程 -> UI 线程
WM_DLPROG = WM_APP + 4        # 下载线程 -> UI 线程
WM_DLDONE = WM_APP + 5
WM_WAKE = WM_APP + 6          # 别的进程（或网页）要求把面板弹出来
WM_NET = WM_APP + 7           # 防火墙状态变了，面板要增减那条提示

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_PAINT = 0x000F
WM_SIZE = 0x0005
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_KILLFOCUS = 0x0008
WM_KEYDOWN = 0x0100
WM_ACTIVATE = 0x0006
WM_NCHITTEST = 0x0084
WM_NULL = 0x0000

NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2
NIF_MESSAGE = 0x01
NIF_ICON = 0x02
NIF_TIP = 0x04
NIF_INFO = 0x10

NIIF_INFO = 0x01
NIIF_WARNING = 0x02
NIIF_ERROR = 0x03

MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
TPM_RIGHTBUTTON = 0x0002
TPM_BOTTOMALIGN = 0x0020
TPM_LEFTALIGN = 0x0000
TPM_RETURNCMD = 0x0100   # 没这个，返回值不是菜单项 ID，点了等于没点

SW_HIDE = 0
SW_SHOWNA = 8
SW_SHOWNORMAL = 1

DIB_RGB_COLORS = 0
PS_SOLID = 0
PS_NULL = 8
NULL_BRUSH = 5
TRANSPARENT = 1

DT_LEFT = 0x0000
DT_RIGHT = 0x0002
DT_CENTER = 0x0001
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020
DT_END_ELLIPSIS = 0x8000
DT_TOP = 0x0000

MB_OK = 0x0
MB_OKCANCEL = 0x1
MB_ICONQUESTION = 0x20
MB_TOPMOST = 0x40000
IDOK = 1
IDCANCEL = 2

GW_OWNER = 4
PROCESS_TERMINATE = 0x0001

MONITOR_DEFAULTTONEAREST = 2

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# 检查更新的地址。仓库是写死的 —— 托盘是跟着某一个 fork 走的，
# 让用户改地址反而多一个出错的地方。
GH_API = "https://api.github.com/repos/aichixiaojuzi/droptowin/releases/latest"
GH_PAGE = "https://github.com/aichixiaojuzi/droptowin/releases/latest"
UA = "DropToWin-Updater"

# 配色（跟设计稿一致，别随手改）
C_BG = (255, 255, 255)
C_BORDER = (228, 228, 226)
C_TEXT = (44, 44, 42)
C_MUTED = (136, 135, 128)
C_HINT = (180, 178, 169)
C_BLUE = (24, 95, 165)
C_BLUE_DARK = (12, 68, 124)
C_BLUE_BG = (230, 241, 251)
C_CHIP = (245, 245, 243)
C_DIV = (239, 239, 237)
C_HOVER = (245, 245, 243)
C_PRESS = (226, 226, 222)
C_WARN_BG = (253, 246, 232)
C_WARN_BD = (240, 224, 190)
C_WARN_TX = (146, 88, 12)
C_RED = (163, 45, 45)
C_GREEN = (99, 153, 34)
C_AMBER = (186, 117, 23)
C_GRAY = (180, 178, 169)


def rgb(t):
    """(r,g,b) -> COLORREF（0x00BBGGRR，注意是反的）"""
    return t[0] | (t[1] << 8) | (t[2] << 16)


# ------------------------------------------------------------------ 结构体

class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", ctypes.c_void_p),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", ctypes.c_void_p),
        ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256),
        ("uVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", ctypes.c_void_p),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wt.BOOL),
        ("xHotspot", wt.DWORD),
        ("yHotspot", wt.DWORD),
        ("hbmMask", ctypes.c_void_p),
        ("hbmColor", ctypes.c_void_p),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", ctypes.c_void_p),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
    ]


class PAINTSTRUCT(ctypes.Structure):
    """wintypes 里没有这个，得自己声明。"""
    _fields_ = [
        ("hdc", ctypes.c_void_p),
        ("fErase", wt.BOOL),
        ("rcPaint", wt.RECT),
        ("fRestore", wt.BOOL),
        ("fIncUpdate", wt.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, wt.UINT,
                             wt.WPARAM, wt.LPARAM)

# ------------------------------------------------------------------ API 声明
# 全部手写 argtypes。少写一个，64 位下就是静默失败。

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

_HP = ctypes.c_void_p

user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wt.WORD
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, _HP, _HP, _HP, _HP]
user32.CreateWindowExW.restype = _HP
user32.DefWindowProcW.argtypes = [_HP, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DestroyWindow.argtypes = [_HP]
user32.ShowWindow.argtypes = [_HP, ctypes.c_int]
user32.IsWindowVisible.argtypes = [_HP]
user32.SetForegroundWindow.argtypes = [_HP]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), _HP, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.PostMessageW.argtypes = [_HP, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
user32.MonitorFromPoint.restype = _HP
user32.GetMonitorInfoW.argtypes = [_HP, ctypes.POINTER(MONITORINFO)]
user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
user32.RegisterWindowMessageW.restype = wt.UINT
user32.SetWindowPos.argtypes = [_HP, _HP, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wt.UINT]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.LoadCursorW.argtypes = [_HP, _HP]
user32.LoadCursorW.restype = _HP
user32.SetWindowRgn.argtypes = [_HP, _HP, wt.BOOL]
user32.MessageBoxW.argtypes = [_HP, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
user32.CreatePopupMenu.restype = _HP
user32.AppendMenuW.argtypes = [_HP, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.TrackPopupMenu.argtypes = [_HP, wt.UINT, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, _HP, _HP]
user32.DestroyMenu.argtypes = [_HP]
user32.SetCapture.argtypes = [_HP]
user32.SetCapture.restype = _HP
user32.ReleaseCapture.argtypes = []
user32.SetTimer.argtypes = [_HP, ctypes.c_size_t, wt.UINT, _HP]
user32.KillTimer.argtypes = [_HP, ctypes.c_size_t]
user32.InvalidateRect.argtypes = [_HP, ctypes.POINTER(wt.RECT), wt.BOOL]
user32.BeginPaint.argtypes = [_HP, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = _HP
user32.EndPaint.argtypes = [_HP, ctypes.POINTER(PAINTSTRUCT)]
user32.GetClientRect.argtypes = [_HP, ctypes.POINTER(wt.RECT)]
user32.FillRect.argtypes = [_HP, ctypes.POINTER(wt.RECT), _HP]
user32.GetDC.argtypes = [_HP]
user32.GetDC.restype = _HP
user32.ReleaseDC.argtypes = [_HP, _HP]
user32.GetDpiForSystem.restype = wt.UINT
user32.GetDpiForWindow.argtypes = [_HP]
user32.GetDpiForWindow.restype = wt.UINT
user32.SetProcessDPIAware.restype = wt.BOOL
user32.DrawTextW.argtypes = [_HP, wt.LPCWSTR, ctypes.c_int,
                             ctypes.POINTER(wt.RECT), wt.UINT]
user32.DrawTextW.restype = ctypes.c_int
user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
user32.CreateIconIndirect.restype = _HP
user32.DestroyIcon.argtypes = [_HP]

gdi32.CreateSolidBrush.argtypes = [wt.DWORD]
gdi32.CreateSolidBrush.restype = _HP
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wt.DWORD]
gdi32.CreatePen.restype = _HP
gdi32.SelectObject.argtypes = [_HP, _HP]
gdi32.SelectObject.restype = _HP
gdi32.DeleteObject.argtypes = [_HP]
gdi32.DeleteDC.argtypes = [_HP]
gdi32.CreateCompatibleDC.argtypes = [_HP]
gdi32.CreateCompatibleDC.restype = _HP
gdi32.CreateCompatibleBitmap.argtypes = [_HP, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = _HP
gdi32.CreateDIBSection.argtypes = [_HP, ctypes.POINTER(BITMAPINFO), wt.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), _HP, wt.DWORD]
gdi32.CreateDIBSection.restype = _HP
gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT, _HP]
gdi32.CreateBitmap.restype = _HP
gdi32.RoundRect.argtypes = [_HP, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                            ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.GetStockObject.restype = _HP
gdi32.SetBkMode.argtypes = [_HP, ctypes.c_int]
gdi32.SetTextColor.argtypes = [_HP, wt.DWORD]
gdi32.CreateFontW.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD,
                              wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.LPCWSTR]
gdi32.CreateFontW.restype = _HP
gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.CreateRoundRectRgn.restype = _HP
gdi32.Polyline.argtypes = [_HP, ctypes.POINTER(wt.POINT), ctypes.c_int]
gdi32.MoveToEx.argtypes = [_HP, ctypes.c_int, ctypes.c_int, _HP]
gdi32.LineTo.argtypes = [_HP, ctypes.c_int, ctypes.c_int]
gdi32.BitBlt.argtypes = [_HP, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         ctypes.c_int, _HP, ctypes.c_int, ctypes.c_int, wt.DWORD]

shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wt.BOOL

kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = _HP
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = _HP
kernel32.TerminateProcess.argtypes = [_HP, wt.UINT]
kernel32.CloseHandle.argtypes = [_HP]


def _dpi_aware():
    """声明 DPI 感知。不声明的话 125%/150% 缩放下整个面板是糊的。"""
    try:
        shcore = ctypes.WinDLL("shcore")
        shcore.SetProcessDpiAwareness(2)   # PROCESS_PER_MONITOR_DPI_AWARE
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def _system_dpi():
    try:
        d = user32.GetDpiForSystem()
        if d:
            return int(d)
    except Exception:
        pass
    try:
        hdc = user32.GetDC(None)
        d = gdi32.GetDeviceCaps(hdc, 88)   # LOGPIXELSX
        user32.ReleaseDC(None, hdc)
        return int(d) or 96
    except Exception:
        return 96


def lan_ip():
    """兜底：拿本机局域网 IP。TUN 下默认路由是 198.18.x，要避开。

    正常情况下 host.lan_ip() 会给出服务算好的地址；只有服务没起来时才走这里。
    """
    ip = ""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = ""
    finally:
        s.close()
    if ip and not ip.startswith(("198.18.", "198.19.")):
        return ip
    try:
        for cand in socket.gethostbyname_ex(socket.gethostname())[2]:
            if cand.startswith(("127.", "169.254.", "198.18.", "198.19.")):
                continue
            return cand
    except Exception:
        pass
    return ip or "127.0.0.1"


def open_path(path):
    try:
        os.startfile(path)          # noqa: S606  只开本地路径
    except Exception:
        pass


def _note(msg):
    """调试出口。WndProc 里的异常不能静默吞掉 —— 吞掉的话面板白屏、
    图标不换色都查不出原因，只能靠这个往外打。

    pythonw 下没有 stderr，所以优先交给宿主写进 watchdog.log。
    """
    h = globals().get("_HOST")
    if h is not None and hasattr(h, "note"):
        try:
            h.note(msg)
            return
        except Exception:
            pass
    try:
        sys.stderr.write("[tray] %s\n" % msg)
        sys.stderr.flush()
    except Exception:
        pass


# ------------------------------------------------------------------ 图标

def _round_rect_hit(x, y, w, r):
    """点 (x,y) 是否落在 w×w、圆角半径 r 的方块里。"""
    cx = min(max(x, r), w - 1 - r)
    cy = min(max(y, r), w - 1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def build_hicon(size, dot_color):
    """画一个「深蓝圆角方块 + 中间状态色圆点」的 HICON。

    4 倍超采样再缩，16px 下边缘才不会锯齿。纯 Python 算 64×64 = 4096 个
    像素，几毫秒的事，不用引 PIL。
    """
    ss = 4
    w = size * ss
    r = max(2 * ss, int(w * 0.23))
    dr = w * 0.20
    dc = (w - 1) / 2.0

    buf = (ctypes.c_ubyte * (size * size * 4))()
    base = (29, 78, 216)      # #1D4ED8
    for y in range(size):
        for x in range(size):
            ar = ag = ab = aa = 0
            for sy in range(ss):
                for sx in range(ss):
                    px = x * ss + sx
                    py = y * ss + sy
                    if not _round_rect_hit(px, py, w, r):
                        continue
                    d = ((px - dc) ** 2 + (py - dc) ** 2) ** 0.5
                    if d <= dr - 0.5:
                        c = dot_color
                    else:
                        c = base
                    ar += c[0]
                    ag += c[1]
                    ab += c[2]
                    aa += 255
            n = ss * ss
            o = (y * size + x) * 4
            if aa == 0:
                continue
            # 预先乘过 alpha 的颜色（Windows 托盘图标要 premultiplied）
            buf[o + 0] = int(ab / n)      # B
            buf[o + 1] = int(ag / n)      # G
            buf[o + 2] = int(ar / n)      # R
            buf[o + 3] = int(aa / n)      # A

    hdc = user32.GetDC(None)
    mem = gdi32.CreateCompatibleDC(hdc)

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = size
    bmi.bmiHeader.biHeight = -size       # 负数 = 自上而下，跟我们的 buf 一致
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0      # BI_RGB

    bits = ctypes.c_void_p()
    hbm = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), DIB_RGB_COLORS,
                                 ctypes.byref(bits), None, 0)
    if hbm and bits.value:
        ctypes.memmove(bits.value, buf, len(buf))
    mask = gdi32.CreateBitmap(size, size, 1, 1, None)

    ii = ICONINFO()
    ii.fIcon = True
    ii.hbmColor = hbm
    ii.hbmMask = mask
    hicon = user32.CreateIconIndirect(ctypes.byref(ii))

    if hbm:
        gdi32.DeleteObject(hbm)
    if mask:
        gdi32.DeleteObject(mask)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(None, hdc)
    return hicon


# ------------------------------------------------------------------ 宿主接口

class Host:
    """调用方（watchdog）继承这个类填东西。

    默认实现都尽量安全，tray 挂了不能把保活也带死。
    """

    port = 8899
    version = "1.0.0"
    base_dir = ""
    inbox_dir = ""
    log_path = ""
    title = "随手传"

    def restart_service(self):
        """重启 8899 上的服务进程。"""
        return False

    def autostart_enabled(self):
        return False

    def set_autostart(self, on):
        return False

    def quit_all(self):
        """退出：停服务 + 结束自己。默认什么都不做。"""

    def open_wizard(self):
        """把新手向导调出来。宿主自己会弹窗口就返回 True，否则返回 False，
        tray 会退回「用默认浏览器打开 /welcome」。"""
        return False

    def net_ok(self):
        """手机能不能从局域网访问到。None=不知道，True=能，False=被防火墙挡着。"""
        return None

    def fix_firewall(self):
        """放行 TCP 端口。成功返回 True。"""
        return False

    def probe(self):
        s = socket.socket()
        s.settimeout(1.5)
        try:
            return s.connect_ex(("127.0.0.1", self.port)) == 0
        finally:
            s.close()


# ------------------------------------------------------------------ 托盘本体

class Tray:
    PANEL_W = 300

    def __init__(self, host):
        self.host = host
        self.dpi = 96
        self.s = 1.0
        self.hwnd = None
        self.hicon = {}
        self.state = "starting"       # starting / ok / down
        self._probe_fails = 0
        self._started_at = time.time()
        self._hover = None
        self._pressed = None
        self.net_ok = None      # None=还不知道 False=防火墙没放行
        self._hot = []
        self._copied_until = 0.0
        self._hidden_at = 0.0
        self._fonts = {}

        self.update_info = None       # {"ver":..,"asset":..,"page":..}
        self.update_state = "idle"    # idle / checking / ready / downloading / done
        self._update_note = ""
        self._update_note_until = 0.0
        self.dl_percent = 0
        self.dl_path = ""
        self._lock = threading.Lock()
        self._last_recent = None
        self._recent_ts = 0.0

        self._qr = None               # (url, matrix)
        self._taskbar_msg = 0
        self._wndproc = WNDPROC(self._on_message)

    # ---------------- 小工具

    def _note_text(self):
        """检查更新的一次性结论（已是最新 / 连不上），过一会儿自己消失。"""
        if time.time() > self._update_note_until:
            return ""
        return self._update_note

    def _set_note(self, text, seconds=9):
        """只改字段，界面由 WM_UPDATE 统一刷新 —— 这个方法会在后台线程里被调。"""
        self._update_note = text
        self._update_note_until = time.time() + seconds if text else 0.0

    def P(self, v):
        return int(round(v * self.s))

    def _font(self, px, weight=400, face="Microsoft YaHei UI"):
        key = (px, weight, face)
        h = self._fonts.get(key)
        if h:
            return h
        f = gdi32.CreateFontW(-max(8, self.P(px)), 0, 0, 0, weight,
                              0, 0, 0, 1, 0, 0, 5, 0, face)
        self._fonts[key] = f
        return f

    def _text(self, hdc, s, box, px, color, align=DT_LEFT, weight=400,
              face="Microsoft YaHei UI"):
        rc = wt.RECT(box[0], box[1], box[2], box[3])
        old = gdi32.SelectObject(hdc, self._font(px, weight, face))
        gdi32.SetTextColor(hdc, rgb(color))
        gdi32.SetBkMode(hdc, TRANSPARENT)
        user32.DrawTextW(hdc, s, -1, ctypes.byref(rc),
                         DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS | align)
        gdi32.SelectObject(hdc, old)

    def _fill(self, hdc, box, color):
        hb = gdi32.CreateSolidBrush(rgb(color))
        rc = wt.RECT(box[0], box[1], box[2], box[3])
        user32.FillRect(hdc, ctypes.byref(rc), hb)
        gdi32.DeleteObject(hb)

    def _round(self, hdc, box, color, radius=6, border=None, wid=1):
        pen = (gdi32.CreatePen(PS_SOLID, wid, rgb(border))
               if border else gdi32.CreatePen(PS_NULL, 0, 0))
        brush = gdi32.CreateSolidBrush(rgb(color)) if color else \
            gdi32.GetStockObject(NULL_BRUSH)
        op = gdi32.SelectObject(hdc, pen)
        ob = gdi32.SelectObject(hdc, brush)
        gdi32.RoundRect(hdc, box[0], box[1], box[2], box[3],
                        self.P(radius * 2), self.P(radius * 2))
        gdi32.SelectObject(hdc, op)
        gdi32.SelectObject(hdc, ob)
        gdi32.DeleteObject(pen)
        if color:
            gdi32.DeleteObject(brush)

    def _status_text(self):
        # blocked = 服务在跑，但防火墙挡住了手机。
        # ready = 服务就绪，但还没有手机连过（1.1.0 起不再后台探测防火墙，
        #         "手机没连过"不等于坏了，用绿点 + 文字说明，别用黄点吓人）。
        phone = self._phone()
        return {"starting": "启动中",
                "ok": "服务就绪 · 手机已连",
                "ready": "服务就绪 · 手机未连",
                "unverified": "服务在跑 · 等手机连一次",
                "blocked": "服务在跑，但手机连不上",
                "down": "服务未运行"}.get(self.state, "未知")

    def _phone(self):
        fn = getattr(self.host, "phone_seen", None)
        try:
            return bool(fn()) if fn else False
        except Exception:
            return False

    def _status_color(self):
        return {"starting": C_AMBER, "ok": C_GREEN, "ready": C_GREEN,
                "unverified": C_AMBER,
                "blocked": C_AMBER, "down": C_RED}.get(self.state, C_GRAY)

    def _ip(self):
        """地址统一由主程序算（它认识 TUN/fake-ip），这里只做兜底。"""
        fn = getattr(self.host, "lan_ip", None)
        try:
            return fn() if fn else lan_ip()
        except Exception:
            return lan_ip()

    def _url(self):
        return "http://%s:%d" % (self._ip(), self.host.port)

    # ---------------- 最近接收

    def _recent(self):
        """扫收件箱里 mtime 最新的文件。不依赖服务写状态文件。"""
        now = time.time()
        if now - self._recent_ts < 3 and self._last_recent is not None:
            return self._last_recent
        self._recent_ts = now
        best = None
        try:
            for name in os.listdir(self.host.inbox_dir):
                p = os.path.join(self.host.inbox_dir, name)
                try:
                    m = os.path.getmtime(p)
                except OSError:
                    continue
                if best is None or m > best[1]:
                    best = (name, m)
        except OSError:
            self._last_recent = ""
            return ""
        if not best:
            self._last_recent = ""
            return ""
        name, m = best
        age = max(0, now - m)
        if age < 60:
            when = "刚刚"
        elif age < 3600:
            when = "%d 分钟前" % (age // 60)
        elif age < 86400:
            when = "%d 小时前" % (age // 3600)
        else:
            when = time.strftime("%m-%d", time.localtime(m))
        txt = "%s · %s" % (name, when)
        self._last_recent = txt
        return txt

    # ---------------- 布局
    # 一次算好所有矩形，画和点都用它，避免两处坐标对不上。

    def _layout(self, hdc=None):
        P = self.P
        W = P(self.PANEL_W)
        y = P(13)
        L = {}
        L["W"] = W
        L["header"] = (P(14), y, W - P(14), y + P(18))
        # 右上角「?」：随时重看新手向导。放标题行最右边，不占主按钮的位置
        L["help"] = (W - P(14) - P(18), y, W - P(14), y + P(18))
        y += P(18) + P(11)

        if self.update_info or self._note_text():
            L["upd"] = (P(12), y, W - P(12), y + P(34))
            bw, bh = P(58), P(22)
            L["upd_btn"] = (W - P(12) - P(9) - bw,
                            y + (P(34) - bh) // 2,
                            W - P(12) - P(9),
                            y + (P(34) - bh) // 2 + bh)
            y += P(34) + P(10)

        L["addr"] = (P(14), y, W - P(14), y + P(30))
        L["copy"] = (W - P(14) - P(42), y + P(4), W - P(14) - P(4), y + P(26))
        y += P(30) + P(12)

        # 只要不是"确认通"，就给一条能修的入口。
        # 1.1.0 起不再后台探测，所以 None（未验证）也要能点 —— 否则新装的人没地方放行。
        if self.net_ok is not True:
            L["fwrow"] = (P(12), y, W - P(12), y + P(27))
            y += P(27) + P(11)

        q = P(74)
        L["qr"] = (P(14), y, P(14) + q, y + q)
        L["qrtext"] = (P(14) + q + P(12), y + P(12), W - P(14), y + q)
        y += q + P(13)

        bx = P(14)
        total = W - 2 * P(14)
        gap = P(6)
        bwid = (total - 2 * gap) // 3
        bh = P(30)
        L["b1"] = (bx, y, bx + bwid, y + bh)
        L["b2"] = (bx + bwid + gap, y, bx + bwid + gap + bwid, y + bh)
        L["b3"] = (bx + 2 * (bwid + gap), y, bx + total, y + bh)
        y += bh + P(11)

        L["div"] = y
        y += 1 + P(9)

        L["chk"] = (P(14), y, P(14) + P(14), y + P(14))
        L["chklabel"] = (P(14) + P(14) + P(7), y - P(1), W - P(14), y + P(15))
        y += P(14) + P(8)

        L["recent"] = (P(14), y, W - P(14), y + P(15))
        y += P(15) + P(11)
        L["H"] = y

        # 命中区一次算好，画和点共用，不允许两处坐标各写一遍
        self._hot = [(k, L[k]) for k in ("copy", "b1", "b2", "b3", "chk",
                                         "upd", "upd_btn", "help", "fwrow")
                     if k in L]
        return L

    # ---------------- 绘制

    def _paint(self):
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(self.hwnd, ctypes.byref(ps))
        try:
            L = self._layout()
            rc = wt.RECT()
            user32.GetClientRect(self.hwnd, ctypes.byref(rc))
            W, H = rc.right, rc.bottom

            mem = gdi32.CreateCompatibleDC(hdc)
            bmp = gdi32.CreateCompatibleBitmap(hdc, W, H)
            old = gdi32.SelectObject(mem, bmp)

            self._fill(mem, (0, 0, W, H), C_BG)

            # ---- 状态行
            hb = L["header"]
            cy = (hb[1] + hb[3]) // 2
            dr = self.P(4)
            pen = gdi32.CreatePen(PS_NULL, 0, 0)
            br = gdi32.CreateSolidBrush(rgb(self._status_color()))
            op = gdi32.SelectObject(mem, pen)
            ob = gdi32.SelectObject(mem, br)
            gdi32.RoundRect(mem, hb[0], cy - dr, hb[0] + 2 * dr, cy + dr, 99, 99)
            gdi32.SelectObject(mem, op)
            gdi32.SelectObject(mem, ob)
            gdi32.DeleteObject(pen)
            gdi32.DeleteObject(br)

            tx = hb[0] + 2 * dr + self.P(7)
            hp = L["help"]
            self._text(mem, self._status_text(),
                       (tx, hb[1], hp[0] - self.P(44), hb[3]),
                       13, C_TEXT, weight=500)
            self._text(mem, "v" + str(self.host.version),
                       (hp[0] - self.P(62), hb[1], hp[0] - self.P(6), hb[3]),
                       11, C_MUTED, align=DT_RIGHT)
            # 「?」：点开新手向导，随时能重看
            hh = self._hover == "help"
            hpq = self._pressed == "help"
            self._round(mem, hp, C_PRESS if hpq else (C_HOVER if hh else C_BG),
                        9, border=(219, 219, 216) if not hh else (200, 200, 196))
            self._text(mem, "?", hp, 12, C_TEXT, align=DT_CENTER, weight=500)

            # ---- 更新条
            # 气泡会被系统通知/专注助手吞掉，用户点了「检查更新」什么都看不到，
            # 所以结论必须落在面板上：发现新版 / 已是最新 / 连不上，三种都写清楚。
            note = self._note_text()
            if self.update_info or note:
                ub = L["upd"]
                self._round(mem, ub, C_BLUE_BG, 6)
                if self.update_info:
                    title = "发现新版本 v" + self.update_info["ver"]
                else:
                    title = note
                self._text(mem, title,
                           (ub[0] + self.P(10), ub[1], L["upd_btn"][0] - self.P(6), ub[3]),
                           12, C_BLUE)
                bb = L["upd_btn"]
                self._round(mem, bb, C_BLUE, 5)
                self._text(mem, "查看", bb, 12, (255, 255, 255),
                           align=DT_CENTER, weight=500)

            # ---- 地址行
            ab = L["addr"]
            self._round(mem, ab, C_PRESS if self._pressed == "copy" else C_CHIP, 6)
            self._text(mem, "%s:%d" % (self._ip(), self.host.port),
                       (ab[0] + self.P(8), ab[1], L["copy"][0] - self.P(2), ab[3]),
                       12, C_TEXT, face="Consolas")
            copied = time.time() < self._copied_until
            self._text(mem, "已复制" if copied else "复制", L["copy"], 11,
                       C_BLUE_DARK if copied else C_BLUE,
                       align=DT_RIGHT, weight=500)

            # ---- 防火墙提示条
            if "fwrow" in L:
                fb = L["fwrow"]
                pressed = self._pressed == "fwrow"
                self._round(mem, fb, (243, 232, 208) if pressed else C_WARN_BG, 7,
                            border=C_WARN_BD)
                self._text(mem, "手机连不上？点这里放行防火墙",
                           (fb[0] + self.P(9), fb[1], fb[2] - self.P(6), fb[3]),
                           11, C_WARN_TX, weight=500)

            # ---- 二维码
            qb = L["qr"]
            self._round(mem, qb, C_BG, 5, border=C_BORDER)
            m = self._qrmatrix()
            if m:
                n = len(m)
                pad = self.P(5)
                inner = (qb[2] - qb[0]) - 2 * pad
                cell = inner / float(n)
                hb2 = gdi32.CreateSolidBrush(rgb((0, 0, 0)))   # 一个画刷画到底
                for yy in range(n):
                    row = m[yy]
                    for xx in range(n):
                        if not row[xx]:
                            continue
                        rc2 = wt.RECT(int(qb[0] + pad + xx * cell),
                                      int(qb[1] + pad + yy * cell),
                                      int(qb[0] + pad + (xx + 1) * cell + 0.999),
                                      int(qb[1] + pad + (yy + 1) * cell + 0.999))
                        user32.FillRect(mem, ctypes.byref(rc2), hb2)
                gdi32.DeleteObject(hb2)
            qt = L["qrtext"]
            self._text(mem, "扫码传文件", (qt[0], qt[1], qt[2], qt[1] + self.P(16)),
                       12, C_TEXT, weight=500)
            self._text(mem, "忘了网址就扫一下", (qt[0], qt[1] + self.P(18), qt[2],
                                              qt[1] + self.P(32)), 11, C_MUTED)
            self._text(mem, "手机直接进互传页", (qt[0], qt[1] + self.P(34), qt[2],
                                            qt[1] + self.P(48)), 11, C_MUTED)

            # ---- 三个按钮（按下时压深一档 + 文字下沉 1px，做点击反馈）
            for key, label in (("b1", "收件箱"), ("b2", "重启服务"), ("b3", "退出")):
                bb = L[key]
                hh = self._hover == key
                pq = self._pressed == key
                fill = C_PRESS if pq else (C_HOVER if hh else C_BG)
                self._round(mem, bb, fill, 6,
                            border=(200, 200, 196) if (hh or pq) else C_BORDER)
                dy = self.P(1) if pq else 0
                self._text(mem, label,
                           (bb[0], bb[1] + dy, bb[2], bb[3] + dy),
                           12, C_TEXT, align=DT_CENTER)

            # ---- 分隔线
            self._fill(mem, (self.P(14), L["div"], L["W"] - self.P(14),
                             L["div"] + 1), C_DIV)

            # ---- 开机自启
            cb = L["chk"]
            on = False
            try:
                on = bool(self.host.autostart_enabled())
            except Exception:
                pass
            if on:
                self._round(mem, cb, C_BLUE, 3)
                pen = gdi32.CreatePen(PS_SOLID, max(2, self.P(1.4)), rgb((255, 255, 255)))
                op = gdi32.SelectObject(mem, pen)
                pts = (wt.POINT * 3)()
                pts[0].x, pts[0].y = cb[0] + self.P(3), cb[1] + self.P(7)
                pts[1].x, pts[1].y = cb[0] + self.P(6), cb[1] + self.P(10)
                pts[2].x, pts[2].y = cb[0] + self.P(11), cb[1] + self.P(4)
                gdi32.Polyline(mem, pts, 3)
                gdi32.SelectObject(mem, op)
                gdi32.DeleteObject(pen)
            else:
                self._round(mem, cb, C_BG, 3, border=(180, 178, 169))
            self._text(mem, "开机自启", L["chklabel"], 12, C_TEXT)
            self._text(mem, "随 Windows 启动",
                       (L["chklabel"][0], L["chklabel"][1],
                        L["chklabel"][2], L["chklabel"][3]),
                       11, C_HINT, align=DT_RIGHT)

            # ---- 最近接收
            recent = self._recent()
            if recent:
                self._text(mem, "最近接收 " + recent, L["recent"], 11, C_MUTED)
            else:
                self._text(mem, "还没有收到文件", L["recent"], 11, C_HINT)

            # ---- 外框（最后画，盖住直角）
            self._round(mem, (0, 0, W - 1, H - 1), None, 10, border=C_BORDER)

            gdi32.BitBlt(hdc, 0, 0, W, H, mem, 0, 0, 0x00CC0020)  # SRCCOPY
            gdi32.SelectObject(mem, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
        finally:
            user32.EndPaint(self.hwnd, ctypes.byref(ps))

    def _qrmatrix(self):
        # 面板上的码指向互传页（/），配置页只在安装向导里出现一次。
        # 用户日常想传东西、又忘了网址，扫这个直接进能传文件的页面。
        url = self._url()
        if self._qr and self._qr[0] == url:
            return self._qr[1]
        m = None
        try:
            # 优先用宿主传进来的编码器。exe 版 droptowin 是 __main__，
            # `import droptowin` 会再加载一份副本，状态就分家了。
            fn = getattr(self.host, "qr_matrix", None)
            if callable(fn):
                m = fn(url)
            else:
                dw = sys.modules.get("droptowin")
                if dw is None:
                    import droptowin as dw
                m = dw._qr_matrix(url)
        except Exception:
            m = None
        self._qr = (url, m)
        return m

    # ---------------- 面板显示

    def _apply_region(self, W, H):
        """圆角裁剪。更新条出现/消失后高度变了，必须重设，否则底部会被切掉。"""
        rgn = gdi32.CreateRoundRectRgn(0, 0, W + 1, H + 1,
                                       self.P(20), self.P(20))
        user32.SetWindowRgn(self.hwnd, rgn, True)

    def _show_panel(self):
        L = self._layout()
        W, H = L["W"], L["H"]

        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        mon = user32.MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST)
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(mon, ctypes.byref(mi))
        wa = mi.rcWork

        x = pt.x - W // 2
        y = wa.bottom - H - self.P(8)
        if x + W > wa.right:
            x = wa.right - W - self.P(8)
        if x < wa.left:
            x = wa.left + self.P(8)
        if y < wa.top:
            y = wa.top + self.P(8)

        self._apply_region(W, H)
        user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-1),   # HWND_TOPMOST
                            x, y, W, H, 0x0040)                # SWP_SHOWWINDOW
        user32.ShowWindow(self.hwnd, 5)                        # SW_SHOW，要激活
        try:
            user32.SetForegroundWindow(self.hwnd)
        except Exception:
            pass
        user32.InvalidateRect(self.hwnd, None, True)

    def _hide_panel(self):
        if not user32.IsWindowVisible(self.hwnd):
            return
        self._pressed = None
        user32.ShowWindow(self.hwnd, SW_HIDE)
        self._hidden_at = time.time()

    # ---------------- 图标 / 气泡

    def _add_icon(self):
        nid = self._nid()
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._icon_for(self.state)
        nid.szTip = self._tip()
        ok = shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        if not ok:
            _note("托盘图标注册失败，err=%d（explorer 没起或任务栏没了）"
                  % ctypes.get_last_error())

    def _refresh_icon(self):
        nid = self._nid()
        nid.uFlags = NIF_ICON | NIF_TIP
        nid.hIcon = self._icon_for(self.state)
        nid.szTip = self._tip()
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _nid(self):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        return nid

    def _tip(self):
        url = self._url()
        if self.state == "ok":
            return "%s v%s · %s · 手机已连" % (self.host.title, self.host.version, url)
        if self.state == "ready":
            tail = "手机未连" if self.net_ok is not None else "手机未连（防火墙未验证）"
            return "%s v%s · %s · %s" % (self.host.title, self.host.version, url, tail)
        return "%s %s · 点我查看 · %s" % (self.host.title, self._status_text(), url)

    def _icon_for(self, state):
        color = {"starting": C_AMBER, "ok": (192, 221, 151),
                 "ready": (192, 221, 151),             # 绿：服务就绪，手机还没连过
                 "unverified": C_AMBER,                # 黄：服务在，还没被手机验证
                 "blocked": (243, 199, 118),           # 黄：服务在，够不着
                 "down": (240, 149, 149)}.get(state, C_GRAY)
        key = (state, self.dpi)
        if key not in self.hicon:
            size = user32.GetSystemMetrics(49) or 16      # SM_CXSMICON
            self.hicon[key] = build_hicon(size, color)
        return self.hicon[key]

    def balloon(self, title, text, level=NIIF_INFO):
        """不弹系统通知：结论只写进面板，避免重复打扰。

        保留这个名字是因为调用点很多，行为统一在这里收口。以前走
        Shell_NotifyIcon(NIF_INFO)，Windows 会把消息塞进通知中心，同一条
        "检查更新"能堆好几条；现在只改面板上的那一行。
        """
        self._set_note("%s：%s" % (title, text), 12)
        if self.hwnd and user32.IsWindowVisible(self.hwnd):
            user32.InvalidateRect(self.hwnd, None, True)

    def set_state(self, st):
        if st == self.state:
            return
        self.state = st
        self._refresh_icon()
        if user32.IsWindowVisible(self.hwnd):
            user32.InvalidateRect(self.hwnd, None, True)

    def _sync_state(self):
        """端口通不通 × 防火墙通不通 = 三档状态。

        防火墙那一路是异步的（净探一次几百毫秒），所以不能在探测线程里决定，
        每次有个新结论就回来重算一遍。
        """
        st = getattr(self, "_want", self.state)
        if st == "ok":
            if self.net_ok is False:
                st = "blocked"
            elif not self._phone():
                st = "ready"
        self.set_state(st)

    # ---------------- 探测线程

    def _probe_loop(self):
        n = 0
        while True:
            try:
                ok = self.host.probe()
            except Exception:
                ok = False
            if ok:
                self._probe_fails = 0
                self._want = "ok"
            else:
                self._probe_fails += 1
                if self._probe_fails >= 2:
                    self._want = "down"
                elif time.time() - self._started_at < 12:
                    self._want = "starting"
            # net_ok 现在只是读服务里的缓存（那边后台 30 秒刷一次），代价基本为零，
            # 每轮都看。以前每 6 轮（约 30 秒）才看一次 —— 用户在向导里修好防火墙后，
            # 面板要等半分钟才从黄变绿，看着像没修好。
            if hasattr(self.host, "net_ok"):
                try:
                    nk = self.host.net_ok()
                except Exception:
                    nk = None
                if nk != self.net_ok:
                    self.net_ok = nk
                    if self.hwnd:
                        user32.PostMessageW(self.hwnd, WM_NET, 0, 0)
            n += 1
            if self.hwnd:
                user32.PostMessageW(self.hwnd, WM_PROBE, 0, 0)
            time.sleep(5)

    # ---------------- 检查更新

    def check_update(self):
        if self.update_state in ("checking", "downloading"):
            return
        self.update_state = "checking"
        threading.Thread(target=self._check_worker, daemon=True).start()

    def _check_worker(self):
        try:
            req = urllib.request.Request(
                GH_API, headers={"User-Agent": UA,
                                 "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=8) as r:
                data = json.loads(r.read().decode("utf-8"))
            tag = str(data.get("tag_name") or "").lstrip("vV")
            if not _vtuple(tag):
                raise ValueError("无法识别版本号")
            if _vtuple(tag) > _vtuple(str(self.host.version)):
                asset, page = "", data.get("html_url") or GH_PAGE
                for a in data.get("assets") or []:
                    name = a.get("name") or ""
                    if name.lower().endswith(".zip") and "-win64" not in name.lower():
                        asset = a.get("browser_download_url") or ""
                        break
                self.update_info = {"ver": tag, "asset": asset, "page": page}
                self.update_state = "ready"
                self._set_note("发现新版本 v%s，点「查看」看更新内容" % tag, 30)
            else:
                self.update_state = "idle"
                self._set_note("已是最新版本 v" + str(self.host.version))
                self._post_balloon("已是最新版本", "当前 v%s 就是最新版。" %
                                   self.host.version)
        except Exception as exc:
            self.update_state = "idle"
            self._set_note("连不上 GitHub，点「查看」手动打开")
            self._post_balloon("检查更新失败",
                               "连不上 GitHub（%s）。可以手动打开 %s" %
                               (_short(exc), GH_PAGE), NIIF_WARNING)
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_UPDATE, 0, 0)

    def open_release(self):
        """方案 A：只负责把用户送到 Release 页看公告，下载交给用户。

        自动下载+替换要处理文件占用和回滚，风险比这个大得多，先不做。
        """
        info = self.update_info or {}
        open_path(info.get("page") or GH_PAGE)

    def start_download(self):
        """方案 B（后台下载 + 自动替换）预留，当前界面不走这条路。"""
        if not self.update_info or self.update_state in ("downloading",):
            return
        if self.update_state == "done":
            open_path(os.path.dirname(self.dl_path) or ".")
            return
        if not self.update_info.get("asset"):
            open_path(self.update_info["page"])
            return
        self.update_state = "downloading"
        self.dl_percent = 0
        threading.Thread(target=self._dl_worker, daemon=True).start()

    def _dl_worker(self):
        info = self.update_info or {}
        url = info.get("asset") or ""
        name = url.rsplit("/", 1)[-1] or ("DropToWin-v%s.zip" % info.get("ver", "new"))
        folder = _downloads_dir()
        dest = os.path.join(folder, name)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=15) as r:
                total = int(r.headers.get("Content-Length") or 0)
                got = 0
                tmp = dest + ".part"
                with open(tmp, "wb") as f:
                    while True:
                        chunk = r.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
                        if total:
                            pct = int(got * 100 / total)
                            if pct != self.dl_percent:
                                self.dl_percent = pct
                                if self.hwnd:
                                    user32.PostMessageW(self.hwnd, WM_DLPROG, 0, 0)
                os.replace(tmp, dest)
            self.dl_path = dest
            self.update_state = "done"
            self._post_balloon("下载完成", "已保存到「下载」文件夹：%s" % name)
        except Exception as exc:
            self.update_state = "ready"
            self._post_balloon("下载失败，改为打开下载页",
                               _short(exc), NIIF_WARNING)
            open_path(info.get("page") or GH_PAGE)
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_DLDONE, 0, 0)

    def _post_balloon(self, title, text, level=NIIF_INFO):
        # 后台线程只改字段 + 通知界面重画，不碰系统通知
        self._set_note("%s：%s" % (title, text), 12)
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_UPDATE, 0, 0)

    # ---------------- 右键菜单

    def _menu(self):
        hmenu = user32.CreatePopupMenu()
        user32.AppendMenuW(hmenu, MF_STRING, 201, "打开向导")
        user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(hmenu, MF_STRING, 101, "打开日志")
        user32.AppendMenuW(hmenu, MF_STRING, 102, "检查更新")
        user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(hmenu, MF_STRING, 103, "退出")
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenu(
            hmenu, TPM_RETURNCMD | TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON,
            pt.x, pt.y, 0, self.hwnd, None)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(hmenu)
        if cmd == 201:
            self._open_wizard()
        elif cmd == 101:
            p = self.host.log_path
            if p and os.path.isfile(p):
                open_path(p)
            else:
                self.balloon("没有日志", "还没生成日志文件。")
        elif cmd == 102:
            self.check_update()
            self.balloon("检查更新", "正在连接 GitHub …")
        elif cmd == 103:
            self._quit()

    # ---------------- 点击

    def _open_wizard(self):
        """把新手向导调出来。宿主能自己弹就用宿主的，不然丢给默认浏览器。"""
        try:
            if hasattr(self.host, "open_wizard") and self.host.open_wizard():
                return
        except Exception:
            pass
        open_path(self._url() + "/welcome?from=tray")

    def _hit(self, x, y):
        for key, box in self._hot:
            if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                return key
        return None

    def _click(self, key):
        if key == "copy":
            try:
                _set_clipboard(self._url())
                self._copied_until = time.time() + 0.8
                # 800ms 后把「已复制」改回「复制」。不挂定时器的话，
                # 只有下次鼠标移过才会重绘，文字会一直停在「已复制」。
                user32.SetTimer(self.hwnd, 9, 900, None)
            except Exception:
                pass
        elif key == "help":
            self._hide_panel()
            self._open_wizard()
        elif key == "b1":
            self._hide_panel()
            open_path(self.host.inbox_dir)
        elif key == "b2":
            self._hide_panel()
            try:
                ok = self.host.restart_service()
            except Exception:
                ok = False
            self.balloon("已重启服务" if ok else "重启失败",
                         "服务正在重新拉起…" if ok else "看 watchdog.log 里的记录。",
                         NIIF_INFO if ok else NIIF_WARNING)
        elif key == "b3":
            self._hide_panel()
            r = user32.MessageBoxW(
                self.hwnd,
                "退出后手机就连不上了。\n下次开机（若开着自启）会自动恢复。",
                "随手传 · 确认退出",
                MB_OKCANCEL | MB_ICONQUESTION | MB_TOPMOST)
            if r == IDOK:
                self._quit()
        elif key == "chk":
            try:
                on = bool(self.host.autostart_enabled())
                self.host.set_autostart(not on)
            except Exception:
                pass
        elif key == "fwrow":
            self._fix_firewall()
            return
        elif key in ("upd", "upd_btn"):
            self.open_release()
        user32.InvalidateRect(self.hwnd, None, True)

    def _fix_firewall(self):
        """面板上那条「手机连不上」点了之后：提权放行 TCP 8899（专用+公用）。"""
        try:
            ok = bool(self.host.fix_firewall())
        except Exception:
            ok = False
        # 不直接把 net_ok 设成 True：提权命令是异步的，"提交成功"不等于"已验证"。
        # 读回服务里的真实状态（可能是 True，也可能还是 None=等手机确认）。
        try:
            self.net_ok = self.host.net_ok()
        except Exception:
            self.net_ok = None if ok else False
        self._sync_state()
        self._resize_panel()                    # 提示条要消失，面板得缩回去
        why = getattr(self.host, "fw_last_detail", "") or ""
        self.balloon(
            "已提交放行" if ok else "没修成功",
            (why or "用手机打开页面试试。") if ok else
            (why or "可能取消了管理员授权。") + " 也可以点右上角「?」进向导第 1 步重试。",
            NIIF_INFO if ok else NIIF_WARNING)

    def _quit(self):
        try:
            self.host.quit_all()
        except Exception:
            pass
        nid = self._nid()
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        user32.DestroyWindow(self.hwnd)
        user32.PostQuitMessage(0)

    # ---------------- 窗口过程

    def _on_message(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                ev = lparam & 0xFFFF
                if ev == WM_LBUTTONUP:
                    if user32.IsWindowVisible(self.hwnd):
                        self._hide_panel()
                    elif time.time() - self._hidden_at > 0.25:
                        # 点任务栏时面板先收到失活、紧接着才是这次点击。
                        # 不加这个 250ms 的死区，会出现「点了图标面板闪一下又没了」。
                        self._show_panel()
                elif ev == WM_RBUTTONUP:
                    self._hide_panel()
                    self._menu()
                return 0

            if msg == WM_ACTIVATE:
                if (wparam & 0xFFFF) == 0:      # WA_INACTIVE：点到别处了
                    self._hide_panel()
                return 0

            if msg == WM_PROBE:
                self._sync_state()
                return 0

            if msg == WM_NET:
                self._sync_state()
                self._resize_panel()          # 提示条增减会改高度，光重绘会被切掉
                user32.InvalidateRect(self.hwnd, None, True)
                return 0

            if msg == WM_WAKE:
                # 有人（第二次双击 exe / 网页点了按钮）要求露个面
                if not user32.IsWindowVisible(self.hwnd):
                    self._show_panel()
                return 0

            if msg == WM_UPDATE:
                # 用户刚点了「检查更新」，无论如何都要把结论摆到他面前。
                # 不弹系统通知：面板上那一行就是唯一反馈。
                if not user32.IsWindowVisible(self.hwnd):
                    self._show_panel()
                self._resize_panel()
                return 0

            if msg in (WM_DLPROG, WM_DLDONE):
                if user32.IsWindowVisible(self.hwnd):
                    user32.InvalidateRect(self.hwnd, None, True)
                return 0

            if msg == 0x0113:                      # WM_TIMER
                if wparam == 9:
                    user32.KillTimer(self.hwnd, 9)
                    if user32.IsWindowVisible(self.hwnd):
                        user32.InvalidateRect(self.hwnd, None, True)
                return 0

            if msg == WM_PAINT:
                self._paint()
                return 0

            if msg == WM_MOUSEMOVE:
                x = ctypes.c_short(lparam & 0xFFFF).value
                y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                key = self._hit(x, y)
                if key != self._hover or (self._pressed and key != self._pressed):
                    self._hover = key
                    # 按住往后拖出这个按钮 = 取消，跟系统按钮一致
                    if self._pressed and key != self._pressed:
                        self._pressed = None
                    user32.InvalidateRect(self.hwnd, None, True)
                return 0

            if msg == WM_LBUTTONDOWN:
                x = ctypes.c_short(lparam & 0xFFFF).value
                y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                key = self._hit(x, y)
                if key:
                    # 按下先变色，松手才真正执行 —— 用户要的「按压感」
                    self._pressed = key
                    user32.SetCapture(self.hwnd)
                    user32.InvalidateRect(self.hwnd, None, True)
                return 0

            if msg == WM_LBUTTONUP:
                x = ctypes.c_short(lparam & 0xFFFF).value
                y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                key = self._hit(x, y)
                was = self._pressed
                self._pressed = None
                try:
                    user32.ReleaseCapture()
                except Exception:
                    pass
                if key and (was is None or key == was):
                    self._click(key)
                else:
                    user32.InvalidateRect(self.hwnd, None, True)
                return 0

            if msg == WM_CLOSE:
                self._hide_panel()
                return 0

            if msg == WM_KEYDOWN and wparam == 0x1B:      # Esc
                self._hide_panel()
                return 0

            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0

            if self._taskbar_msg and msg == self._taskbar_msg:
                # 资源管理器重启了，所有托盘图标都没了，要重新挂。
                # 先 DELETE 再 ADD：图标还在时直接 ADD 会失败（E_FAIL）。
                nid = self._nid()
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                self._add_icon()
                _note("任务栏重建，图标已重新挂上")
                return 0
        except Exception:
            import traceback
            _note(traceback.format_exc())
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _resize_panel(self):
        """更新条出现/消失后高度变了，重设窗口大小。"""
        if not user32.IsWindowVisible(self.hwnd):
            return
        L = self._layout()
        user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-1), 0, 0,
                            L["W"], L["H"], 0x0002 | 0x0004)  # NOMOVE|NOZORDER
        self._show_panel()

    # ---------------- 入口

    def run(self):
        globals()["_HOST"] = self.host
        _dpi_aware()
        self.dpi = _system_dpi()
        self.s = self.dpi / 96.0
        self._started_at = time.time()
        self._want = "starting"

        hinst = kernel32.GetModuleHandleW(None)
        cls = "DropToWinTrayPanel"
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = 0x0020                      # CS_OWNDC
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))  # IDC_ARROW
        wc.hbrBackground = None
        wc.lpszClassName = cls
        user32.RegisterClassExW(ctypes.byref(wc))

        L = self._layout()
        ex = 0x00000080 | 0x00000008           # TOOLWINDOW | TOPMOST
        self.hwnd = user32.CreateWindowExW(
            ex, cls, "随手传", 0x80000000,      # WS_POPUP
            0, 0, L["W"], L["H"], None, None, hinst, None)
        if not self.hwnd:
            raise OSError("创建面板窗口失败")

        rgn = gdi32.CreateRoundRectRgn(0, 0, L["W"] + 1, L["H"] + 1,
                                       self.P(20), self.P(20))
        user32.SetWindowRgn(self.hwnd, rgn, True)
        self._taskbar_msg = user32.RegisterWindowMessageW("TaskbarCreated")
        self._add_icon()

        threading.Thread(target=self._probe_loop, daemon=True).start()

        if getattr(self, "preview", False):
            self._show_panel()      # 调试用：直接摊开面板，方便截图核对

        msg = wt.MSG()
        while True:
            r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r == 0 or r == -1:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        nid = self._nid()
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))


# ------------------------------------------------------------------ 小工具

def _vtuple(v):
    try:
        parts = [int(p) for p in str(v).split(".") if p.isdigit()]
    except Exception:
        return ()
    return tuple(parts) or ()


def _short(exc):
    s = str(exc) or exc.__class__.__name__
    return s[:60]


def _downloads_dir():
    home = os.path.expanduser("~")
    for name in ("Downloads", "下载"):
        p = os.path.join(home, name)
        if os.path.isdir(p):
            return p
    d = os.path.join(home, "Desktop")
    return d if os.path.isdir(d) else home


def _set_clipboard(text):
    """写剪贴板。服务里已经有一份，这里重复实现是为了托盘能独立存活。"""
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.EmptyClipboard.argtypes = []
    user32.SetClipboardData.argtypes = [wt.UINT, ctypes.c_void_p]
    user32.CloseClipboard.argtypes = []
    kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

    data = text.encode("utf-16-le") + b"\x00\x00"
    if not user32.OpenClipboard(None):
        raise OSError("打不开剪贴板")
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
    finally:
        user32.CloseClipboard()


def run(host):
    """阻塞式入口。返回说明用户点了「退出」。"""
    global _INSTANCE
    t = Tray(host)
    _INSTANCE = t
    t.run()


_INSTANCE = None


def wake():
    """从别的线程/进程把面板叫出来。没有实例就什么都不做。"""
    t = _INSTANCE
    if t is not None and t.hwnd:
        user32.PostMessageW(t.hwnd, WM_WAKE, 0, 0)
        return True
    return False
