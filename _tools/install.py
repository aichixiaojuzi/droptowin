#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""随手传 DropToWin · 脚本版安装器（1.1.0 起）

为什么把 install.bat + install.ps1 换成这一个文件
--------------------------------------------------
1.0.4 的脚本版安装一次会让火绒弹 7 个框，全部来自 PowerShell：
  · 安装.bat 用 powershell -Command Start-Process -Verb RunAs 提权       → 2 次
  · install.ps1 往「启动」目录写 DropToWin.vbs                          → 3 次
    （其中一条规则直接叫 Trojan.StartupFolderMalDropper.A，非常吓人）
  · install.ps1 再起 pythonw.exe                                        → 1 次
  · 启动目录保护                                                         → 1 次

现在改成：
  · 不再写「启动」目录，自启统一写 HKCU\\...\\Run（和 exe 版完全一致）
  · 不再调用 PowerShell，也**不在安装时建防火墙规则**：服务第一次监听时由
    Windows 自己弹「是否允许访问」，规则由系统建，一次就永久有效；
    避免出现「网络命令外壳(netsh)」那种吓人的 UAC
  · 建目录、写 config、起服务全在 Python 里做

用法：
    python install.py               交互式（直接回车用默认目录）
    python install.py --dir D:\\xxx  指定数据目录
    python install.py --dry-run     只看要做什么，不改任何东西
    python install.py --yes         不提问（配合 --dir 做自动化）
    python install.py --no-firewall 跳过防火墙（手机连不上时再手动放行）
