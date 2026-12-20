#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
友华光猫 Telnet 运维助手  ——  图形界面版
支持 PT1570-R10（联通固件）/ PT1500-H01（电信固件），均为 RTL9617C 平台。

功能：
  · 开启临时 Telnet（重启后失效）
  · 固化 Telnet 服务（重启后保持）
  · 恢复出厂设置（仅撤销 Telnet 相关改动，不影响宽带业务与光口注册）
  · 凭据速查（各机型 Web 超密 / Telnet 账号 / 提权密码 / CGI 入口）

说明：所有网络操作在后台线程执行，日志经队列回传主线程，界面不卡顿。
"""
import os, sys, time, re, socket, queue, threading, urllib.request, urllib.parse
import http.cookiejar, base64
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext

# ============================ 机型配置 ============================
MODELS = {
    'r10': {
        'name': 'PT1570-R10', 'carrier': '中国联通', 'platform': 'RTL9617C · 4GE',
        'host': '192.168.1.1',
        'web_user': 'CUAdmin', 'web_pass': 'CUAdmin',
        'telnet_user': 'yhtcAdmin', 'telnet_pass': 'Cuc@YHfw', 'su_pass': 'CUAdmin',
        'persist': 'config_xml',
        'config_file': '/var/config/config.xml',
        'persist_fields': ['MIB_TELNET_ENABLE', 'PROVINCE_TELNETCLI_ENABLE'],
        'backup_file': '/var/config/config.xml.pre_telnet_perm',
        'cgi': '—（本机走 Web 后台）',
    },
    'h01': {
        'name': 'PT1500-H01', 'carrier': '中国电信', 'platform': 'RTL9617C · 2.5G',
        'host': '192.168.1.1',
        'cgi_paths': [
            'http://192.168.1.1:8080/cgi-bin/abcdidfope94e0934jiewru8ew414.cgi',
            'http://192.168.1.1/cgi-bin/abcdidfope94e0934jiewru8ew414.cgi',
        ],
        'telnet_user': 'admin', 'telnet_pass': 'TeleCom_1234', 'su_pass': 'TeleCom_a6c3b2',
        'persist': 'autostart',
        'autostart_dir': '/opt/upt/apps',
        'autostart_file': '/opt/upt/apps/yhdiag',
        'cgi': 'http://192.168.1.1:8080/cgi-bin/abcdidfope94e0934jiewru8ew414.cgi',
    },
}
BASE = 'http://192.168.1.1'

# 配色（企业蓝 · 克制的大厂风格）
C_HEADER = '#1A56DB'
C_HEADER_D = '#163F9E'
C_ACCENT = '#2563EB'
C_OK = '#059669'
C_WARN = '#DC2626'
C_BG = '#F3F4F6'
C_CARD = '#FFFFFF'
C_TEXT = '#1F2937'
C_MUTED = '#6B7280'
C_LINE = '#E5E7EB'
FONT = 'Microsoft YaHei UI'


# ============================ 网络工具 ============================
def port_open(host, port=23, timeout=2):
    s = socket.socket(); s.settimeout(timeout)
    try:
        s.connect((host, port)); return True
    except Exception:
        return False
    finally:
        s.close()


def http_get(url, timeout=6):
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode('utf-8', 'replace'), r.url
    except Exception as e:
        return None, '', repr(e)


def detect_model():
    if port_open('192.168.1.1', 8080):
        return 'h01'
    st, body, _ = http_get(BASE + '/admin/login_admin.asp', timeout=6)
    if st == 200 and ('postTableEncrypt' in body or 'Unicom' in body):
        return 'r10'
    return None


def clean(x):
    x = re.sub(rb'\xff[\xfb\xfc\xfd\xfe][\x00-\xff]', b'', x)
    x = re.sub(rb'\x1b\[[0-9;]*[A-Za-z]', b'', x)
    return re.sub(rb'[^\x20-\x7e\n\r]', b'', x).decode('utf-8', 'replace')


class Telnet:
    def __init__(self, host, user, passwd, timeout=15):
        self.s = socket.create_connection((host, 23), timeout=timeout)
        self.s.settimeout(1)
        self.user, self.passwd = user, passwd

    def pump(self, t=1.0):
        end = time.time() + t; out = b''
        while time.time() < end:
            self.s.settimeout(max(0.05, min(0.25, end - time.time())))
            try:
                d = self.s.recv(65536)
                if d: out += d
            except Exception:
                pass
        return clean(out)

    def send(self, cmd, t=1.0):
        self.s.sendall((cmd + '\n').encode()); time.sleep(0.15)
        return self.pump(t)

    def login(self):
        self.pump(1.2); self.send(self.user, 0.7); self.send(self.passwd, 0.9)

    def root(self, su_pass):
        self.send('su', 0.7); self.send(su_pass, 1.0)
        return 'uid=0(root)' in self.send('id', 1.0)

    def close(self):
        try: self.s.close()
        except Exception: pass


def get_root(cfg, log):
    if not port_open(cfg['host']):
        log('[错误] Telnet 端口未开放，请先执行「开启临时 Telnet」。', 'err'); return None
    log('正在建立 Telnet 会话…')
    t = Telnet(cfg['host'], cfg['telnet_user'], cfg['telnet_pass'])
    t.login()
    log('正在提权至管理员…')
    if not t.root(cfg['su_pass']):
        log('[错误] 提权失败：提权密码有误，或触发了连续错误锁定（请等待 60 秒后重试）。', 'err')
        t.close(); return None
    log('[成功] 已获取管理员权限。', 'ok')
    return t


def _csum(s):
    c = 0
    for i in range(0, len(s), 4):
        ch = s[i:i+4]
        if len(ch) == 4:
            c += (ord(ch[0]) << 24) + (ord(ch[1]) << 16) + (ord(ch[2]) << 8) + ord(ch[3])
        else:
            for j, x in enumerate(ch):
                c += (ord(x) << (24 - 8 * j))
    c = (c & 0xffff) + (c >> 16)
    return (~(c & 0xffff)) & 0xffff


def _ef(v):
    v = urllib.parse.quote(v, safe='')
    for a, b in [('!', '%21'), ("'", '%27'), ('(', '%28'), (')', '%29'), ('~', '%7E'), ('%20', '+')]:
        v = v.replace(a, b)
    return v


def r10_web_login(op, user, pwd):
    html = op.open(BASE + '/admin/login_admin.asp', timeout=8).read().decode('utf-8', 'replace')
    m = re.search(r"name='csrftoken' value='([^']+)'", html)
    tok = m.group(1) if m else ''
    p = base64.b64encode(pwd.encode()).decode()
    fields = [('psd1', p), ('psd', p), ('username', user), ('submit.htm?login_admin.asp', 'Send')]
    flag = _csum(''.join('%s=%s&' % (n, _ef(v)) for n, v in fields))
    data = {'psd1': p, 'psd': p, 'username': user, 'submit.htm?login_admin.asp': 'Send',
            'postSecurityFlag': str(flag), 'csrftoken': tok}
    req = urllib.request.Request(BASE + '/boaform/admin/formLogin', data=urllib.parse.urlencode(data).encode(),
        headers={'Content-Type': 'application/x-www-form-urlencoded', 'Referer': BASE + '/admin/login_admin.asp'})
    r = op.open(req, timeout=8); out = r.read(2000).decode('utf-8', 'replace')
    return '密码错误' not in out


def r10_web_form(op, telneten):
    v = op.open(BASE + '/bd/vermod.asp', timeout=8).read().decode('utf-8', 'replace')
    tok = re.search(r"name='csrftoken' value='([^']+)'", v).group(1)
    fields = [('telneten', str(telneten)), ('submit-url', '/bd/vermod.asp')]
    flag = _csum(''.join('%s=%s&' % (n, _ef(val)) for n, val in fields))
    data = {'telneten': str(telneten), 'submit-url': '/bd/vermod.asp',
            'postSecurityFlag': str(flag), 'csrftoken': tok}
    req = urllib.request.Request(BASE + '/boaform/formTelnetEnable', data=urllib.parse.urlencode(data).encode(),
        headers={'Content-Type': 'application/x-www-form-urlencoded', 'Referer': BASE + '/bd/vermod.asp'})
    try: op.open(req, timeout=8).read(1000)
    except Exception: pass


def r10_session():
    cj = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))


# ============================ 业务动作 ============================
def act_open(cfg, log, model):
    log('【开启临时 Telnet】开始，机型：%s' % cfg['name'])
    if model == 'r10':
        op = r10_session()
        log('正在通过管理后台认证…')
        if not r10_web_login(op, cfg['web_user'], cfg['web_pass']):
            log('[错误] 管理后台认证失败，请确认超密。', 'err'); return
        log('正在提交临时开启指令…')
        r10_web_form(op, 1)
    else:
        log('正在触发隐藏服务入口…')
        ok = None
        for url in cfg['cgi_paths']:
            st, _, _ = http_get(url, timeout=8)
            if st == 200: ok = url; break
        if not ok:
            log('[错误] 所有入口均访问失败，请确认设备在线。', 'err'); return
        log('入口触发成功。', 'ok')
    time.sleep(1)
    state = port_open(cfg['host'])
    log(('[成功] Telnet 服务已开启，端口 23 可用（重启后失效）。' if state else '[警告] 端口 23 暂未开放，请稍后重试。'),
        'ok' if state else 'warn')


def act_persist(cfg, log, model):
    log('【固化 Telnet 服务】开始，机型：%s' % cfg['name'])
    t = get_root(cfg, log)
    if not t: return
    if model == 'r10':
        cf, bak = cfg['config_file'], cfg['backup_file']
        log('正在备份原始配置…')
        t.send('cp -f %s %s && echo BACKUP_OK' % (cf, bak), 1.5)
        log('正在写入持久化开关…')
        for fld in cfg['persist_fields']:
            cmd = "sed -i 's/Name=\\\"%s\\\" Value=\\\"0\\\"/Name=\\\"%s\\\" Value=\\\"1\\\"/' %s" % (fld, fld, cf)
            t.send(cmd, 1.2)
        after = t.send('grep -inE "MIB_TELNET_ENABLE|PROVINCE_TELNETCLI_ENABLE" %s' % cf, 2.0)
        t.send('sync && echo SYNC_OK', 1.2); t.close()
        ok = all(('%s" Value="1"' % f) in after for f in cfg['persist_fields'])
        log(('[成功] 持久化开关已写入。' if ok else '[错误] 写入校验未通过，请检查日志。'), 'ok' if ok else 'err')
        log('提示：重启设备后固化设置生效。')
    else:
        adir, afile, cgi0 = cfg['autostart_dir'], cfg['autostart_file'], cfg['cgi_paths'][0]
        w = t.send('command -v wget || ls /bin/wget /usr/bin/wget 2>/dev/null', 1.2)
        if 'wget' not in w:
            log('[警告] 未检测到 wget，固化脚本可能无法生效。', 'warn')
        lines = [
            '#!/bin/sh',
            '# telnet autostart by WorkBuddy',
            "(sleep 20; for i in 1 2 3 4 5 6 7 8; do wget -q -O /dev/null '%s' 2>/dev/null && break; sleep 10; done)" % cgi0,
            'if [ -x /bin/yhdiag_orig ]; then',
            '  /bin/yhdiag_orig &',
            'elif [ -x /bin/yhdiag ]; then',
            '  /bin/yhdiag &',
            'fi',
            'exit 0',
        ]
        log('正在写入开机自启脚本…')
        t.send('mkdir -p %s' % adir)
        t.send('[ -f %s ] && cp %s %s.bak' % (afile, afile, afile))
        t.send(': > %s' % afile)
        for line in lines:
            esc = line.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$')
            t.send('echo "%s" >> %s' % (esc, afile))
        t.send('chmod +x %s' % afile)
        chk = t.send('ls -l %s' % afile, 1.2); t.close()
        ok = afile.split('/')[-1] in chk
        log(('[成功] 开机自启脚本已写入。' if ok else '[错误] 写入校验未通过。'), 'ok' if ok else 'err')
        log('提示：重启设备后固化设置生效。请勿在设备上执行 killall telnetd。')


def act_restore(cfg, log, model):
    log('【恢复出厂设置】开始（仅恢复 Telnet 相关设置）…')
    t = get_root(cfg, log)
    if not t: return
    if model == 'r10':
        cf, bak = cfg['config_file'], cfg['backup_file']
        log('正在还原 Telnet 持久化开关…')
        has_bak = 'No such file' not in t.send('ls -l %s' % bak, 1.2)
        if has_bak:
            t.send('cp -f %s %s && echo RESTORE_OK' % (bak, cf), 1.5)
            log('已从备份还原原始配置。', 'ok')
        else:
            for fld in cfg['persist_fields']:
                cmd = "sed -i 's/Name=\\\"%s\\\" Value=\\\"1\\\"/Name=\\\"%s\\\" Value=\\\"0\\\"/' %s" % (fld, fld, cf)
                t.send(cmd, 1.2)
            log('未找到备份，已将持久化开关复位为关闭。', 'warn')
        t.send('sync && echo SYNC_OK', 1.2)
        log('正在关闭当前 Telnet 服务…')
        op = r10_session()
        if r10_web_login(op, cfg['web_user'], cfg['web_pass']):
            r10_web_form(op, 0)
        t.close()
        log('[成功] 已恢复出厂 Telnet 设置。重启设备后完全生效。', 'ok')
    else:
        afile = cfg['autostart_file']
        log('正在移除开机自启脚本…')
        t.send('[ -f %s.bak ] && cp -f %s.bak %s && rm -f %s.bak && echo RESTORED' % (afile, afile, afile, afile), 1.5)
        t.send('rm -f %s && echo REMOVED' % afile, 1.2)
        chk = t.send('ls -l %s 2>/dev/null || echo GONE' % afile, 1.2)
        t.close()
        ok = 'GONE' in chk
        log(('[成功] 开机自启脚本已清除。' if ok else '[警告] 请检查脚本是否仍存在。'), 'ok' if ok else 'warn')
        log('提示：重启设备后，Telnet 将恢复为出厂关闭状态。')


def act_status(cfg, log, model):
    log('【状态检测】机型：%s · 地址：%s' % (cfg['name'], cfg['host']))
    log('端口 23：%s' % ('开放（Telnet 已开启）' if port_open(cfg['host']) else '未开放'))
    if model == 'h01':
        log('入口 8080：%s' % ('可用' if port_open(cfg['host'], 8080) else '不可用'))


# ============================ 大厂风格按钮 ============================
class ActionButton(tk.Frame):
    """卡片式操作按钮：主操作 / 次要操作 / 危险操作三级视觉，支持 hover 与禁用态。
    用 Frame 模拟按钮而非 tk.Button 内嵌控件，规避 Windows 下子控件吞掉点击事件的问题。"""
    THEMES = {
        'primary':   dict(bg=C_ACCENT,  fg='#FFFFFF', sub='#DBEAFE', hover='#1D4ED8', edge=C_ACCENT,  num='#1E40AF', numfg='#FFFFFF'),
        'secondary': dict(bg='#FFFFFF', fg=C_TEXT,    sub=C_MUTED,  hover='#EFF6FF', edge='#BFDBFE', num='#DBEAFE', numfg=C_ACCENT),
        'danger':    dict(bg='#FFFFFF', fg=C_WARN,    sub='#B91C1C', hover='#FEF2F2', edge='#FCA5A5', num='#FEE2E2', numfg=C_WARN),
    }

    def __init__(self, master, num, title, desc, style, command):
        t = self.THEMES[style]
        self.t = t; self.command = command; self.enabled = True
        super().__init__(master, bg=t['bg'], highlightbackground=t['edge'],
                         highlightthickness=1, cursor='hand2')
        self.badge = tk.Frame(self, bg=t['num'], width=30, height=30)
        self.badge.pack(side='left', padx=(12, 10), pady=12)
        self.badge.pack_propagate(False)
        self.badge_lbl = tk.Label(self.badge, text=num, bg=t['num'], fg=t['numfg'],
                                  font=(FONT, 14, 'bold'))
        self.badge_lbl.place(relx=0.5, rely=0.5, anchor='center')
        self.txt = tk.Frame(self, bg=t['bg']); self.txt.pack(side='left', fill='x', expand=True, pady=10)
        self.title_lbl = tk.Label(self.txt, text=title, bg=t['bg'], fg=t['fg'],
                                  font=(FONT, 11, 'bold'), anchor='w')
        self.title_lbl.pack(anchor='w')
        self.desc_lbl = tk.Label(self.txt, text=desc, bg=t['bg'], fg=t['sub'],
                                 font=(FONT, 8), anchor='w')
        self.desc_lbl.pack(anchor='w', pady=(2, 0))
        self._bind_all(self, '<Button-1>', self._on_click)
        self._bind_all(self, '<Enter>', self._on_enter)
        self._bind_all(self, '<Leave>', self._on_leave)

    def _bind_all(self, w, seq, fn):
        w.bind(seq, fn)
        for c in w.winfo_children():
            self._bind_all(c, seq, fn)

    def _on_click(self, e):
        if self.enabled: self.command()

    def _on_enter(self, e):
        if self.enabled: self._paint(self.t['hover'])

    def _on_leave(self, e):
        if self.enabled: self._paint(self.t['bg'])

    def _paint(self, bg):
        self.configure(bg=bg); self.txt.configure(bg=bg)
        self.title_lbl.configure(bg=bg); self.desc_lbl.configure(bg=bg)

    def set_enabled(self, on):
        self.enabled = on
        self.configure(cursor='hand2' if on else 'arrow')
        if on:
            self._paint(self.t['bg'])
            self.title_lbl.configure(fg=self.t['fg']); self.desc_lbl.configure(fg=self.t['sub'])
            self.badge.configure(bg=self.t['num']); self.badge_lbl.configure(bg=self.t['num'])
        else:
            self._paint('#F3F4F6')
            self.title_lbl.configure(fg='#9CA3AF'); self.desc_lbl.configure(fg='#D1D5DB')
            self.badge.configure(bg='#E5E7EB'); self.badge_lbl.configure(bg='#E5E7EB')


# ============================ 图形界面 ============================
class App:
    def __init__(self, root):
        self.root = root
        self.model = 'r10'
        self.q = queue.Queue()
        self.busy = False
        root.title('友华光猫 Telnet 运维助手')
        # 自适应屏幕：窗口永远不超出可视区域，避免底部日志区被挤出屏幕
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        win_w = min(1080, int(sw * 0.94))
        win_h = min(780, int(sh * 0.88))
        x = (sw - win_w) // 2
        y = max(0, (sh - win_h) // 2 - 30)
        root.geometry('%dx%d+%d+%d' % (win_w, win_h, x, y))
        root.minsize(780, 580)
        root.configure(bg=C_BG)
        self._build()
        self._poll()
        threading.Thread(target=self._boot_detect, daemon=True).start()

    # ---- 界面构建 ----
    def _build(self):
        # 顶部品牌栏
        hd = tk.Frame(self.root, bg=C_HEADER, height=82)
        hd.pack(fill='x', side='top')
        hd.pack_propagate(False)
        logo = tk.Frame(hd, bg=C_HEADER_D, width=50, height=50)
        logo.pack(side='left', padx=(22, 14), pady=16)
        logo.pack_propagate(False)
        tk.Label(logo, text='YH', fg='white', bg=C_HEADER_D,
                 font=(FONT, 17, 'bold')).place(relx=0.5, rely=0.5, anchor='center')
        tt = tk.Frame(hd, bg=C_HEADER)
        tt.pack(side='left', pady=14)
        tk.Label(tt, text='友华光猫 Telnet 运维助手', fg='white', bg=C_HEADER,
                 font=(FONT, 17, 'bold')).pack(anchor='w')
        tk.Label(tt, text='PT1570-R10 / PT1500-H01  ·  RTL9617C 平台  ·  企业级运维工具',
                 fg='#C7D7F5', bg=C_HEADER, font=(FONT, 9)).pack(anchor='w', pady=(3, 0))
        tk.Label(hd, text='v1.3', fg='#C7D7F5', bg=C_HEADER,
                 font=(FONT, 10)).pack(side='right', padx=24)

        # 底部状态栏（先占位，保证主体区域不被挤压）
        bar = tk.Frame(self.root, bg='#E8EDF5', height=28)
        bar.pack(fill='x', side='bottom')
        self.status = tk.Label(bar, text='就绪', bg='#E8EDF5', fg=C_MUTED, font=(FONT, 9), anchor='w')
        self.status.pack(side='left', padx=16)
        tk.Label(bar, text='⚠ 请勿在设备上执行 killall telnetd', bg='#E8EDF5', fg='#B45309',
                 font=(FONT, 9)).pack(side='right', padx=16)

        # 主体：grid 布局，行权重让日志区独占剩余空间
        body = tk.Frame(self.root, bg=C_BG)
        body.pack(fill='both', expand=True, padx=20, pady=16)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=0)
        body.rowconfigure(0, weight=1)

        left = tk.Frame(body, bg=C_BG)
        left.grid(row=0, column=0, sticky='nsew')
        right = tk.Frame(body, bg=C_BG, width=300)
        right.grid(row=0, column=1, sticky='nsew', padx=(18, 0))
        right.grid_propagate(False)
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)

        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=0)              # 设备选择
        left.rowconfigure(1, weight=0)              # 运维操作
        left.rowconfigure(2, weight=1, minsize=200) # 操作日志（保底 200px）

        # 机型卡片
        dev = self._card(left, '设备选择', '')
        dev.grid(row=0, column=0, sticky='ew', pady=(0, 12))
        self.model_var = tk.StringVar(value='r10')
        row = tk.Frame(dev, bg=C_CARD); row.pack(fill='x', padx=16, pady=(2, 6))
        self.rb = {}
        for key in ('r10', 'h01'):
            m = MODELS[key]
            rb = tk.Radiobutton(row, text='  %s  ·  %s' % (m['name'], m['carrier']),
                                variable=self.model_var, value=key, command=self._on_model,
                                bg=C_CARD, fg=C_TEXT, activebackground=C_CARD,
                                selectcolor=C_CARD, font=(FONT, 10, 'bold'), anchor='w')
            rb.pack(side='left', padx=(0, 26))
            self.rb[key] = rb
        self.dev_info = tk.Label(dev, text='', bg=C_CARD, fg=C_MUTED, font=(FONT, 9), anchor='w')
        self.dev_info.pack(fill='x', padx=16, pady=(0, 8))

        # 功能卡片：三个大厂风格按钮横排（主 / 次 / 危险）
        ops = self._card(left, '运维操作', '选择操作后将在设备端执行，请保持网络连通')
        ops.grid(row=1, column=0, sticky='ew', pady=(0, 12))
        obtn = tk.Frame(ops, bg=C_CARD); obtn.pack(fill='x', padx=16, pady=(4, 14))
        for i in range(3):
            obtn.columnconfigure(i, weight=1)
        self.btn_open = ActionButton(obtn, '①', '开启临时 Telnet', '立即开启 · 重启后失效', 'primary',
                                     lambda: self._run('临时开启', act_open, False))
        self.btn_persist = ActionButton(obtn, '②', '固化 Telnet 服务', '写入持久配置 · 重启保持', 'secondary',
                                        lambda: self._run('固化服务', act_persist, False))
        self.btn_restore = ActionButton(obtn, '③', '恢复出厂设置', '仅撤销 Telnet 改动', 'danger',
                                        lambda: self._run('恢复出厂', act_restore, True))
        for i, b in enumerate((self.btn_open, self.btn_persist, self.btn_restore)):
            b.grid(row=0, column=i, sticky='nsew', padx=(0 if i == 0 else 12, 0))
        self.act_buttons = (self.btn_open, self.btn_persist, self.btn_restore)

        # 日志卡片：独占剩余高度，保证始终可见；点击操作会自动刷新
        logc = self._card(left, '操作日志', '点击任意操作后自动刷新并实时回显')
        logc.grid(row=2, column=0, sticky='nsew')
        self.logbox = scrolledtext.ScrolledText(logc, bg='#FBFCFE', fg=C_TEXT,
                                                font=('Consolas', 10), relief='flat',
                                                wrap='word', padx=10, pady=8)
        self.logbox.pack(fill='both', expand=True, padx=14, pady=(4, 14))
        self.logbox.configure(state='disabled')
        for tag, col in [('ok', C_OK), ('err', C_WARN), ('warn', '#B45309'), ('info', C_MUTED)]:
            self.logbox.tag_configure(tag, foreground=col)

        # 右侧凭据速查：只读输入框，鼠标可任意框选 + Ctrl+C 复制
        cred = self._card(right, '凭据速查', '鼠标框选即可复制')
        cred.pack(fill='both', expand=True)
        self.cred_body = tk.Frame(cred, bg=C_CARD)
        self.cred_body.pack(fill='both', expand=True, padx=14, pady=(4, 6))

        self._refresh_cred()

    def _card(self, parent, title, subtitle):
        f = tk.Frame(parent, bg=C_CARD, highlightbackground=C_LINE, highlightthickness=1)
        h = tk.Frame(f, bg=C_CARD); h.pack(fill='x', padx=16, pady=(10, 0))
        tk.Label(h, text=title, bg=C_CARD, fg=C_TEXT, font=(FONT, 11, 'bold')).pack(anchor='w')
        if subtitle:
            tk.Label(h, text=subtitle, bg=C_CARD, fg=C_MUTED, font=(FONT, 8)).pack(anchor='w', pady=(1, 0))
        return f

    def _refresh_cred(self):
        for w in self.cred_body.winfo_children():
            w.destroy()
        m = MODELS[self.model]
        self.dev_info.configure(text='%s  ·  %s  ·  管理地址 %s' % (m['carrier'], m['platform'], m['host']))
        tk.Label(self.cred_body, text='每项独立，鼠标框选即可复制；或点 ⧉ 一键复制',
                 bg=C_CARD, fg=C_MUTED, font=(FONT, 8), wraplength=250, justify='left').pack(anchor='w', pady=(0, 4))
        if self.model == 'r10':
            rows = [
                ('Web 用户名', 'CUAdmin', False),
                ('Web 密码', 'CUAdmin', False),
                ('Telnet 用户名', 'yhtcAdmin', False),
                ('Telnet 密码', 'Cuc@YHfw', False),
                ('提权密码', 'CUAdmin', False),
            ]
        else:
            rows = [
                ('Telnet 用户名', 'admin', False),
                ('Telnet 密码', 'TeleCom_1234', False),
                ('提权密码', 'TeleCom_a6c3b2', False),
                ('隐藏 CGI 入口',
                 '主 http://192.168.1.1:8080/cgi-bin/abcdidfope94e0934jiewru8ew414.cgi\n'
                 '备 http://192.168.1.1/cgi-bin/abcdidfope94e0934jiewru8ew414.cgi', True),
            ]
        for label, val, multi in rows:
            r = tk.Frame(self.cred_body, bg=C_CARD)
            r.pack(fill='x', pady=4)
            tk.Label(r, text=label, bg=C_CARD, fg=C_MUTED, font=(FONT, 9), width=12, anchor='w').pack(side='left')
            if multi:
                # 长地址用可换行文本框，完整可见且仍可鼠标框选 + Ctrl+C
                box = tk.Text(r, height=2, font=(FONT, 8), relief='flat', bd=0,
                              bg='#F3F6FB', fg=C_TEXT, wrap='word',
                              highlightthickness=1, highlightbackground=C_LINE,
                              selectbackground=C_ACCENT, selectforeground='white')
                box.insert('1.0', val)
                box.configure(state='disabled')
                box.pack(side='left', fill='x', expand=True, padx=(4, 2), pady=1)
            else:
                e = tk.Entry(r, font=(FONT, 9), relief='flat', bd=0,
                             bg='#F3F6FB', readonlybackground='#F3F6FB', fg=C_TEXT,
                             highlightthickness=1, highlightbackground=C_LINE,
                             selectbackground=C_ACCENT, selectforeground='white')
                e.insert(0, val)          # 必须先 insert 再切 readonly，否则内容为空
                e.configure(state='readonly')
                e.pack(side='left', fill='x', expand=True, padx=(4, 2), ipady=3)
            cp = tk.Label(r, text='⧉', bg=C_CARD, fg=C_ACCENT, font=(FONT, 12), cursor='hand2')
            cp.pack(side='right')
            cp.bind('<Button-1>', lambda ev, x=val: self._copy(x))

    def _copy(self, val):
        try:
            self.root.clipboard_clear(); self.root.clipboard_append(val)
            self.status.configure(text='已复制：%s' % val)
        except Exception:
            pass

    def _on_model(self):
        self.model = self.model_var.get()
        self._refresh_cred()
        self._log('已切换机型：%s' % MODELS[self.model]['name'], 'info')

    # ---- 日志与任务 ----
    def _log(self, msg, level='info'):
        self.q.put(('log', msg, level))

    def _reset_log(self, title):
        """点击操作后自动刷新日志区，写入本次操作抬头。"""
        self.logbox.configure(state='normal')
        self.logbox.delete('1.0', 'end')
        self.logbox.insert('end', '━━ %s ━━\n' % title, 'info')
        self.logbox.see('end')
        self.logbox.configure(state='disabled')

    def _poll(self):
        try:
            while True:
                kind, a, b = self.q.get_nowait()
                if kind == 'log':
                    ts = time.strftime('%H:%M:%S')
                    self.logbox.configure(state='normal')
                    self.logbox.insert('end', '[%s] %s\n' % (ts, a), b)
                    self.logbox.see('end')
                    self.logbox.configure(state='disabled')
                elif kind == 'done':
                    self.busy = False
                    self.status.configure(text=a)
                    for btn in self.act_buttons:
                        btn.set_enabled(True)
                elif kind == 'model':
                    self.model = a
                    self.model_var.set(a)
                    self._refresh_cred()
        except queue.Empty:
            pass
        self.root.after(120, self._poll)

    def _boot_detect(self):
        self._log('正在识别当前连接的设备…', 'info')
        m = detect_model()
        if m:
            self.q.put(('model', m, ''))
            self._log('识别成功：%s。凭据速查已同步。' % MODELS[m]['name'], 'ok')
        else:
            self._log('未能自动识别设备，请手动选择机型。', 'warn')

    def _run(self, title, action, confirm):
        if self.busy:
            messagebox.showinfo('提示', '当前有操作正在进行，请稍候。'); return
        if confirm:
            if not messagebox.askyesno(
                    '危险操作 · 二次确认',
                    '确定要执行「%s」吗？\n\n'
                    '• 本操作仅恢复 Telnet 相关设置（关闭服务、还原持久化开关、移除开机脚本）。\n'
                    '• 不会修改宽带账号、光口注册、业务 VLAN 等配置。\n'
                    '• 操作完成后建议重启光猫以完全生效。' % title,
                    icon='warning'):
                self._log('已取消「%s」操作。' % title, 'warn')
                return
        self.busy = True
        self.status.configure(text='正在执行：%s …' % title)
        for btn in self.act_buttons:
            btn.set_enabled(False)
        self._reset_log(title)  # 点击后自动刷新日志
        cfg = MODELS[self.model]

        def worker():
            try:
                action(cfg, self._log, self.model)
            except Exception as e:
                self._log('[异常] %s' % e, 'err')
            self.q.put(('done', '操作结束：%s' % title, ''))

        threading.Thread(target=worker, daemon=True).start()


def main():
    root = tk.Tk()
    try:
        root.call('tk', 'scaling', 1.0)
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
