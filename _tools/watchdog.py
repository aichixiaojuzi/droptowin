#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DropToWin（随手传）服务保活守护 + 托盘。

每 30 秒检查一次 8899 端口，服务不在了就拉起来。
自身用 8897 端口做单实例锁，重复启动会直接退出。
重启记录写到同目录的 watchdog.log，方便排查。

托盘挂在这个进程里 —— 它是唯一常驻的东西。服务进程崩了托盘还在，
所以红点才有意义、点「重启服务」才有东西可点。

用 pythonw 运行无窗口。托盘起不来（比如缺模块）会退回纯守护模式，
保活该干的活一样不少。
"""

import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.join(HERE, "droptowin.py")
LOGFILE = os.path.join(HERE, "watchdog.log")
STARTUP = os.path.join(os.environ.get("APPDATA", ""),
                       r"Microsoft\Windows\Start Menu\Programs\Startup")
AUTOSTART_VBS = os.path.join(STARTUP, "DropToWin.vbs")

SERVICE_PORT = 8899
LOCK_PORT = 8897
CHECK_INTERVAL = 30
STARTUP_WAIT = 12      # 开机后磁盘繁忙，服务启动可能要十几秒
RESTART_COOLDOWN = 40  # 距上次拉起不足这么久，就再等等，别重复拉起

# 拉起动作可能来自两个线程（保活循环 / 用户点「重启服务」），
# 不加锁的话两边同时拉起会撞端口，第二次启动直接崩、日志里还看不出原因。
_START_LOCK = threading.Lock()
_STATE = {"last_start": 0.0}


def log(msg: str):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n"
    try:
        # 超过 200KB 就只保留最后 200 行，防止长期运行把日志撑爆
        if os.path.exists(LOGFILE) and os.path.getsize(LOGFILE) > 200_000:
            with open(LOGFILE, "r", encoding="utf-8", errors="ignore") as f:
                tail = f.readlines()[-200:]
            with open(LOGFILE, "w", encoding="utf-8") as f:
                f.writelines(tail)
        with open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def port_open(port: int, timeout: float = 1.5) -> bool:
    s = socket.socket()
    s.settimeout(timeout)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def acquire_lock():
    """绑定本地端口作为单实例锁。拿到就返回 socket（需一直持有），否则 None。

    注意：Windows 上 SO_REUSEADDR 会允许重复绑定同一端口，起不到互斥作用，
    必须改用 SO_EXCLUSIVEADDRUSE 才是真正的独占。
    """
    s = socket.socket()
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        except OSError:
            pass
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
        s.listen(1)
        return s
    except OSError:
        s.close()
        return None


def start_service():
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    # 把子进程的输出留下来，不然崩了完全看不到原因
    outpath = os.path.join(HERE, "droptowin.out")
    try:
        # 超过 2MB 就只留最后 500KB，防止反复崩溃把磁盘写满
        if os.path.exists(outpath) and os.path.getsize(outpath) > 2_000_000:
            with open(outpath, "rb") as f:
                f.seek(-500_000, os.SEEK_END)
                tail = f.read()
            with open(outpath, "wb") as f:
                f.write(tail)
        out = open(outpath, "ab", buffering=0)
    except OSError:
        out = subprocess.DEVNULL
    env = dict(os.environ)
    # 双保险：强制子进程标准流用 UTF-8，避免中文 Windows GBK 环境下
    # 启动横幅里的特殊字符触发 UnicodeEncodeError 导致服务秒崩
    env["PYTHONIOENCODING"] = "utf-8"
    subprocess.Popen(
        # --quiet：守护拉起的进程只负责服务，别去弹浏览器。
        # 新手向导走 install.ps1（装完直接开）或托盘里的「?」。
        [sys.executable, TARGET, "--quiet"],
        cwd=HERE,
        creationflags=flags,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=out,
        stderr=out,
        env=env,
    )


def pids_on_port(port: int) -> list:
    """谁在监听这个端口。用 netstat 而不是 Get-NetTCPConnection —— 后者在
    精简过的系统上可能没有。拿不到就返回空，重启逻辑会退化成「直接拉起」。"""
    pids = set()
    try:
        # 不能用 text=True：中文 Windows 下 netstat 输出是 GBK，
        # Python 会按 UTF-8 解码并抛 UnicodeDecodeError，重启功能直接失效。
        raw = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True, timeout=10,
            creationflags=0x08000000,
        ).stdout or b""
    except Exception as exc:                   # noqa: BLE001
        log(f"枚举端口失败: {exc}")
        return []
    out = raw.decode("mbcs", errors="replace")
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        if parts[0].upper() != "TCP" or parts[3].upper() != "LISTENING":
            continue
        if parts[1].endswith(":%d" % port) and parts[4].isdigit():
            pids.add(int(parts[4]))
    return list(pids)


def kill_pids(pids) -> int:
    """按 pid 结束进程。用 TerminateProcess 而不是 taskkill：
    不用起子进程，也不会因为系统语言不同去解析 taskkill 的输出。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    n = 0
    for pid in pids:
        if pid <= 4 or pid == os.getpid():
            continue
        h = k32.OpenProcess(0x0001, False, pid)   # PROCESS_TERMINATE
        if not h:
            continue
        try:
            if k32.TerminateProcess(h, 1):
                n += 1
        finally:
            k32.CloseHandle(h)
    return n


