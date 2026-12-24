#!/bin/bash
#
# RTL9617C offload 版第三段 DIY
#   执行时机：.config 已加载（含 configs/rtl9617c-offload.config 增量）、defconfig 之前，cwd = openwrt
#
# 分两段：
#   A. 构建期闸门与源码补丁：64K 硬件流表、FE 卸载内建、桥接诊断补丁可干净应用，否则直接红叉
#   B. 运行期默认值：写进 files/，随固件落地
#        1) fw4 软件 + 硬件流卸载全开（L3FE 接管已建立流，同时让硬件 RSS 生效）
#        2) FullCone NAT（路由模式）
#        3) 转发面调优：conntrack 上限 64K、netdev backlog、BBR/fq、RFS steering_flows 64K
#        4) 关掉 bridge-nf-call-*：不让 L2 帧被拉进 netfilter（桥接场景上传掉速的常见头号原因）
#        5) L2 桥接 flow block 绑定：给透传桥 LAN 侧端口补一个 offload flowtable，
#           否则 rtl_fe_install() 恒因 -EOPNOTSUPP 拒装，bridge_flows 永远为 0
#        6) 开机链 fail-open：同步硬件初始化加超时、末尾补拉服务、电源灯打点
#
# 不改上游任何脚本、不改 LAN 地址/主机名；用户已改过的 /etc/config 在保留配置升级时
# 会被这里的 uci-defaults 重新校正一次（这是 offload 版的预期行为）。
set -euo pipefail

# 本脚本在 workflow 里以 "$GITHUB_WORKSPACE/diy-offload.sh" 调用，
# 补丁等仓库附属文件按脚本自身所在目录定位（cwd 此时是 openwrt/）。
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

TARGET_DIR="target/linux/rtl9617c"

 echo "=========================================="
echo "RTL9617C offload：构建期闸门 + 运行期默认值"
echo "=========================================="

# ---------------------------------------------------------------
# A1. 64K 硬件流表
# ---------------------------------------------------------------
if [ ! -d "$TARGET_DIR" ]; then
  echo "::error::找不到 $TARGET_DIR"
  exit 1
fi
FE_HW="$(find "$TARGET_DIR" -name fe_hw.h -print -quit 2>/dev/null || true)"
if [ -z "$FE_HW" ]; then
  echo "::error::$TARGET_DIR 下找不到 fe/fe_hw.h，上游目录结构可能已变"
  exit 1
fi
ENTRIES="$(sed -n 's/^#define[[:space:]]\+RTL_FE_HASH_ENTRIES[[:space:]]\+\([0-9]\+\).*/\1/p' "$FE_HW" | head -n1)"
BUCKET="$(sed -n 's/^#define[[:space:]]\+RTL_FE_HASH_BUCKET[[:space:]]\+\([0-9]\+\).*/\1/p' "$FE_HW" | head -n1)"
if [ "${ENTRIES:-0}" != "65536" ]; then
  echo "::error::${FE_HW} 里 RTL_FE_HASH_ENTRIES=${ENTRIES:-未识别}，offload 版要求 65536"
  exit 1
fi
echo "✅ 硬件流表：RTL_FE_HASH_ENTRIES=${ENTRIES}，RTL_FE_HASH_BUCKET=${BUCKET:-?}（64K）"

# ---------------------------------------------------------------
# A2. FE 卸载编进内核
# ---------------------------------------------------------------
KCFG="$(ls "$TARGET_DIR"/config-* 2>/dev/null | head -n1 || true)"
if [ -z "$KCFG" ]; then
  echo "::error::找不到 $TARGET_DIR/config-*"
  exit 1
fi
if grep -q '^CONFIG_RTL9617C_FE=y' "$KCFG"; then
  echo "✅ 硬件卸载：CONFIG_RTL9617C_FE=y（$(basename "$KCFG")）"
else
  echo "::error::${KCFG} 里 CONFIG_RTL9617C_FE 不是 y，卸载无从谈起"
  exit 1
