"""打脚本版（PY 版）的发行 zip。

通常由仓库根目录的 `打包.bat` 调用；也可以单独跑：

    python _tools\\pack.py

1.1.0 起不再有"绿色版 exe zip"：EXE 只通过 Inno Setup 安装包分发
（`installer\\DropToWin.iss` 由 `iscc` 编译），所以这里只负责脚本版。

产物（放在仓库同级的 droptowin-releases\\ 目录）：

    ..\\droptowin-releases\\DropToWin-v<版本>.zip     脚本版（入口 + 使用说明 + _tools）
"""

import hashlib
import os
import sys
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(REPO, "_tools")

# 脚本包：最小化。不放 README（使用说明.txt 已经够了），也不放 docs 截图
PY_ITEMS = [
    "安装.bat", "重启服务.vbs", "卸载.bat", "LICENSE",
    "_tools/allow-firewall.bat", "_tools/config.example.json", "_tools/config.default.json",
    "_tools/disable-autostart.bat", "_tools/droptowin.py",
    "_tools/enable-autostart.bat", "_tools/install.bat",
    "_tools/install.py", "_tools/start.vbs",
    "_tools/uninstall.bat", "_tools/watchdog.py", "_tools/tray.py",
]


def read_version():
    with open(os.path.join(TOOLS, "droptowin.py"), encoding="utf-8") as f:
        for line in f:
            if line.startswith("VERSION = "):
                return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit("读不到 VERSION，检查 _tools/droptowin.py")


def readme(path):
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    if not text.endswith("\n"):
        text += "\n"
    return "\ufeff" + text


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_py_zip(out):
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in PY_ITEMS:
            src = os.path.join(REPO, name.replace("/", os.sep))
            if not os.path.exists(src):
                raise SystemExit("缺文件：" + src)
            z.write(src, name)
        z.writestr("使用说明.txt",
                   readme(os.path.join(REPO, "docs", "使用说明-脚本版.txt")))


def main():
    ver = read_version()
    # 产物统一放仓库同级的 droptowin-releases\，不再散在盘根
    outdir = os.environ.get("DTW_OUT") or os.path.join(
        os.path.dirname(os.path.normpath(REPO)), "droptowin-releases")
    os.makedirs(outdir, exist_ok=True)
    z_py = os.path.join(outdir, "DropToWin-v%s.zip" % ver)

    build_py_zip(z_py)

    print()
    with zipfile.ZipFile(z_py) as z:
        n = len(z.namelist())
    print("  %-42s %7.1f KB  %d 个文件" % (os.path.basename(z_py),
                                           os.path.getsize(z_py) / 1024.0, n))
    print("  %-42s %s" % ("  sha256", sha256(z_py)[:32] + "..."))

    setup = os.path.join(outdir, "DropToWin-Setup-%s.exe" % ver)
    if os.path.isfile(setup):
        print()
        print("  %-42s %7.1f MB" % (os.path.basename(setup),
                                     os.path.getsize(setup) / (1024.0 * 1024)))
        print("  %-42s %s" % ("  sha256", sha256(setup)))
    else:
        print()
        print("  提示：没找到 %s（Inno 没装或没编译）。" % os.path.basename(setup))
    print()
    print("  版本 %s 打包完成" % ver)


if __name__ == "__main__":
    main()
