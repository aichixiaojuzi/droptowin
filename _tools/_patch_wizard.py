import re

p = r"E:\iPhone_old_备份\_tools\droptowin.py"
s = open(p, encoding="utf-8").read()
orig = s

# ---------- 1) 整体压缩：窗口 580 高内放得下，不出现滚动条
s = s.replace(
    "body{margin:0;padding:22px 20px 28px;background:var(--bg);color:var(--txt);",
    "body{margin:0;padding:16px 20px 18px;background:var(--bg);color:var(--txt);")
s = s.replace("min-height:calc(100vh - 50px)}", "min-height:calc(100vh - 34px)}")
s = s.replace(".topbar{display:flex;align-items:center;gap:12px;height:26px;margin-bottom:22px}",
              ".topbar{display:flex;align-items:center;gap:12px;height:26px;margin-bottom:14px}")
s = s.replace(".stage{flex:1;min-height:392px}", ".stage{flex:1;min-height:0}")
s = s.replace(".foot{display:flex;align-items:center;gap:10px;margin-top:auto;padding-top:24px}",
              ".foot{display:flex;align-items:center;gap:10px;margin-top:auto;padding-top:14px}")

# ---------- 2) 任务栏示意图：高度收到 150，箭头加回来
s = s.replace(".tb{position:relative;height:160px;", ".tb{position:relative;height:152px;")
s = s.replace(".pop{position:absolute;right:10px;bottom:44px;width:262px;height:172px;",
              ".pop{position:absolute;right:108px;bottom:44px;width:262px;height:172px;")
s = s.replace(".cur{position:absolute;right:226px;bottom:6px;",
              ".cur{position:absolute;right:250px;bottom:6px;")
s = s.replace("16%{opacity:1;transform:translate(47px,-2px)}",
              "16%{opacity:1;transform:translate(77px,-2px)}")
s = s.replace("20%{opacity:1;transform:translate(47px,-2px)}",
              "20%{opacity:1;transform:translate(77px,-2px)}")
s = s.replace("24%{opacity:1;transform:translate(47px,-2px)}",
              "24%{opacity:1;transform:translate(77px,-2px)}")
s = s.replace("74%{opacity:1;transform:translate(47px,-2px)}",
              "74%{opacity:1;transform:translate(77px,-2px)}")
s = s.replace("84%,100%{opacity:0;transform:translate(47px,-2px)}}",
              "84%,100%{opacity:0;transform:translate(77px,-2px)}}")

# 箭头（Win11 溢出区的 ^）：粗一点、圆头，照着系统里那个样子
chev = ('<svg width="13" height="9" viewBox="0 0 13 9" aria-hidden="true">'
        '<path d="M1.5 7.4 L6.5 2.3 L11.5 7.4" fill="none" stroke="#1a1a18" '
        'stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"/></svg>')
s = s.replace('''          <div class="tb-r">
            <div class="appico"><i></i></div>''',
              '''          <div class="tb-r">
            ''' + chev + '''
            <div class="appico"><i></i></div>''')

# ---------- 3) 说明行 / 提示行压紧
s = s.replace(".acts li{padding:9px 0;border-bottom:1px solid var(--line);line-height:1.6}",
              ".acts li{padding:7px 0;border-bottom:1px solid var(--line);line-height:1.55}")
s = s.replace('data-k="s3n">没看到图标？点任务栏上的 <b>^</b> 展开隐藏区域，把它拖到任务栏上就固定住了。',
              'data-k="s3n">没看到图标？点任务栏的 <b>^</b> 展开隐藏区域，拖到任务栏上就固定住了。')

# ---------- 4) 第 4 步压紧
s = s.replace(".done .dot{display:inline-block;width:52px;height:52px;border-radius:50%;\n"
              "    background:#e8f7ee;color:var(--ok);font-size:28px;line-height:52px}",
              ".done .dot{display:inline-block;width:44px;height:44px;border-radius:50%;\n"
              "    background:#e8f7ee;color:var(--ok);font-size:24px;line-height:44px}")
s = s.replace("ol.steps4 li{counter-increment:n;position:relative;padding:10px 0 10px 30px;",
              "ol.steps4 li{counter-increment:n;position:relative;padding:8px 0 8px 30px;")
s = s.replace("ol.steps4{margin:16px 0;", "ol.steps4{margin:12px 0;")
s = s.replace(".mini{display:flex;gap:14px;align-items:center;background:#fff;border:1px solid var(--line);\n"
              "    border-radius:12px;padding:11px 13px;",
              ".mini{display:flex;gap:14px;align-items:center;background:#fff;border:1px solid var(--line);\n"
              "    border-radius:12px;padding:9px 12px;")

# ---------- 5) 防火墙提示：查不出来也要给按钮
s = s.replace(
    '''      <div class="note warn" id="fwNote" hidden>
        <span data-k="fwFix">防火墙没放行，手机连不上。</span>
        <button id="fixFw" data-k="fix">修复</button>
      </div>''',
    '''      <div class="note warn" id="fwNote" hidden>
        <span id="fwText" data-k="fwFix">Windows 防火墙没放行，手机连不上。</span>
        <button id="fixFw" data-k="fix">一键放行</button>
      </div>''')

s = s.replace(
    '''  if (d.firewall === true) mark('ck-fw', 'ok', LANG === 'en' ? T.en.allowed : '已放行');
  else if (d.firewall === false) { mark('ck-fw', 'bad', LANG === 'en' ? T.en.blocked : '未放行'); document.getElementById('fwNote').hidden = false; }
  else mark('ck-fw', '', LANG === 'en' ? T.en.unknown : '未知');''',
    '''  var fw = document.getElementById('fwNote'), ft = document.getElementById('fwText');
  if (d.firewall === true) {
    mark('ck-fw', 'ok', LANG === 'en' ? T.en.allowed : '已放行');
  } else if (d.firewall === false) {
    mark('ck-fw', 'bad', LANG === 'en' ? T.en.blocked : '未放行');
    ft.innerHTML = LANG === 'en' ? T.en.fwFix : 'Windows 防火墙没放行，手机连不上。';
    fw.hidden = false;
  } else {
    /* 查不出来也得给个按钮 —— 之前这里只显示"未知"，用户无处可点 */
    mark('ck-fw', 'bad', LANG === 'en' ? T.en.unknown : '未知');
    ft.innerHTML = LANG === 'en' ? T.en.fwUnknown : '没查到防火墙状态，建议直接放行一次。';
    fw.hidden = false;
  }''')

s = s.replace('fwFix:"The firewall is blocking your phone.", fix:"Fix",',
              'fwFix:"Windows Firewall is blocking your phone.",\n'
              '    fwUnknown:"Could not read the firewall state. Just allow it once.",\n'
              '    fix:"Allow",')

open(p, "w", encoding="utf-8", newline="").write(s)
print("patched, changed:", s != orig)