# ------------------------------------------------------------------ 托盘宿主

class TrayHost:
    """给 tray 用的宿主。属性名对不上 tray.Host 也没关系 —— 鸭子类型。"""

    port = SERVICE_PORT
    version = "1.0.2"
    base_dir = os.path.dirname(HERE)
    inbox_dir = os.path.join(os.path.dirname(HERE), "收件箱")
    log_path = LOGFILE
    title = "随手传"

    def probe(self):
        return port_open(SERVICE_PORT)

    def note(self, msg):
        """托盘往这里写内部错误，落到 watchdog.log 里。"""
        log("[托盘] " + str(msg).replace("\n", " | ")[:400])

    def restart_service(self):
        log("托盘请求重启服务")
        with _START_LOCK:
            pids = pids_on_port(SERVICE_PORT)
            if pids:
                log("结束旧进程 pid=%s" % ",".join(str(p) for p in pids))
                kill_pids(pids)
                for _ in range(20):           # 等端口真正释放，最多 5 秒
                    if not port_open(SERVICE_PORT):
                        break
                    time.sleep(0.25)
            try:
                start_service()
            except Exception as exc:          # noqa: BLE001
                log(f"托盘重启失败: {exc}")
                return False
            _STATE["last_start"] = time.time()
        for _ in range(24):
            if port_open(SERVICE_PORT):
                log("服务已重启")
                return True
            time.sleep(0.5)
        log("重启后端口仍不通")
        return False

    def autostart_enabled(self):
        return os.path.isfile(AUTOSTART_VBS)

    def set_autostart(self, on):
        try:
            if on:
                return _write_autostart_vbs()
            if os.path.isfile(AUTOSTART_VBS):
                os.remove(AUTOSTART_VBS)
            log("已关闭开机自启")
            return True
        except Exception as exc:               # noqa: BLE001
            log(f"改自启失败: {exc}")
            return False

    def quit_all(self):
        """退出 = 停服务 + 退托盘。只退托盘不停服务是假退出，用户会以为坏了。"""
        pids = pids_on_port(SERVICE_PORT)
        if pids:
            kill_pids(pids)
            log("退出时已停止服务 pid=%s" % ",".join(str(p) for p in pids))
        log("用户从托盘退出")


def _pythonw() -> str:
    """自启要用 pythonw.exe，否则每次开机闪一个黑框。"""
    exe = sys.executable
    if os.path.basename(exe).lower() == "python.exe":
        cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.isfile(cand):
            return cand
    return exe