fi
if grep -q '^CONFIG_RTL9617C_NI=y' "$KCFG"; then
  echo "✅ 网络接口：CONFIG_RTL9617C_NI=y（多队列硬件 RSS 才有意义）"
else
  echo "::warning::CONFIG_RTL9617C_NI 不是 y，硬件 RSS 可能不可用（不阻断）"
fi

# ---------------------------------------------------------------
# A3. FE WAN 桥接学习诊断 + 启动回放补丁（仅 ImmortalWrt 主树）
#
# 背景：XG-PON + 外部主路由 PPPoE 的纯二层透传桥（lan1 <-> pon0）下，
# FE state 长期 bridge_flows=0、resources 全空，而驱动各学习失败点都
# 静默回退软件桥，外部无法判断卡在哪一关。本补丁：
#   1) 每个未进入硬件学习的关口加原子计数，只读暴露到
#      /sys/kernel/debug/rtl9617c_fe_bridge/stats，并记录最近一次负 errno；
#   2) FE 为内置且 probe/端口绑定晚于物理口 UP 时，start 末尾在 rtnl 下
#      幂等回放一次 ingress 钩子挂载（hook_dev 自带按 netdev 去重）。
# 所有观测钩子均保持 NF_ACCEPT，学不会仍走原软件桥，fail-open 不断网。
#
# 补丁按 crysister/rtl9617c-immortalwrt 71c78e1d 上下文生成；若上游改动
# 导致无法干净应用，直接红叉终止，避免产出“编译成功但无诊断能力”的固件。
# ---------------------------------------------------------------
FE_BRIDGE_REL="$(find "$TARGET_DIR" \
  -path '*/drivers/net/ethernet/realtek/rtl9617c/fe/fe_bridge.c' \
  -print -quit 2>/dev/null || true)"
FE_BRIDGE_PATCH="$SCRIPT_DIR/patches/rtl9617c/0001-rtl9617c-fe-bridge-diag-replay.patch"
IS_IW_TREE=0
if [ -f feeds.conf.default ] && grep -qi 'immortalwrt' feeds.conf.default; then
  IS_IW_TREE=1
fi

