#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
友华光猫 Telnet 运维助手  ——  图形界面版
支持 PT1570-R10（联通固件）/ PT1500-H01、PT1570-H10-CT（电信固件），均为 RTL9617C 平台。

功能：
  · 开启临时 Telnet（重启后失效）
  · 固化 Telnet 服务（重启后保持）
  · 恢复出厂设置（仅撤销 Telnet 相关改动，不影响宽带业务与光口注册）
  · 凭据速查（各机型 Web 超密 / Telnet 账号 / su 提权密码 / CGI 入口）

说明：所有网络操作在后台线程执行，日志经队列回传主线程，界面不卡顿。
"""
import os, sys, time, re, socket, queue, threading, subprocess, urllib.request, urllib.parse
import http.cookiejar, base64
import tkinter as tk
from tkinter import ttk, messagebox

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
            'http://{h}:8080/cgi-bin/abcdidfope94e0934jiewru8ew414.cgi',
            'http://{h}/cgi-bin/abcdidfope94e0934jiewru8ew414.cgi',
        ],
        'telnet_user': 'admin', 'telnet_pass': 'TeleCom_1234', 'su_pass': 'TeleCom_a6c3b2',
        'mac_su': True,
        'persist': 'autostart',
        'autostart_dir': '/opt/upt/apps',
        'autostart_file': '/opt/upt/apps/yhdiag',
        'cgi': 'http://{h}:8080/cgi-bin/abcdidfope94e0934jiewru8ew414.cgi',
    },
    'h10ct': {
        'name': 'PT1570-H10-CT', 'carrier': '中国电信', 'platform': 'RTL9617C · 2.5G',
        'host': '192.168.1.1',
        'enable_paths': [
            'http://{h}:8080/enableTelnet.cmd',
        ],
        'enable_persistent': True,
        'telnet_user': 'admin', 'telnet_pass': 'TeleCom_1234', 'su_pass': '',
        'mac_su': True,
        'persist': 'direct_cmd',
        'enable_entry': 'http://{h}:8080/enableTelnet.cmd',
    },
}

# 配色（蓝白 · 克制的大厂风格）
C_ACCENT = '#2563EB'
C_OK = '#059669'
C_WARN = '#DC2626'
C_CARD = '#FFFFFF'
C_TEXT = '#1F2937'
C_MUTED = '#6B7280'
FONT = 'Microsoft YaHei UI'

# 光猫地址：界面里可以改，改完后所有请求都跟着走
HOST = '192.168.1.1'


def base():
    return 'http://%s' % HOST


def set_host(v):
    """规范化输入：去掉 http:// 前缀和路径，只留 IP / 主机名。"""
    global HOST
    v = re.sub(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', '', (v or '').strip())
    v = v.split('/')[0].strip() or '192.168.1.1'
    HOST = v
    return HOST


MAC_RE = r'(?:[0-9a-fA-F]{2}[-:]){5}[0-9a-fA-F]{2}'


def normalize_mac(value):
    """从完整 MAC 文本中提取并统一为小写冒号格式；无法识别时返回空串。"""
    m = re.search(MAC_RE, value or '')
    if not m:
        return ''
    mac = m.group(0).replace('-', ':').lower()
    if mac in ('00:00:00:00:00:00', 'ff:ff:ff:ff:ff:ff'):
        return ''
    return mac


def mac_suffix(value):
    """返回 MAC 后六位小写；支持完整 MAC 或直接输入六位后缀。"""
    if not value:
        return ''
    full = normalize_mac(value)
    digits = re.sub(r'[^0-9a-fA-F]', '', full or value)
    if len(digits) == 12:
        return digits[-6:].lower()
    if len(digits) == 6 and re.fullmatch(r'[0-9a-fA-F]{6}', digits):
        return digits.lower()
    return ''


def telecom_su_password(mac_value, fallback=''):
    suffix = mac_suffix(mac_value)
    return ('TeleCom_' + suffix) if suffix else fallback


def h01_su_password(mac_value):
    return telecom_su_password(mac_value, MODELS['h01']['su_pass'])


def arp_mac(host, timeout=3):
    """从本机 ARP/neigh 表读取直连光猫 MAC；读不到时返回空串。"""
    if not host:
        return ''
    # 主机名不适合直接传给 arp -a；只处理 IPv4，避免命令行解析差异。
    try:
        socket.inet_aton(host)
    except OSError:
        return ''

    # 先触发一次直连通信，让 Windows 生成/刷新 ARP 表项。
    try:
        s = socket.create_connection((host, 80), timeout=0.8)
        s.close()
    except Exception:
        pass

    try:
        if os.name == 'nt':
            creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            p = subprocess.run(['arp', '-a', host], capture_output=True, text=True,
                               timeout=timeout, creationflags=creationflags)
            m = re.search(re.escape(host) + r'\s+(' + MAC_RE + r')', p.stdout or '', re.I)
        else:
            p = subprocess.run(['ip', 'neigh', 'show', host], capture_output=True,
                               text=True, timeout=timeout)
            m = re.search(r'lladdr\s+(' + MAC_RE + r')', p.stdout or '', re.I)
        return normalize_mac(m.group(1)) if m else ''
    except Exception:
        return ''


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
    if port_open(HOST, 8080):
        return 'h01'
    st, body, _ = http_get(base() + '/admin/login_admin.asp', timeout=6)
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


def resolve_su_password(cfg, log):
    if cfg.get('mac_su'):
        mac_value = cfg.get('mac') or arp_mac(cfg['host'])
        suffix = mac_suffix(mac_value)
        if suffix:
            password = 'TeleCom_' + suffix
            log('使用 MAC 后六位小写生成提权密码：%s（MAC：%s）。'
                % (password, normalize_mac(mac_value) or suffix), 'ok')
            return password
        if cfg.get('su_pass'):
            log('[警告] 未能自动获取有效 MAC，暂用该机型内置兜底密码；若提权失败，请在界面手动填写光猫 MAC。', 'warn')
            return cfg['su_pass']
        log('[错误] 未能获取有效 MAC，且该机型没有通用兜底密码；请手动输入完整 MAC 或后六位。', 'err')
        return ''
    return cfg['su_pass']


def get_root(cfg, log):
    if not port_open(cfg['host']):
        log('[错误] Telnet 端口未开放，请先执行「开启临时 Telnet」。', 'err'); return None
    log('正在建立 Telnet 会话…')
    t = Telnet(cfg['host'], cfg['telnet_user'], cfg['telnet_pass'])
    t.login()
    su_pass = resolve_su_password(cfg, log)
    if not su_pass:
        t.close()
        return None
    log('正在提权至管理员…')
    if not t.root(su_pass):
        log('[错误] 提权失败：请确认 MAC 后六位密码，或等待连续错误锁定解除（约 60 秒）。', 'err')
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
    html = op.open(base() + '/admin/login_admin.asp', timeout=8).read().decode('utf-8', 'replace')
    m = re.search(r"name='csrftoken' value='([^']+)'", html)
    tok = m.group(1) if m else ''
    p = base64.b64encode(pwd.encode()).decode()
    fields = [('psd1', p), ('psd', p), ('username', user), ('submit.htm?login_admin.asp', 'Send')]
    flag = _csum(''.join('%s=%s&' % (n, _ef(v)) for n, v in fields))
    data = {'psd1': p, 'psd': p, 'username': user, 'submit.htm?login_admin.asp': 'Send',
            'postSecurityFlag': str(flag), 'csrftoken': tok}
    req = urllib.request.Request(base() + '/boaform/admin/formLogin', data=urllib.parse.urlencode(data).encode(),
        headers={'Content-Type': 'application/x-www-form-urlencoded', 'Referer': base() + '/admin/login_admin.asp'})
    r = op.open(req, timeout=8); out = r.read(2000).decode('utf-8', 'replace')
    return '密码错误' not in out


def r10_web_form(op, telneten):
    v = op.open(base() + '/bd/vermod.asp', timeout=8).read().decode('utf-8', 'replace')
    tok = re.search(r"name='csrftoken' value='([^']+)'", v).group(1)
    fields = [('telneten', str(telneten)), ('submit-url', '/bd/vermod.asp')]
    flag = _csum(''.join('%s=%s&' % (n, _ef(val)) for n, val in fields))
    data = {'telneten': str(telneten), 'submit-url': '/bd/vermod.asp',
            'postSecurityFlag': str(flag), 'csrftoken': tok}
    req = urllib.request.Request(base() + '/boaform/formTelnetEnable', data=urllib.parse.urlencode(data).encode(),
        headers={'Content-Type': 'application/x-www-form-urlencoded', 'Referer': base() + '/bd/vermod.asp'})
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
        enable_paths = cfg.get('enable_paths') or cfg.get('cgi_paths') or []
        if cfg.get('enable_persistent'):
            log('正在请求电信版 Telnet 开启/固化入口…')
        else:
            log('正在触发隐藏服务入口…')
        ok = None
        for url in [u.format(h=cfg['host']) for u in enable_paths]:
            st, _, body = http_get(url, timeout=8)
            if st == 200:
                ok = url
                break
        if not ok:
            log('[错误] 所有入口均访问失败，请确认已登录光猫后台且设备在线。', 'err'); return
        log('入口触发成功：%s' % ok, 'ok')
    time.sleep(1)
    state = port_open(cfg['host'])
    if state and cfg.get('enable_persistent'):
        log('[成功] Telnet 端口 23 可用；该机型入口实测会直接固化 Telnet，通常无需再执行“固化服务”。', 'ok')
    elif state:
        log('[成功] Telnet 服务已开启，端口 23 可用（重启后失效）。', 'ok')
    else:
        log('[警告] 端口 23 暂未开放，请稍后重试。', 'warn')


def act_persist(cfg, log, model):
    log('【固化 Telnet 服务】开始，机型：%s' % cfg['name'])
    if cfg.get('persist') == 'direct_cmd' or cfg.get('enable_persistent'):
        log('[跳过] %s 访问 enableTelnet.cmd 后已直接固化 Telnet，不再改写 yhdiag 或添加开机脚本。'
            % cfg['name'], 'warn')
        log('如重启后 Telnet 未保持，请把实际启动输出和版本信息发回，再补充机型专用固化方案。', 'info')
        return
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
        adir, afile = cfg['autostart_dir'], cfg['autostart_file']
        cgi0 = cfg['cgi_paths'][0].format(h=cfg['host'])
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
    if cfg.get('persist') == 'direct_cmd' or cfg.get('enable_persistent'):
        log('[未执行] %s 的 enableTelnet.cmd 固化关闭/恢复方法尚未验证。'
            '为避免误删厂商 yhdiag 启动脚本，本次不做设备端修改。' % cfg['name'], 'err')
        log('请先在真机确认关闭命令或配置项；当前可通过 Web 后台恢复出厂配置撤销相关改动。', 'warn')
        return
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
    if model != 'r10':
        log('入口 8080：%s' % ('可用' if port_open(cfg['host'], 8080) else '不可用'))


# ============================ 图形界面 ============================
class App:
    def __init__(self, root):
        self.root = root
        self.model = 'r10'
        self.q = queue.Queue()
        self.busy = False
        self.mac_var = tk.StringVar(value='')
        self.su_var = tk.StringVar(value=MODELS['r10']['su_pass'])
        root.title('友华光猫 Telnet 运维助手')
        # 初始尺寸按屏幕可用高度收，剩下的靠右侧滚动条看（高分屏缩放时不再被裁掉）
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        win_w = min(1000, max(820, sw - 160))
        win_h = min(860, max(560, sh - 160))
        x = max(0, (sw - win_w) // 2)
        y = max(0, (sh - win_h) // 2 - 30)
        root.geometry('%dx%d+%d+%d' % (win_w, win_h, x, y))
        root.minsize(760, 480)
        root.configure(bg='#FFFFFF')
        self._style()
        self._build()
        self._autosize()
        self._poll()
        threading.Thread(target=self._boot_detect, daemon=True).start()

    # ---- 界面构建 ----
    def _style(self):
        """与 ZTE 光猫工具箱同一套浅色 ttk 模板：白底 + 蓝色主色。
        逐项 configure：个别主题不认某个选项时，只跳过它，不会整批报错导致控件发灰。
        """
        st = ttk.Style(self.root)
        for name in ('clam', 'vista', 'default'):
            try:
                st.theme_use(name)
                break
            except Exception:
                continue

        F_N = (FONT, 10)
        F_B = (FONT, 10, 'bold')

        def one(style, opt, val):
            try:
                st.configure(style, **{opt: val})
            except Exception:
                pass

        def many(style, pairs):
            for opt, val in pairs.items():
                one(style, opt, val)

        def mapping(style, opt, states):
            try:
                st.map(style, **{opt: states})
            except Exception:
                pass

        many('TFrame', {'background': C_CARD})
        many('TLabel', {'background': C_CARD, 'foreground': C_TEXT, 'font': F_N})
        many('TLabelframe', {'background': C_CARD, 'bordercolor': '#D0D7DE',
                             'relief': 'groove', 'borderwidth': 1})
        many('TLabelframe.Label', {'background': C_CARD, 'foreground': C_ACCENT, 'font': F_B})

        many('TButton', {'font': F_N, 'padding': (10, 5), 'background': '#F6F8FA',
                         'foreground': C_TEXT, 'bordercolor': '#D0D7DE',
                         'relief': 'flat', 'focuscolor': '#F6F8FA'})
        mapping('TButton', 'background', [('active', '#E9EDF2'), ('pressed', '#DDE3EA'),
                                         ('disabled', '#F2F4F7')])
        mapping('TButton', 'foreground', [('disabled', '#9AA4B0')])

        many('Run.TButton', {'font': F_B, 'padding': (12, 6), 'background': C_ACCENT,
                             'foreground': '#FFFFFF', 'bordercolor': C_ACCENT,
                             'relief': 'flat', 'focuscolor': C_ACCENT})
        mapping('Run.TButton', 'background', [('active', '#1D4ED8'), ('pressed', '#1447C7'),
                                             ('disabled', '#B9C6E4')])
        mapping('Run.TButton', 'foreground', [('disabled', '#EDF0F5')])

        many('TEntry', {'fieldbackground': '#FFFFFF', 'foreground': C_TEXT,
                        'bordercolor': '#D0D7DE', 'padding': (6, 4), 'insertcolor': C_ACCENT})
        mapping('TEntry', 'bordercolor', [('focus', C_ACCENT)])
        many('TRadiobutton', {'background': C_CARD, 'foreground': C_TEXT,
                              'font': F_N, 'selectcolor': C_ACCENT})
        mapping('TRadiobutton', 'background', [('active', C_CARD)])
        many('Vertical.TScrollbar', {'background': '#F6F8FA', 'troughcolor': C_CARD,
                                     'bordercolor': '#D0D7DE', 'arrowcolor': '#656D76'})

    def _build(self):
        # 整个页面塞进 Canvas：内容比窗口高时，右侧出现滚动条，可以从头滚到底（含最下方日志）
        outer = ttk.Frame(self.root)
        outer.pack(fill='both', expand=True)
        self.canvas = tk.Canvas(outer, background='#FFFFFF', highlightthickness=0,
                                borderwidth=0, takefocus=0)
        self.vsb = ttk.Scrollbar(outer, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.vsb.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)

        root = ttk.Frame(self.canvas, padding=10)
        self._inner = root
        self._win = self.canvas.create_window((0, 0), window=root, anchor='nw')
        root.bind('<Configure>', self._on_inner_configure)
        self.canvas.bind('<Configure>', self._on_canvas_configure)
        self.root.bind_all('<MouseWheel>', self._on_wheel)
        self.root.bind_all('<Button-4>', self._on_wheel)
        self.root.bind_all('<Button-5>', self._on_wheel)

        # 设备选择
        dev = ttk.LabelFrame(root, text='设备选择', padding=10)
        dev.pack(fill='x', pady=(0, 8))
        self.model_var = tk.StringVar(value='r10')
        self.rb = {}
        for i, key in enumerate(('r10', 'h01', 'h10ct')):
            m = MODELS[key]
            rb = ttk.Radiobutton(dev, text='%s  ·  %s' % (m['name'], m['carrier']),
                                 variable=self.model_var, value=key, command=self._on_model)
            rb.grid(row=0, column=i, sticky='w', padx=(0 if i == 0 else 24, 0))
            self.rb[key] = rb
        # 光猫 IP：可手动改，改完直接点下面的操作就用新地址
        iprow = ttk.Frame(dev)
        iprow.grid(row=1, column=0, columnspan=3, sticky='w', pady=(8, 0))
        ttk.Label(iprow, text='光猫 IP').pack(side='left', padx=(0, 8))
        self.ip_var = tk.StringVar(value=HOST)
        self.ip_entry = ttk.Entry(iprow, textvariable=self.ip_var, width=18)
        self.ip_entry.pack(side='left')
        ttk.Button(iprow, text='确认光猫IP', command=self._redetect).pack(side='left', padx=(8, 0))
        ttk.Label(iprow, text='MAC（可选）').pack(side='left', padx=(16, 8))
        self.mac_entry = ttk.Entry(iprow, textvariable=self.mac_var, width=20)
        self.mac_entry.pack(side='left')
        self.mac_entry.bind('<KeyRelease>', self._on_mac_edited)

        self.dev_info = ttk.Label(dev, text='', foreground='#656D76')
        self.dev_info.grid(row=2, column=0, columnspan=3, sticky='w', pady=(6, 0))

        # 运维操作
        ops = ttk.LabelFrame(root, text='运维操作', padding=10)
        ops.pack(fill='x', pady=(0, 8))
        btns = ttk.Frame(ops)
        btns.pack(fill='x')
        self.btn_open = ttk.Button(btns, text='① 开启临时 Telnet（重启后失效）',
                                   style='Run.TButton',
                                   command=lambda: self._run('临时开启', act_open, False))
        self.btn_persist = ttk.Button(btns, text='② 固化 Telnet 服务（重启保持）',
                                      command=lambda: self._run('固化服务', act_persist, False))
        self.btn_restore = ttk.Button(btns, text='③ 恢复出厂设置（仅撤销 Telnet 改动）',
                                      command=lambda: self._run('恢复出厂', act_restore, True))
        self.act_buttons = (self.btn_open, self.btn_persist, self.btn_restore)
        for i, b in enumerate(self.act_buttons):
            b.grid(row=0, column=i, sticky='w', padx=(0 if i == 0 else 8, 0), pady=3)
        ttk.Label(ops, text='选择操作后将在设备端执行，请保持网络连通；'
                            '⚠ 请勿在设备上执行 killall telnetd，操作完成后建议重启光猫。',
                  foreground='#B45309').pack(fill='x', pady=(6, 0))

        # 凭据速查
        cred = ttk.LabelFrame(root, text='凭据速查', padding=10)
        cred.pack(fill='x', pady=(0, 8))
        self.cred_body = ttk.Frame(cred)
        self.cred_body.pack(fill='x')
        self.cred_body.columnconfigure(1, weight=1)
        self.su_hint = ttk.Label(cred, text='', foreground='#B45309', wraplength=900, justify='left')
        self.su_hint.pack(fill='x', pady=(6, 0))

        # 操作日志
        logc = ttk.LabelFrame(root, text='操作日志', padding=6)
        logc.pack(fill='both', expand=True)
        self.logbox = tk.Text(logc, wrap='word', height=16,
                              font=('Consolas', 10), background='#FFFFFF', foreground=C_TEXT,
                              insertbackground=C_TEXT, highlightbackground='#D0D7DE',
                              highlightthickness=1, borderwidth=0, selectbackground='#D3E3FD',
                              padx=10, pady=8)
        lsb = ttk.Scrollbar(logc, orient='vertical', command=self.logbox.yview)
        self.logbox.configure(yscrollcommand=lsb.set)
        self.logbox.pack(side='left', fill='both', expand=True)
        lsb.pack(side='right', fill='y')
        for tag, col in [('ok', C_OK), ('err', C_WARN), ('warn', '#B45309'), ('info', C_MUTED)]:
            self.logbox.tag_config(tag, foreground=col)
        self.logbox.configure(state='disabled')

        # 状态栏（页面最下方，滚到底可见）
        self.status = ttk.Label(root, text='就绪  ·  PT1570-R10 / PT1500-H01 / PT1570-H10-CT  ·  RTL9617C',
                                foreground='#5F6368')
        self.status.pack(anchor='w', pady=(6, 0))

        self._refresh_cred()

    # ---------------- 整页滚动 ----------------
    def _autosize(self):
        """按内容实际高度定窗口大小：装得下就一次显示全，装不下就靠右侧滚动条。"""
        try:
            self.root.update_idletasks()
            need_w = self._inner.winfo_reqwidth() + 28
            need_h = self._inner.winfo_reqheight() + 8
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            win_w = min(max(1000, need_w), max(820, sw - 80))
            win_h = min(max(620, need_h), max(520, sh - 120))
            self.root.geometry('%dx%d' % (win_w, win_h))
        except Exception:
            pass

    def _on_inner_configure(self, _=None):
        """内容尺寸变了就刷新可滚动范围。"""
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox('all'))
        except Exception:
            pass

    def _on_canvas_configure(self, event):
        """视口变化：内容宽度跟随窗口；比视口矮时撑满高度，日志区仍可继续拉伸。"""
        try:
            need = self._inner.winfo_reqheight()
            self.canvas.itemconfigure(self._win, width=event.width,
                                      height=max(event.height, need))
            self.canvas.configure(scrollregion=self.canvas.bbox('all'))
        except Exception:
            pass

    def _on_wheel(self, event):
        """滚轮滚整页；指针在日志框上时交给日志自己滚。"""
        w = self.root.winfo_containing(event.x_root, event.y_root)
        while w is not None:
            if w is self.logbox:
                return None
            w = getattr(w, 'master', None)
        first, last = self.canvas.yview()
        if first <= 0.0 and last >= 1.0:      # 内容装得下，整页不用滚
            return None
        num = getattr(event, 'num', None)
        if num == 4:
            step = -1
        elif num == 5:
            step = 1
        else:
            step = -1 if getattr(event, 'delta', 0) > 0 else 1
        self.canvas.yview_scroll(step * 3, 'units')
        return 'break'

    def _cred_label(self, row, text):
        ttk.Label(self.cred_body, text=text, width=13).grid(
            row=row, column=0, sticky='w', padx=(0, 8), pady=3)

    def _cred_readonly(self, row, value, copy_getter=None, height=1):
        # 调用方先用 _cred_label 放左侧名称；此方法只负责值和复制按钮。
        if height > 1:
            box = tk.Text(self.cred_body, height=height, font=(FONT, 9), relief='flat', bd=0,
                          bg='#F6F8FA', fg=C_TEXT, wrap='word', padx=6, pady=4,
                          highlightthickness=1, highlightbackground='#D0D7DE',
                          selectbackground=C_ACCENT, selectforeground='white')
            box.insert('1.0', value)
            box.configure(state='disabled')
            box.grid(row=row, column=1, sticky='ew', pady=3)
        else:
            e = ttk.Entry(self.cred_body)
            e.insert(0, value)      # 必须先 insert 再切 readonly，否则内容为空
            e.configure(state='readonly')
            e.grid(row=row, column=1, sticky='ew', pady=3)
        getter = copy_getter or (lambda: value)
        ttk.Button(self.cred_body, text='⧉ 复制', width=8,
                   command=lambda: self._copy(getter())).grid(
            row=row, column=2, sticky='w', padx=(8, 0), pady=3)

    def _refresh_cred(self):
        for w in self.cred_body.winfo_children():
            w.destroy()
        m = MODELS[self.model]
        h = self._host()
        self.dev_info.configure(text='%s  ·  %s  ·  管理地址 %s' % (m['carrier'], m['platform'], h))
        self.mac_entry.configure(state='disabled' if self.model == 'r10' else 'normal')

        row = 0
        if self.model == 'r10':
            self.su_var.set(MODELS['r10']['su_pass'])
            self.su_hint.configure(text='')
            for label, val in [
                ('Web 用户名', 'CUAdmin'),
                ('Web 密码', 'CUAdmin'),
                ('Telnet 用户名', 'yhtcAdmin'),
                ('Telnet 密码', 'Cuc@YHfw'),
                ('su提权密码', 'CUAdmin'),
            ]:
                self._cred_label(row, label)
                self._cred_readonly(row, val)
                row += 1
        else:
            su_password = telecom_su_password(self.mac_var.get(), m.get('su_pass', ''))
            self.su_var.set(su_password or '确认光猫IP或填写上方MAC后生成')
            hint = ('提示：TeleCom_a6c3b2（MAC 地址后六位小写）。'
                    '点“确认光猫IP”可自动获取，也可在上方 MAC 框手动输入完整 MAC 或六位后缀。')
            if m.get('enable_persistent'):
                hint += '该机型访问 enableTelnet.cmd 后会直接固化，无需再点“固化服务”。'
            self.su_hint.configure(text=hint)

            self._cred_label(row, 'Telnet 用户名')
            self._cred_readonly(row, 'admin')
            row += 1

            self._cred_label(row, 'Telnet 密码')
            self._cred_readonly(row, 'TeleCom_1234')
            row += 1

            self._cred_label(row, 'su提权密码')
            su_entry = ttk.Entry(self.cred_body, textvariable=self.su_var)
            su_entry.configure(state='readonly')
            su_entry.grid(row=row, column=1, sticky='ew', pady=3)
            ttk.Button(self.cred_body, text='⧉ 复制', width=8,
                       command=lambda: self._copy(self.su_var.get())).grid(
                row=row, column=2, sticky='w', padx=(8, 0), pady=3)
            row += 1

            if m.get('enable_paths'):
                entry_text = '\n'.join(u.format(h=h) for u in m['enable_paths'])
                self._cred_label(row, 'Telnet 入口')
                self._cred_readonly(row, entry_text, height=1)
            else:
                entry_text = '主 %s\n备 %s' % (
                    m['cgi_paths'][0].format(h=h), m['cgi_paths'][1].format(h=h))
                self._cred_label(row, '隐藏 CGI 入口')
                self._cred_readonly(row, entry_text, height=2)
            row += 1
        self._update_model_buttons()

    def _update_model_buttons(self):
        if self.model == 'h10ct':
            self.btn_open.configure(text='① 开启并固化 Telnet（enableTelnet.cmd）')
            self.btn_persist.configure(
                text='② 无需额外固化（开启入口已固化）', state='disabled')
            self.btn_restore.configure(
                text='③ 自动恢复未验证（暂不修改）', state='disabled')
        else:
            self.btn_open.configure(text='① 开启临时 Telnet（重启后失效）')
            self.btn_persist.configure(
                text='② 固化 Telnet 服务（重启保持）',
                state='normal' if not self.busy else 'disabled')
            self.btn_restore.configure(
                text='③ 恢复出厂设置（仅撤销 Telnet 改动）',
                state='normal' if not self.busy else 'disabled')

    def _set_buttons(self, on):
        state = 'normal' if on else 'disabled'
        for b in self.act_buttons:
            b.configure(state=state)
        if on:
            self._update_model_buttons()

    def _copy(self, val):
        try:
            self.root.clipboard_clear(); self.root.clipboard_append(val)
            self.status.configure(text='已复制：%s' % val)
        except Exception:
            pass

    def _host(self):
        """输入框里的地址（去掉 http:// 与路径），空则回落默认值。"""
        v = re.sub(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', '', (self.ip_var.get() or '').strip())
        return v.split('/')[0].strip() or '192.168.1.1'

    def _on_mac_edited(self, _=None):
        if self.model != 'r10':
            fallback = MODELS[self.model].get('su_pass', '')
            self.su_var.set(telecom_su_password(self.mac_var.get(), fallback) or '确认光猫IP或填写上方MAC后生成')

    def _apply_mac(self, mac):
        if not mac:
            return
        self.mac_var.set(mac)
        if self.model != 'r10':
            fallback = MODELS[self.model].get('su_pass', '')
            self.su_var.set(telecom_su_password(mac, fallback) or '确认光猫IP或填写上方MAC后生成')

    def _detect_mac_click(self):
        set_host(self._host())
        self.ip_var.set(HOST)
        self._log('正在从 ARP 表获取 %s 的 MAC…' % HOST, 'info')
        threading.Thread(target=self._mac_thread, daemon=True).start()

    def _mac_thread(self):
        mac = arp_mac(HOST)
        if mac:
            self.q.put(('mac', mac, ''))
            self._log('已获取光猫 MAC：%s；电信版 su 密码为 MAC 后六位小写。' % mac, 'ok')
        else:
            self._log('未能从 ARP 表获取 MAC，请确认电脑与光猫二层直通，或手动输入完整 MAC/后六位。', 'warn')

    def _redetect(self):
        set_host(self._host())
        self.ip_var.set(HOST)
        self._refresh_cred()
        self._set_buttons(False)
        threading.Thread(target=self._detect_thread, daemon=True).start()

    def _detect_thread(self):
        mac = arp_mac(HOST)
        if mac:
            self.q.put(('mac', mac, ''))
            self._log('ARP 获取 MAC：%s。' % mac, 'ok')
        m = detect_model()
        if m:
            self.q.put(('model', m, ''))
            self._log('识别成功：%s。凭据速查已同步。' % MODELS[m]['name'], 'ok')
        else:
            self._log('未能在 %s 上识别到设备，请确认地址与机型。' % HOST, 'warn')
        self.q.put(('detect_done', '', ''))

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
                    self._set_buttons(True)
                elif kind == 'model':
                    # 8080 隐藏入口只能识别电信版家族，不能区分 H01/H10-CT；
                    # 用户已手动选择 H10-CT 时不要强行跳回 H01。
                    if a == 'h01' and self.model == 'h10ct':
                        self._log('检测到电信版维护入口；PT1500-H01 与 PT1570-H10-CT 流程相同，保留当前机型选择。', 'info')
                    else:
                        self.model = a
                        self.model_var.set(a)
                        self._refresh_cred()
                elif kind == 'mac':
                    self._apply_mac(a)
                elif kind == 'detect_done':
                    self._set_buttons(True)
        except queue.Empty:
            pass
        self.root.after(120, self._poll)

    def _boot_detect(self):
        self._log('正在识别当前连接的设备（%s）…' % HOST, 'info')
        self._detect_thread()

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
        set_host(self._host())
        self.ip_var.set(HOST)
        self._refresh_cred()
        self.busy = True
        self.status.configure(text='正在执行：%s …' % title)
        self._set_buttons(False)
        self._reset_log(title)  # 点击后自动刷新日志
        cfg = dict(MODELS[self.model])
        cfg['host'] = HOST
        cfg['model_key'] = self.model
        cfg['mac'] = self.mac_var.get().strip()

        def worker():
            try:
                action(cfg, self._log, self.model)
            except Exception as e:
                self._log('[异常] %s' % e, 'err')
            self.q.put(('done', '操作结束：%s' % title, ''))

        threading.Thread(target=worker, daemon=True).start()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
