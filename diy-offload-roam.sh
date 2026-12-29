#!/bin/bash
#
# RTL9617C offload + 方案A（有线回程 + 802.11k/v/r + DAWN 智能漫游）第三段 DIY
#   执行时机：.config 已加载（configs/rtl9617c.config + release.config +
#             configs/rtl9617c-offload-roam.config）、defconfig 之前，cwd = openwrt
#
# 结构：
#   0) 原样执行 diy-offload.sh —— 完整保留 offload 版构建闸门（64K 流表 / FE 卸载）
#      与运行期默认值（B1~B5：sysctl / flow_offloading / FullCone / B4 独立 table
#      的 L2 桥接 flow block / S21firewall 时序）
#   C1) 默认无线生成 mac80211.uc 注入 802.11k/v/r + 统一 mobility_domain
#   C2) /etc/uci-defaults/96-rtl-roam：保留配置升级时只补缺失项、LuCI 默认简体中文、
#       DAWN 静态邻居报告与 BEACON 测量时长
#   C3) 构建期闸门：确认 DAWN 源码、简体中文 po 与必需配置存在
#
# 说明：不新增无线 Mesh（802.11s）；RTL9617C 的 rtw89 驱动不支持 MESH_POINT，
#       方案A 是有线回程的多 AP + 802.11k/v/r 快速漫游。
set -euo pipefail

echo "=========================================="
echo "RTL9617C offload + 方案A（中文无线漫游）"
echo "=========================================="

# ---------------------------------------------------------------
# 0. 完整保留 offload 版
# ---------------------------------------------------------------
BASE_DIY="$GITHUB_WORKSPACE/diy-offload.sh"
[ -f "$BASE_DIY" ] || { echo "::error::找不到 $BASE_DIY"; exit 1; }
bash "$BASE_DIY"

# ---------------------------------------------------------------
# C1. 默认无线配置注入漫游参数
#     wifi detect 生成 /etc/config/wireless 时即带 802.11k/v/r，
#     首次开机与恢复出厂均生效，不依赖 uci-defaults 时序。
#     mobility_domain 全网统一（4f57 为任意 4 位十六进制漫游域标识），
#     ft_psk_generate_local=1 让各 AP 在 WPA2-PSK 下本地生成 PMK-R1，
#     无需手工同步 R0KH/R1KH 密钥。
# ---------------------------------------------------------------
UCODE="package/network/config/wifi-scripts/files/lib/wifi/mac80211.uc"
[ -f "$UCODE" ] || { echo "::error::找不到 $UCODE，上游 wifi-scripts 结构已变"; exit 1; }

if ! grep -Fq "set \${si}.ieee80211r='1'" "$UCODE"; then
  python3 - "$UCODE" <<'PY'
import sys
path = sys.argv[1]
with open(path, encoding="utf-8") as fh:
    src = fh.read()
anchor = 'set ${si}.key=\'${defaults?.key || ""}\''
if anchor not in src:
    print(f"::error::{path} 未找到默认 wifi-iface 锚点，无法注入漫游默认值", file=sys.stderr)
    sys.exit(1)
addition = '''set ${si}.key='${defaults?.key || ""}'
set ${si}.ieee80211k='1'
set ${si}.rrm_neighbor_report='1'
set ${si}.rrm_beacon_report='1'
set ${si}.ieee80211r='1'
set ${si}.mobility_domain='4f57'
set ${si}.ft_psk_generate_local='1'
set ${si}.ft_over_ds='0'
set ${si}.bss_transition='1' '''
# 去掉尾部空格，保持 ucode 源码整洁
addition = addition.rstrip()
src = src.replace(anchor, addition, 1)
with open(path, "w", encoding="utf-8") as fh:
    fh.write(src)
PY
fi
grep -Fq "set \${si}.ieee80211r='1'" "$UCODE" || {
  echo "::error::默认无线配置漫游参数注入失败"
  exit 1
}
echo "✅ $UCODE: 默认 AP 注入 802.11k/r/v，mobility_domain=4f57"