if [ "$IS_IW_TREE" = "1" ]; then
  if [ -z "$FE_BRIDGE_REL" ] || [ ! -f "$FE_BRIDGE_REL" ]; then
    echo "::error::在 $TARGET_DIR 下找不到 fe/fe_bridge.c，无法应用 FE 桥接诊断补丁（上游目录结构可能已变）"
    exit 1
  fi

  if grep -q 'rtl_fe_bs_inc' "$FE_BRIDGE_REL"; then
    echo "ℹ️ FE 桥接诊断补丁已存在于 $(basename "$FE_BRIDGE_REL")，跳过重复应用"
  else
    if [ ! -f "$FE_BRIDGE_PATCH" ]; then
      echo "::error::缺少补丁文件 $FE_BRIDGE_PATCH"
      exit 1
    fi

    # 补丁路径里带 files-6.18；若上游内核小版本目录变化（如 files-6.19），
    # 按实际目录名改写补丁头再尝试，上下文不匹配仍会在 apply 阶段失败。
    PATCH_USE="$FE_BRIDGE_PATCH"
    FE_VER_DIR="$(printf '%s\n' "$FE_BRIDGE_REL" | \
      sed -n "s#^${TARGET_DIR}/\(files-[^/]*\)/.*#\1#p")"
    PATCH_TMP=""
    if [ -n "$FE_VER_DIR" ] && [ "$FE_VER_DIR" != "files-6.18" ]; then
      PATCH_TMP="$(mktemp --suffix=.patch)"
      sed "s#files-6\.18#${FE_VER_DIR}#g" "$FE_BRIDGE_PATCH" > "$PATCH_TMP"
      PATCH_USE="$PATCH_TMP"
      echo "ℹ️ 内核版本目录为 $FE_VER_DIR，已按此改写补丁路径后尝试应用"
    fi

    APPLY_OK=0
    APPLY_LOG="$(mktemp)"
    # 先严格应用；若仅续行缩进/tab 被归一导致上下文空白不一致，再忽略空白匹配。
    # C 语义不依赖这些续行对齐，新增行缩进风格不影响编译与运行。
    if git apply --check -p1 "$PATCH_USE" >>"$APPLY_LOG" 2>&1 && \
       git apply -p1 "$PATCH_USE" >>"$APPLY_LOG" 2>&1; then
      APPLY_OK=1
    elif git apply --ignore-whitespace --check -p1 "$PATCH_USE" >>"$APPLY_LOG" 2>&1 && \
         git apply --ignore-whitespace -p1 "$PATCH_USE" >>"$APPLY_LOG" 2>&1; then
      echo "ℹ️ 补丁存在上下文空白差异，已按忽略空白方式应用"
      APPLY_OK=1
    elif command -v patch >/dev/null 2>&1 && \
         patch -p1 -l < "$PATCH_USE" >>"$APPLY_LOG" 2>&1; then
      # -l 忽略输入与上下文的空白差异；能写入即视为成功（patch 失败会留 reject 并返回非 0）
      APPLY_OK=1
    fi

    if [ "$APPLY_OK" != "1" ]; then
      echo "::error::FE 桥接诊断补丁无法干净应用（上游 fe_bridge.c 可能已更新）。为避免产出无法定位桥接卸载的固件，终止本次编译。"
      tail -n 40 "$APPLY_LOG" | sed 's/^/::error::  /' || true
      rm -f "$APPLY_LOG" "$PATCH_TMP"
      exit 1
    fi
    rm -f "$APPLY_LOG" "$PATCH_TMP"
    echo "✅ 已应用 FE 桥接诊断/启动回放补丁：$FE_BRIDGE_REL"
    echo "   刷后只读节点：/sys/kernel/debug/rtl9617c_fe_bridge/stats"
  fi
else
  echo "ℹ️ 非 ImmortalWrt 主树（feeds.conf.default 无 immortalwrt 标识），跳过 FE 桥接诊断补丁"
fi

# ---------------------------------------------------------------
# B. 运行期默认值
# ---------------------------------------------------------------
mkdir -p files/etc/sysctl.d files/etc/uci-defaults files/etc/modprobe.d

# B1. 转发面 sysctl
cat > files/etc/sysctl.d/99-rtl-offload.conf <<'SYSCTL'
# RTL9617C offload 版：转发面调优（开机由 /etc/init.d/sysctl 应用；-e 语义下未知键忽略）

# 2.5G/10G 突发抛收：把软中断队列扔深一点，避免突发丢包
net.core.netdev_max_backlog = 8192
net.core.netdev_budget = 600

# conntrack：上限与 64K 硬件流表容量对齐；超时放宽减少重连开销
net.netfilter.nf_conntrack_max = 65536
net.netfilter.nf_conntrack_tcp_timeout_established = 7440
net.netfilter.nf_conntrack_udp_timeout = 120
net.netfilter.nf_conntrack_udp_timeout_stream = 300

# 拥塞控制 / 队列
net.ipv4.tcp_congestion_control = bbr
net.ipv4.tcp_fastopen = 3
net.core.default_qdisc = fq

# 桥接场景：不让 L2 帧进入 netfilter（br_netfilter 在也不生效；不在则这些键不存在，忽略）
net.bridge.bridge-nf-call-iptables = 0
net.bridge.bridge-nf-call-ip6tables = 0
net.bridge.bridge-nf-call-arptables = 0
SYSCTL

# B2. conntrack 桶数（nf_conntrack 内建时此文件无效果，保留以备模块化）
cat > files/etc/modprobe.d/30-rtl-offload.conf <<'MODPROBE'
# 桶数按上限 1/4 估：65536 / 4 = 16384
options nf_conntrack hashsize=16384
MODPROBE

