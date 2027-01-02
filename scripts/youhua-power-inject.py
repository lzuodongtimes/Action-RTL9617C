#!/usr/bin/env python3
"""Inject the Youhua PT1500/PT1570 hardware chip power switch bar into LuCI views.

Idempotent: skips when the marker 'rtl9617c-power-bar' is already present.
Switches are shown only for chips actually present on the running board
(DTS capability flags returned by luci.rtl9617c-power.status):
  PT1500-H10 / PT1570-H10-CT / H10-CU: FXS + Wi-Fi
  PT1500-H01: none; PT1570-R10: Wi-Fi only.
Run from the OpenWrt build root after ./scripts/feeds install -a.
"""
import sys
from pathlib import Path

RPC_DECL = """
var callPowerStatus = rpc.declare({
	object: 'luci.rtl9617c-power',
	method: 'status',
	expect: {}
});

var callPowerSet = rpc.declare({
	object: 'luci.rtl9617c-power',
	method: 'set_power',
	params: ['target', 'on'],
	expect: {},
	reject: true
});
"""

POWER_BAR = """
		var powerBar = E('div', {
			'id': 'rtl9617c-power-bar',
			'class': 'cbi-section',
			'style': 'margin:10px 0;padding:12px 16px;border:1px solid var(--border-color,#ccc);border-radius:8px'
		}, [
			E('div', { 'style': 'font-weight:600;margin-bottom:4px' }, _('Hardware Chip Power')),
			E('div', { 'style': 'font-size:12px;opacity:.75;margin-bottom:8px' },
			  _('Power off stops chip clocks, SerDes PHY and resets. Re-enable here at any time without reboot.'))
		]);
		var powerApply = {};
		['fxs', 'wifi'].forEach(function(target) {
			var label = (target === 'fxs')
				? _('Telephony chip (Le9641 SLIC)')
				: _('Wireless chips (RTL8852CE / RTL8192XBE)');
			var stateEl = E('span', {
				'style': 'font-size:12px;padding:2px 8px;border-radius:4px;background:var(--bg-color,#eee)'
			}, '-');
			var btn = E('button', { 'class': 'btn cbi-button', 'type': 'button' }, '-');
			powerApply[target] = function(on) {
				btn.dataset.on = on ? '1' : '0';
				btn.textContent = on ? _('Power Off') : _('Power On');
				btn.className = 'btn ' + (on ? 'cbi-button-negative' : 'cbi-button-action');
				stateEl.textContent = on ? _('Powered') : _('Powered Off');
				stateEl.style.color = on ? '' : '#c22';
			};
			btn.addEventListener('click', function(ev) {
				ev.preventDefault();
				var want = (btn.dataset.on !== '1');
				btn.disabled = true;
				btn.textContent = _('Applying...');
				callPowerSet(target, want).then(function(r) {
					if (!r || !r.ok)
						throw new Error((r && r.error) || 'power switch failed');
					return powerRefresh();
				}).catch(function(e) {
					ui.addNotification(null, E('p', _('Power switch failed: ') + e.message), 'error');
					return powerRefresh();
				}).finally(function() {
					btn.disabled = false;
				});
			});
			powerBar.appendChild(E('div', {
				'data-power-target': target,
				'style': 'display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:6px'
			}, [ E('span', { 'style': 'min-width:230px' }, label), stateEl, btn ]));
		});
		function powerRefresh() {
			return callPowerStatus().then(function(s) {
				var has = {
					fxs: !!(s && s.has_fxs),
					wifi: !!(s && s.has_wifi)
				};
				powerBar.style.display = (has.fxs || has.wifi) ? '' : 'none';
				powerBar.querySelectorAll('[data-power-target]').forEach(function(row) {
					var t = row.getAttribute('data-power-target');
					row.style.display = has[t] ? '' : 'none';
					if (has[t])
						powerApply[t](!!(s && s[t]));
				});
			}).catch(function() {});
		}
		powerRefresh();
"""

def replace_once(text, old, new, label):
    n = text.count(old)
    if n != 1:
        raise RuntimeError(f'{label}: expected 1 anchor, found {n}: {old[:80]!r}')
    return text.replace(old, new, 1)

def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else '.').resolve()

    fxs_view = root / 'feeds/rtl9617c/rtl9617c-fxs/luci-app-rtl9617c-fxs/htdocs/luci-static/resources/view/rtl9617c-fxs/dashboard.js'
    fxs_menu = root / 'feeds/rtl9617c/rtl9617c-fxs/luci-app-rtl9617c-fxs/root/usr/share/luci/menu.d/luci-app-rtl9617c-fxs.json'
    wifi_view = root / 'feeds/luci/modules/luci-mod-network/htdocs/luci-static/resources/view/network/wireless.js'

    # 1) FXS telephony page
    if not fxs_view.is_file():
        raise RuntimeError(f'FXS view not found: {fxs_view}')
    s = fxs_view.read_text(encoding='utf-8')
    if 'rtl9617c-power-bar' in s:
        print('skip (already injected):', fxs_view)
    else:
        s = replace_once(s, "'require ui';\n", "'require ui';\n" + RPC_DECL, 'fxs rpc')
        s = replace_once(s, "\t\t\tcallStatus(),\n",
                         "\t\t\tcallStatus().catch(function() { return {}; }),\n", 'fxs status guard')
        s = replace_once(s, "\t\tupdateUI(st);\n", POWER_BAR + "\n\t\tupdateUI(st);\n", 'fxs bar def')
        s = replace_once(s, "\t\treturn E('div', { class: 'rtlfxs' }, [\n",
                         "\t\treturn E('div', { class: 'rtlfxs' }, [\n\t\t\tpowerBar,\n",
                         'fxs bar mount')
        fxs_view.write_text(s, encoding='utf-8', newline='\n')
        print('patched:', fxs_view)

    # 1b) Keep the FXS menu visible while the SLIC is powered off,
    #     otherwise the power-on switch would disappear with the menu.
    #     Package DEPENDS already restricts installation to FXS-equipped boards.
    if not fxs_menu.is_file():
        raise RuntimeError(f'FXS menu not found: {fxs_menu}')
    s = fxs_menu.read_text(encoding='utf-8')
    if '/sys/class/fxs/fxs0/chip' in s:
        s = replace_once(s,
            '\t\t\t"acl": [ "luci-app-rtl9617c-fxs" ],\n\t\t\t"fs": { "/sys/class/fxs/fxs0/chip": "file" }\n',
            '\t\t\t"acl": [ "luci-app-rtl9617c-fxs" ]\n', 'fxs menu deps')
        fxs_menu.write_text(s, encoding='utf-8', newline='\n')
        print('patched:', fxs_menu)

    # 2) Wireless overview page
    if not wifi_view.is_file():
        raise RuntimeError(f'Wireless view not found: {wifi_view}')
    s = wifi_view.read_text(encoding='utf-8')
    if 'rtl9617c-power-bar' in s:
        print('skip (already injected):', wifi_view)
    else:
        s = replace_once(s, "const isReadonlyView = !L.hasViewPermission();\n",
                         RPC_DECL + "\nconst isReadonlyView = !L.hasViewPermission();\n", 'wifi rpc')
        anchor = "\t\treturn m.render().then(L.bind(function(m, nodes) {\n"
        s = replace_once(s, anchor, anchor + POWER_BAR +
                         "\t\t\tnodes.insertBefore(powerBar, nodes.firstChild);\n", 'wifi bar')
        wifi_view.write_text(s, encoding='utf-8', newline='\n')
        print('patched:', wifi_view)

if __name__ == '__main__':
    main()