# ---------------------------------------------------------------
# C2. 运行期默认值：只补缺失项 + LuCI 简体中文 + DAWN 邻居报告
# ---------------------------------------------------------------
mkdir -p files/etc/uci-defaults
cat > files/etc/uci-defaults/96-rtl-roam <<'UCI'
#!/bin/sh
# 方案A：有线回程 + 802.11k/v/r + DAWN 智能漫游（简体中文界面）
# 只补缺失项，尊重用户显式关闭（例如手动把 ieee80211r 设为 0）的选择。
. /lib/functions.sh

set_if_absent() {
	local key="$1" val="$2"
	[ -z "$(uci -q get "$key" 2>/dev/null)" ] || return 0
	uci -q set "$key=$val"
}

roam_wifi_iface() {
	local s="$1" mode
	config_get mode "$s" mode
	[ "$mode" = "ap" ] || return 0
	set_if_absent "wireless.$s.ieee80211k" '1'
	set_if_absent "wireless.$s.rrm_neighbor_report" '1'
	set_if_absent "wireless.$s.rrm_beacon_report" '1'
	set_if_absent "wireless.$s.ieee80211r" '1'
	set_if_absent "wireless.$s.mobility_domain" '4f57'
	set_if_absent "wireless.$s.ft_psk_generate_local" '1'
	set_if_absent "wireless.$s.ft_over_ds" '0'
	set_if_absent "wireless.$s.bss_transition" '1'
}

# 1) LuCI 默认简体中文（不使用 auto，避免浏览器英文时界面变英文）
if [ -f /etc/config/luci ]; then
	uci -q set luci.main.lang='zh_cn'
	uci -q commit luci
fi

# 2) 所有 AP 接口补齐 802.11k/v/r
if [ -f /etc/config/wireless ]; then
	config_load wireless
	config_foreach roam_wifi_iface wifi-iface
	uci -q commit wireless
fi

# 3) DAWN：默认 kicking=3 已启用（802.11v BSS Transition 引导），
#    补静态邻居报告（802.11k）与 BEACON 测量时长（0 会导致部分终端拒绝测量）
if [ -f /etc/config/dawn ]; then
	set_if_absent 'dawn.@metric[0].set_hostapd_nr' '1'
	set_if_absent 'dawn.@metric[0].duration' '150'
	uci -q commit dawn
fi
exit 0
UCI
chmod +x files/etc/uci-defaults/96-rtl-roam
[ -s files/etc/uci-defaults/96-rtl-roam ] || {
  echo "::error::96-rtl-roam 未写入，终止编译"
  exit 1
}

# ---------------------------------------------------------------
# C3. 构建期闸门
# ---------------------------------------------------------------
DAWN_MAKE="feeds/packages/net/dawn/Makefile"
DAWN_PO="feeds/luci/applications/luci-app-dawn/po/zh_Hans/dawn.po"
[ -f "$DAWN_MAKE" ] || { echo "::error::找不到 $DAWN_MAKE，packages feed 缺 dawn"; exit 1; }
[ -s "$DAWN_PO" ] || { echo "::error::找不到 $DAWN_PO，DAWN 缺少简体中文翻译"; exit 1; }
for sym in CONFIG_PACKAGE_dawn CONFIG_PACKAGE_luci-app-dawn CONFIG_PACKAGE_luci-i18n-dawn-zh-cn CONFIG_LUCI_LANG_zh_Hans; do
  grep -q "^${sym}=y" .config || { echo "::error::方案A 必需配置缺失: ${sym}"; exit 1; }
done
echo "✅ DAWN 源码与简体中文语言包就绪（$(wc -c < "$DAWN_PO") 字节）"

echo "=========================================="
echo "diy-offload-roam.sh 完成"
echo "=========================================="