# B3. 首次启动 / 保留配置升级后，把卸载开关校正成 offload 版默认值
cat > files/etc/uci-defaults/94-rtl-offload <<'UCI'
#!/bin/sh
# RTL9617C offload 版默认值
# 1) fw4 软件 + 硬件流卸载全开：已建立流交给 L3FE，同时触发硬件 RSS
#    （平台 packet-steering.sh 检测到 flow_offloading(_hw)=1 后会把软件 RPS 归零，
#      避免包跨核 IPI 来回倒腾，这是桥接/路由场景上传不掉速的关键）
if [ -f /etc/config/firewall ]; then
	uci -q set firewall.@defaults[0].flow_offloading='1'
	uci -q set firewall.@defaults[0].flow_offloading_hw='1'
	uci -q set firewall.@defaults[0].fullcone='1'
	uci -q set firewall.@defaults[0].fullcone6='0'
	uci -q commit firewall
fi
# 2) RFS 流表条目 32768 -> 65536，与 64K 硬件表容量匹配
if [ -f /etc/config/network ]; then
	uci -q set network.@globals[0].steering_flows='65536'
	uci -q commit network
fi
exit 0
UCI
chmod +x files/etc/uci-defaults/94-rtl-offload

# B4. L2 桥接硬件卸载的 flow block 绑定（透传桥 LAN 侧）
#
# 背景：FE 的桥接学习要求规则两端端口都已注册 CLSACT_INGRESS flow block
#       （rtl_fe_port_ready() 判 port->bindings 非 0），否则 rtl_fe_install()
#       直接返回 -EOPNOTSUPP，学到的桥接规则永远进不了硬件，bridge_flows 恒为 0。
#       fw4 只给防火墙 zone 内的设备建 flowtable；纯二层透传桥（br-wan =
#       lan1 + pon0）两侧都不在 zone 里（pon0 仅因 IPTV 子接口被一并带上），
#       所以 LAN 侧必须显式补一个带 flags offload 的 flowtable。
#       该 flowtable 不挂任何 rule，只用于让端口注册 flow block，不改变转发
#       语义；fw4 每次重载会 flush 并重新 include 本片段，绑定自动恢复。
#       换桥接成员口（例如改用 lan4 作 WAN）时同步改 devices 列表。
mkdir -p files/etc/nftables.d
cat > files/etc/nftables.d/95-rtl9617c-lan1-offload.nft <<'NFT'
# rtl9617c: 为透传桥 LAN 侧端口注册 CLSACT_INGRESS flow block，
# 使 FE 桥接卸载（bridge_flows）能够落地。改桥接成员口时同步改这里。
flowtable ft_l2wan {
	hook ingress priority filter
	devices = { "lan1" }
	flags offload
}
NFT

# B5. 开机链 fail-open + 阶段打点
#
# 实机故障指纹：管理地址 192.168.1.1 能 ping，但 80 / 22 / 23 / 53 全部拒绝——
# 说明内核和网络起来了，而用户态服务一个都没起。rcS 是串行执行的：
#   * S19 的 dropbear / dnsmasq 依赖 br-lan，此时桥还没建好，个别板型上会
#     直接退出并耗尽 procd 的重启次数；
#   * S2x 的同步硬件初始化（packet-steering / qos-v2 apply）一旦长时间不
#     返回，后面的 S50uhttpd 就永远没有机会启动。
# 这里做三件事，全部 fail-open，绝不阻断开机：
#   1) 给同步步骤加 timeout，超时就跳过；
#   2) 开机末尾兜底重启 dropbear / dnsmasq / uhttpd；
#   3) S21/S36/S51/S91 用电源灯闪 1/2/3/4 次打点——不用串口也能判断卡在哪一段。
echo "---- B5 开机链 fail-open 与阶段打点 ----"
PS_SH="$(find target/linux -path '*/platform/packet-steering.sh' -print -quit 2>/dev/null || true)"
if [ -n "${PS_SH:-}" ] && ! grep -q 'timeout 8 /usr/libexec/network/packet-steering.uc' "$PS_SH"; then
  sed -i 's#^/usr/libexec/network/packet-steering.uc "\$@"$#timeout 8 /usr/libexec/network/packet-steering.uc "$@" || exit 0#' "$PS_SH"
  echo "✅ $(printf '%s' "$PS_SH" | sed 's#^.*/target#target#'): packet-steering.uc 加 8s 超时（超时即跳过）"
