#!/bin/bash
#
# RTL9617C offload 版第三段 DIY
#   执行时机：.config 已加载（含 configs/rtl9617c-offload.config 增量）、defconfig 之前，cwd = openwrt
#
# 分两段：
#   A. 构建期闸门：驱动必须仍带 64K 硬件流表、FE 卸载必须still编进内核，否则直接红叉
#   B. 运行期默认值：写进 files/，随固件落地
#        1) fw4 软件 + 硬件流卸载全开（L3FE 接管已建立流，同时让硬件 RSS 生效）
#        2) FullCone NAT（路由模式）
#        3) 转发面调优：conntrack 上限 64K、netdev backlog、BBR/fq、RFS steering_flows 64K
#        4) 关掉 bridge-nf-call-*：不让 L2 帧被拉进 netfilter（桥接场景上传掉速的常见头号原因）
#
# 不改上游任何脚本、不改 LAN 地址/主机名；用户已改过的 /etc/config 在保留配置升级时
# 会被这里的 uci-defaults 重新校正一次（这是 offload 版的预期行为）。
set -euo pipefail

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

echo "✅ 已写入 files/etc/sysctl.d/99-rtl-offload.conf"
echo "✅ 已写入 files/etc/modprobe.d/30-rtl-offload.conf"
echo "✅ 已写入 files/etc/uci-defaults/94-rtl-offload（flow_offloading(_hw)=1 / fullcone / steering_flows=65536）"
echo "=========================================="
echo "diy-offload.sh 完成"
echo "=========================================="
