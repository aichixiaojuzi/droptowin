import re

p = r"E:\iPhone_old_备份\_tools\droptowin.py"
s = open(p, encoding="utf-8").read()

start = s.index("def do_uninstall(")
end = s.index("def _open_window(")

NEW = '''UNINSTALL_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>卸载完成 · 随手传</title>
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
  <h1>已卸载</h1>
  <p class="sub">程序和服务都清掉了，你的文件一个没动</p>
  <ul>{{STEPS}}</ul>
  <div class="note">
    收件箱、文本、发给我这三个文件夹还留着，里面的东西都在：<br>
    <code>{{DATA}}</code><br>
    确认不要了，就自己把这个文件夹删掉。
  </div>
  <div class="foot">
    <button id="open">打开这个文件夹</button>
    <button class="primary" id="done">完成</button>
  </div>
</div>
<script>
document.getElementById('open').onclick = function(){
  fetch('/open', {method:'POST'});
};
document.getElementById('done').onclick = function(){
  this.disabled = true; this.textContent = '可以关掉这个窗口了';
  fetch('/done', {method:'POST'});
};
</script>
</body></html>
"""


def _uninstall_window(steps, data_dir) -> None:
    """卸载结果的小窗口。服务已经停了，所以现起一个只管这一个页面的临时服务。"""
    rows = []
    for text, ok in steps:
        rows.append('<li%s><i></i><span>%s</span></li>'
                    % ("" if ok else ' class="warn"', html.escape(text)))
    page = (UNINSTALL_PAGE.replace("{{STEPS}}", "".join(rows))
            .replace("{{DATA}}", html.escape(data_dir)))
    body = page.encode("utf-8")

    srv = _MiniServer(body)
    _open_window("http://127.0.0.1:%d/" % srv.port, "520,560")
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
                if self.path == "/open":
                    open_path(BASE_DIR)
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


def do_uninstall(dry: bool = False, ui: bool = True) -> int:
    """卸载：删自启 → 停进程 → 撤防火墙 → 删程序（数据保留）。

    顺序不能反：先删自启再杀进程，否则 watchdog 会自己爬回来。
    程序文件删不掉多半是因为自己还在跑（exe 版），这种情况提示用户重开一次。
    """
    tag = "[试运行] " if dry else ""
    steps = []

    def add(text, ok=True):
        steps.append((text, ok))
        print(tag + text)

    startup = os.path.join(os.environ.get("APPDATA", ""),
                           r"Microsoft\\Windows\\Start Menu\\Programs\\Startup")
    gone = []
    for name in ("DropToWin.vbs", "DropToWin.lnk"):
        fp = os.path.join(startup, name)
        if not os.path.exists(fp):
            continue
        if dry:
            gone.append(name)
            continue
        try:
            os.remove(fp)
            gone.append(name)
        except Exception as exc:
            add("删除开机自启 %s 失败：%s" % (name, exc), False)
    add("已删除开机自启：%s" % "、".join(gone) if gone else "没有开机自启，跳过")

    victims = set(_pids_running(HERE))
    victims.update(_pids_on_port(PORT))
    victims.discard(os.getpid())
    if victims:
        for pid in sorted(victims):
            if not dry:
                _run(["taskkill", "/PID", str(pid), "/F", "/T"])
        add("已结束 %d 个后台进程" % len(victims))
    else:
        add("没有正在运行的进程")

    for name in ("DropToWin-8899", "iPhoneBridge-8899"):
        if not dry:
            _run(["netsh", "advfirewall", "firewall", "delete", "rule", "name=" + name])
    add("已撤销防火墙规则")

    root = os.path.dirname(HERE) if os.path.basename(HERE).lower() == "_tools" else HERE
    if dry:
        add("程序文件：将删除（数据保留）")
    elif os.path.exists(os.path.join(root, ".git")):
        add("这是源码仓库（有 .git），程序文件没删，免得把代码删了", False)
    else:
        victims_files = []
        for name in os.listdir(HERE):
            if not name.lower().endswith((".py", ".exe", ".bat", ".ps1", ".vbs")):
                continue
            fp = os.path.join(HERE, name)
            try:
                os.remove(fp)
            except Exception:
                victims_files.append(name)
        if victims_files:
            add("有 %d 个程序文件正被占用，重启后再删这个文件夹就行" % len(victims_files), False)
        else:
            add("已删除程序文件")

    if not dry:
        for d in ("收件箱", "文本", "发给我"):
            pass
    add("数据都保留着：%s" % BASE_DIR)

    print()
    print("=" * 46)
    print("  卸载完成" if not dry else "  试运行结束，什么都没改")
    print("=" * 46)
    print("  想彻底清掉，删掉这个文件夹：%s" % root)

    if ui and not dry:
        try:
            _uninstall_window(steps, BASE_DIR)
        except Exception as exc:
            print("  弹结果窗口失败：%s" % exc)
    return 0


'''

s = s[:start] + NEW + s[end:]
open(p, "w", encoding="utf-8", newline="").write(s)
print("卸载逻辑已替换")