def _write_autostart_vbs():
    """写开机自启脚本。内容不能是 UTF-8（WSH 按 ANSI 读），
    中文路径要靠 mbcs 编码才不会烂成乱码。

    install.ps1 里那份更完整（带失败日志），这份是托盘开关用的精简版：
    静默启动、失败重试 3 次、全程不弹窗。
    """
    py = _pythonw()
    scr = os.path.join(HERE, "watchdog.py")
    body = (
        "' Auto-generated by DropToWin tray - delete this file to disable auto-start.\r\n"
        "Dim sh, fso, py, scr, i\r\n"
        "Set sh = CreateObject(\"WScript.Shell\")\r\n"
        "Set fso = CreateObject(\"Scripting.FileSystemObject\")\r\n"
        "py = \"%s\"\r\n"
        "scr = \"%s\"\r\n"
        "If Not fso.FileExists(scr) Then WScript.Quit 1\r\n"
        "If Not fso.FileExists(py) Then py = \"pythonw.exe\"\r\n"
        "WScript.Sleep 6000\r\n"
        "For i = 1 To 3\r\n"
        "  On Error Resume Next\r\n"
        "  sh.Run \"\"\"\" & py & \"\"\"\" \"\"\"\" & scr & \"\"\"\"\", 0, False\r\n"
        "  If Err.Number = 0 Then\r\n"
        "    On Error GoTo 0\r\n"
        "    WScript.Quit 0\r\n"
        "  End If\r\n"
        "  On Error GoTo 0\r\n"
        "  WScript.Sleep 10000\r\n"
        "Next\r\n"
    ) % (py, scr)
    os.makedirs(STARTUP, exist_ok=True)
    with open(AUTOSTART_VBS, "wb") as f:
        f.write(body.encode("mbcs", errors="replace"))
    log("已开启开机自启")
    return True


# ------------------------------------------------------------------ 保活

def keepalive(stop: threading.Event):
    """原样保留 v1.0.2 的保活节奏，只是从头到尾都能被 stop 打断。"""
    fails = 0

    while not stop.is_set():
        if port_open(SERVICE_PORT):
            if fails:
                log("服务健康，重置失败计数")
            fails = 0
            stop.wait(CHECK_INTERVAL)
            continue

        # 服务没在监听。刚拉起过就先给一轮时间，别急着重复拉起
        last_start = _STATE["last_start"]
        if last_start and (time.time() - last_start) < RESTART_COOLDOWN:
            stop.wait(STARTUP_WAIT)
            if port_open(SERVICE_PORT):
                log("服务已恢复")
                fails = 0
            else:
                fails += 1
                log(f"启动仍未完成，继续等待（第 {fails} 轮）")
            stop.wait(CHECK_INTERVAL)
            continue

        log("检测到服务不在，正在拉起")
        with _START_LOCK:
            try:
                start_service()
                _STATE["last_start"] = time.time()
            except Exception as exc:  # noqa: BLE001
                log(f"拉起失败: {exc}")

        stop.wait(STARTUP_WAIT)
        if port_open(SERVICE_PORT):
            log("服务已恢复")
            fails = 0
        else:
            fails += 1
            log(f"拉起后仍未监听，连续失败 {fails} 次")

        # 连续失败时逐步退避，避免疯狂重启
        stop.wait(CHECK_INTERVAL + min(fails, 5) * 30)


def main():
    lock = acquire_lock()
    if lock is None:
        log("已有守护在运行，本次启动退出")
        return

    log(f"守护启动 pid={os.getpid()}")
    stop = threading.Event()
    threading.Thread(target=keepalive, args=(stop,), daemon=True).start()

    host = TrayHost()
    try:
        import tray
        from droptowin import VERSION
        host.version = VERSION
        log("托盘启动")
        tray.run(host)
    except Exception as exc:                   # noqa: BLE001
        # 托盘起不来不能把保活也带死 —— 退回纯守护模式，功能不受影响
        log(f"托盘不可用，退回纯守护模式: {exc}")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass

    stop.set()
    log("守护退出")


if __name__ == "__main__":
    main()