fi
QOS_INIT="$(grep -rlF '"$APPLY_BIN" apply' package feeds 2>/dev/null | head -n1 || true)"
if [ -n "${QOS_INIT:-}" ]; then
  sed -i 's#"\$APPLY_BIN" apply#timeout 20 "\$APPLY_BIN" apply || logger -t rtl9617c-qos-v2 "apply timeout, skipped"#' "$QOS_INIT"
  echo "✅ $(basename "$QOS_INIT"): qos-v2 apply 加 20s 超时（超时即跳过）"
fi

mkdir -p files/etc/init.d files/etc/rc.d
cat > files/etc/init.d/boot-keep-services <<'KEEP'
#!/bin/sh
# 开机末尾兜底：S19 启动时 br-lan 尚未建立，dropbear/dnsmasq 可能直接退出；
# 这里在 rcS 收尾阶段再拉一次，保证登录入口一定存在。
/etc/init.d/dropbear restart >/dev/null 2>&1 || true
/etc/init.d/dnsmasq  restart >/dev/null 2>&1 || true
/etc/init.d/uhttpd   restart >/dev/null 2>&1 || true
exit 0
KEEP
chmod 0755 files/etc/init.d/boot-keep-services
ln -sfn ../init.d/boot-keep-services files/etc/rc.d/S97boot-keep-services

boot_mark() {
  cat > "files/etc/init.d/boot-mark-$1" <<MARK
#!/bin/sh
# 启动阶段打点：电源灯闪 $2 次
echo "stage-$1 \$(date +%s)" >> /tmp/boot-mark.log
LED=""
for l in /sys/class/leds/*; do
  case "\$l" in *PWR*|*pwr*|*power*|*Power*) LED="\$l" ;; esac
done
[ -n "\$LED" ] || exit 0
echo none > "\$LED/trigger" 2>/dev/null
n=$2
while [ "\$n" -gt 0 ]; do
  echo 1 > "\$LED/brightness" 2>/dev/null
  sleep 0.3
  echo 0 > "\$LED/brightness" 2>/dev/null
  sleep 0.3
  n=\$((n-1))
done
echo 1 > "\$LED/brightness" 2>/dev/null
exit 0
MARK
  chmod 0755 "files/etc/init.d/boot-mark-$1"
  ln -sfn "../init.d/boot-mark-$1" "files/etc/rc.d/S$3boot-mark-$1"
}
boot_mark 1 1 21
boot_mark 2 2 36
boot_mark 3 3 51
boot_mark 4 4 91
echo "✅ 已写入 files/etc/rc.d/S21|S36|S51|S91boot-mark-*（电源灯 1/2/3/4 次）与 S97boot-keep-services"

echo "✅ 已写入 files/etc/sysctl.d/99-rtl-offload.conf"
echo "✅ 已写入 files/etc/modprobe.d/30-rtl-offload.conf"
echo "✅ 已写入 files/etc/uci-defaults/94-rtl-offload（flow_offloading(_hw)=1 / fullcone / steering_flows=65536）"
echo "✅ 已写入 files/etc/nftables.d/95-rtl9617c-lan1-offload.nft（L2 桥接 flow block 绑定）"
echo "=========================================="
echo "diy-offload.sh 完成"
echo "=========================================="
