p = r"E:\iPhone_old_备份\_tools\droptowin.py"
s = open(p, encoding="utf-8").read()

old_head = '''def main():
    _load_sync_state()

    ip = lan_ip()
    quiet = "--quiet" in sys.argv
    restarting = "--restarting" in sys.argv

    # 已经在跑了：把已有实例的面板唤起来，自己悄悄退场。
    # 不这么做的话，用户再双击一次 exe 就是「端口被占 → 进程直接死」，看着像没反应。
    if not restarting and _wake_existing():
        return
'''

new_head = '''def main():
    boot_log("--- 启动 --- 编译版=%s 端口=%d 目录=%s 参数=%s"
             % (_COMPILED, PORT, HERE, " ".join(sys.argv[1:]) or "(无)"))
    _load_sync_state()

    ip = lan_ip()
    quiet = "--quiet" in sys.argv
    restarting = "--restarting" in sys.argv
    boot_log("局域网地址=%s 数据目录=%s" % (ip, BASE_DIR))

    # 已经在跑了：把已有实例的面板唤起来，自己悄悄退场。
    # 不这么做的话，用户再双击一次 exe 就是「端口被占 → 进程直接死」，看着像没反应。
    if not restarting and _wake_existing():
        boot_log("已有实例在跑，唤出它的面板后退出")
        return
'''

assert s.count(old_head) == 1
s = s.replace(old_head, new_head)

old_bind = '''    httpd = _bind_server()
'''
new_bind = '''    try:
        httpd = _bind_server()
    except Exception as exc:
        boot_log("绑定端口 %d 失败：%r" % (PORT, exc))
        raise
    boot_log("端口 %d 已绑定" % PORT)
'''
assert s.count(old_bind) == 1
s = s.replace(old_bind, new_bind)

old_tray = '''    if _COMPILED:
        try:
            import tray
            threading.Thread(target=tray.run, args=(_TrayHost(),), daemon=True).start()
        except Exception as exc:
            print(f"  托盘不可用: {exc}")
'''
new_tray = '''    boot_log("托盘开始初始化")
    if _COMPILED:
        try:
            import tray
            threading.Thread(target=tray.run, args=(_TrayHost(),), daemon=True).start()
            boot_log("托盘线程已启动")
        except Exception as exc:
            boot_log("托盘不可用：%r" % (exc,))
            print(f"  托盘不可用: {exc}")
'''
assert s.count(old_tray) == 1
s = s.replace(old_tray, new_tray)

old_wiz = '''            threading.Timer(0.8, lambda: _open_wizard(ip, PORT)).start()'''
new_wiz = '''            threading.Timer(0.8, lambda: _open_wizard(ip, PORT)).start()
            boot_log("首次运行，1 秒后打开向导")'''
assert s.count(old_wiz) == 1
s = s.replace(old_wiz, new_wiz)

# 入口兜底：任何没被接住的异常都写进日志，别让 exe 静默消失
old_entry = '''    else:
        main()'''
new_entry = '''    else:
        try:
            main()
        except SystemExit:
            raise
        except BaseException as exc:
            import traceback
            boot_log("启动失败：%r" % (exc,))
            boot_log(traceback.format_exc())
            raise'''
assert s.count(old_entry) == 1
s = s.replace(old_entry, new_entry)

open(p, "w", encoding="utf-8", newline="").write(s)
print("启动日志已接入")