"""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import winreg

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PORT = 8899
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "DropToWin"
STARTUP = os.path.join(os.environ.get("APPDATA", ""),
                       r"Microsoft\Windows\Start Menu\Programs\Startup")


def say(msg=""):
    try:
        print(msg)
    except Exception:
        pass


def port_open(port=PORT):
    s = socket.socket()
    s.settimeout(0.5)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def pythonw():
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return exe if os.path.isfile(exe) else sys.executable


def write_config(base):
    """写 PROGRAM_ROOT\\logs\\config.json（卸载随 logs 一起删）。

    新位置没有、旧位置（_tools\\config.json）有时，先把旧的读进来再补，
    这样升级用户不会丢 base_dir / 快捷指令。
    """
    log_dir = os.path.join(ROOT, "logs")
    os.makedirs(log_dir, exist_ok=True)
    path = os.path.join(log_dir, "config.json")
    cfg = {}
    for old in (path, os.path.join(HERE, "config.json")):
        if os.path.isfile(old):
            try:
                with open(old, "r", encoding="utf-8-sig") as f:
                    cfg = json.load(f)
                break
            except Exception:
                cfg = {}
    cfg["base_dir"] = base
    cfg.setdefault("port", PORT)
    # 默认快捷指令：包里有 config.default.json 就带上，setup 页的「方式二」
    # 才不会空着；用户自己配过 shortcuts 的不覆盖。
    if not cfg.get("shortcuts"):
        dp = os.path.join(HERE, "config.default.json")
        if os.path.isfile(dp):
            try:
                with open(dp, "r", encoding="utf-8-sig") as f:
                    d = json.load(f)
                if d.get("shortcuts"):
                    cfg["shortcuts"] = d["shortcuts"]
            except Exception:
                pass
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return path


def service_ip():
    """问服务要它算好的通告地址；取不到再退回网卡探测。

    以前这里直接打印 127.0.0.1，用户以为手机该访问本机回环。
    """
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/api/health" % PORT, timeout=3) as r:
            d = json.loads(r.read().decode("utf-8"))
        ip = str(d.get("ip") or "").strip()
        if ip:
            return ip
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if not ip.startswith(("198.18.", "198.19.")):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def set_autostart():
    """HKCU\\...\\Run 写一条：pythonw.exe watchdog.py。

    不用「启动」目录的 .vbs：那正是火绒判 Trojan.StartupFolderMalDropper 的东西，
    而且程序自己也会写 Run 键 —— 两份自启只会互相打架。
    """
    cmd = '"%s" "%s"' % (pythonw(), os.path.join(HERE, "watchdog.py"))
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                        winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, cmd)
    return cmd


def drop_legacy_autostart():
    for name in ("DropToWin.vbs", "DropToWin.lnk"):
        fp = os.path.join(STARTUP, name)
        if os.path.isfile(fp):
            try:
                os.remove(fp)
                say("  已删除旧版自启文件：%s" % name)
            except OSError:
                pass


def open_wizard():
    """打开四步向导（不是 /setup 配置页）。

    走 droptowin.py --first-run：成功打开才写 .welcomed，和 exe 版首次启动一致。
    """
    try:
        subprocess.Popen(
            [pythonw(), os.path.join(HERE, "droptowin.py"), "--first-run"],
            cwd=HERE,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP)
        return True
    except Exception as exc:                       # noqa: BLE001
        say("  打开向导失败：%r" % (exc,))
        return False


def start_service():
    exe = pythonw()
    wd = os.path.join(HERE, "watchdog.py")
    if not os.path.isfile(wd):
        say("  找不到 watchdog.py，无法启动服务")
        return False
    subprocess.Popen([exe, wd], cwd=HERE,
                     stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL,
                     creationflags=subprocess.DETACHED_PROCESS
                     | subprocess.CREATE_NEW_PROCESS_GROUP)
    end = time.time() + 8
    while time.time() < end:
        if port_open():
            return True
        time.sleep(0.3)
    return port_open()


def main():
    args = sys.argv[1:]
    dry = "--dry-run" in args
    yes = "--yes" in args
    no_fw = "--no-firewall" in args
    base = ""
    for i, a in enumerate(args):
        if a == "--dir" and i + 1 < len(args):
            base = args[i + 1]
        elif a.startswith("--dir="):
            base = a.split("=", 1)[1]

    say("=" * 52)
    say("  随手传 DropToWin · 脚本版安装")
    say("=" * 52)
    say("")

    if not base:
        base = ROOT
        if not yes and sys.stdin and sys.stdin.isatty():
            say("数据目录（收件箱/文本放这里；config.json 在程序目录 logs\\ 下）")
            say("  直接回车用默认：%s" % base)
            try:
                typed = input("  新路径（可留空）：").strip().strip('"')
            except (EOFError, KeyboardInterrupt):
                typed = ""
            if typed:
                base = typed
    base = os.path.abspath(base)
    say("  数据目录：%s" % base)

    if dry:
        say("  [试运行] 将创建：%s、%s" % (os.path.join(base, "收件箱"),
                                          os.path.join(base, "文本")))
        say("  [试运行] 将写 logs\\config.json、HKCU Run 自启、启动服务")
        return 0

    # 1) 目录（只有这两个；不再创建「发给我」）
    for sub in ("收件箱", "文本"):
        os.makedirs(os.path.join(base, sub), exist_ok=True)
    say("  已创建：收件箱、文本")

    # 2) 配置
    cfg = write_config(base)
    say("  已写配置：%s" % cfg)

    # 3) 旧版自启清掉（Startup 里的 .vbs/.lnk）
    drop_legacy_autostart()

    # 4) 自启
    cmd = set_autostart()
    say("  已设开机自启：%s" % cmd)

    # 5) 防火墙：不主动建规则。
    #    服务第一次监听时，Windows 会自己弹「是否允许 Python 访问网络」，
    #    勾上专用/公用即可 —— 规则由系统建，一次就永久有效，也不会出现
    #    "网络命令外壳(netsh)" 那种吓人的 UAC。
    say("  防火墙：交给 Windows —— 稍后如果弹「允许访问」，只勾「专用网络」即可")

    # 6) 启动服务
    if start_service():
        ip = service_ip()
        say("  服务已启动")
        say("  手机访问：http://%s:%d/" % (ip, PORT))
        say("  本机：http://127.0.0.1:%d/" % PORT)
        time.sleep(0.8)
        open_wizard()               # 四步向导（不是 /setup）
    else:
        say("  服务没起来，试试双击「重启服务.vbs」，或看 logs\\DropToWin-启动.log")

    say("")
    say("=" * 52)
    say("  安装完成")
    say("=" * 52)
    say("  手机和电脑连同一个 Wi-Fi，扫配置页上的二维码即可。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        import traceback
        traceback.print_exc()
        say("")
        say("安装失败：%r" % (exc,))
        sys.exit(1)
