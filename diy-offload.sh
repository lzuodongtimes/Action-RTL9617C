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
#        6) 开机链 fail-open：同步硬件初始化加超时，且不让 qos-v2 拆掉 B4 的 flow block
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
# 3) 保留配置升级时 /etc/init.d/rtl9617c-qos-v2 可能仍是旧版（无超时），
#    在 S10boot 幂等补上，避免同步 apply 卡住 S25、挡住 S50uhttpd。
QOS_INIT=/etc/init.d/rtl9617c-qos-v2
if [ -f "$QOS_INIT" ] && ! grep -q 'timeout 20 "\$APPLY_BIN" apply' "$QOS_INIT"; then
	sed -i 's#^\([[:space:]]*\)"\$APPLY_BIN" apply#\1timeout 20 "$APPLY_BIN" apply || logger -t rtl9617c-qos-v2 "apply timeout, skipped"#' "$QOS_INIT"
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
#
# 关键修复（后台「拒绝连接」的真正根因）：
#   早期版本把 ft_l2wan 写进 /etc/nftables.d/，被 fw4 include 到 `table inet fw4`
#   内部。而 94-rtl-offload 打开 flow_offloading(_hw)=1 后，fw4 自己会在同一张
#   `table inet fw4` 里建 `flowtable ft`，其 devices 由 resolve_offload_devices()
#   展开 br-lan 的下级端口得到，默认配置下恰好就是 lan1..lan4。
#   内核 nf_tables_api.c 的 nft_register_flowtable_net_hooks() 会遍历同一 table
#   下所有 flowtable，并用 nft_hook_list_find() 按设备名查重，命中即返回 -EEXIST
#   （与 hook/priority 无关）。因此只要 br-lan 起来、ft 包含 lan1，fw4 的
#   `nft -f` 整份规则集就会事务性失败；而 `fw4 -q reload` 静默吞掉错误，设备
#   永远停在开机时 lan zone 设备列表为空的那份规则上，入站全被 handle_reject
#   拒绝（ping 回 port-unreachable、80/22 回 TCP RST）。
#   解法：把 ft_l2wan 放到独立 table `inet rtl9617c_l2wan`，通过 fw4 的
#   ruleset-post 自动包含目录在 `table inet fw4` 之外加载。内核只在同 table 内
#   查重，跨 table 不冲突；FE 驱动 rtl_fe_setup_tc() 按 flow_block 分别绑定，
#   桥接卸载能力与默认配置下的管理面同时保住。
mkdir -p files/usr/share/nftables.d/ruleset-post
cat > files/usr/share/nftables.d/ruleset-post/95-rtl9617c-l2wan.nft <<'NFT'
# rtl9617c: 为透传桥 LAN 侧端口注册 CLSACT_INGRESS flow block，
# 使 FE 桥接卸载（bridge_flows）能够落地。改桥接成员口时同步改这里。
# 必须放在独立 table：与 `table inet fw4` 的 flowtable ft 同表同设备会触发
# 内核 nft_hook_list_find() 的 -EEXIST，导致整份 fw4 规则集加载失败。
table inet rtl9617c_l2wan
flush table inet rtl9617c_l2wan
table inet rtl9617c_l2wan {
	flowtable ft_l2wan {
		hook ingress priority filter;
		devices = { "lan1" };
		flags offload;
	}
}
NFT
[ -s files/usr/share/nftables.d/ruleset-post/95-rtl9617c-l2wan.nft ] || {
  echo "::error::B4 L2 桥接 flow block 片段未写入，终止编译"
  exit 1
}
rm -f files/etc/nftables.d/95-rtl9617c-lan1-offload.nft

# B5. 开机链加固：fw4 时序 + qos-v2 / packet-steering 同步调用 fail-open
#
# 真正导致「后台拒绝连接」的是 B4 的 flowtable 与 fw4 自身 flowtable 同表同设备
# 冲突（内核 nft_register_flowtable_net_hooks() 返回 -EEXIST，整份规则集加载
# 失败），已在 B4 通过独立 table 修复。这里保留开机链加固，避免任何残留同步
# 阻塞再次挡住 S50uhttpd，并让 fw4 首次加载尽量拿到已就绪的 br-lan：
#   1) firewall 启动顺序 S19 -> S21（netifd 之后）；
#   2) qos-v2-apply 只删自己的 pref 10 filter，不删 clsact qdisc，保住 B4 绑定；
#   3) qos-v2 init.d 给 apply 套 timeout 20（此前全树 head -n1 误改 iptv-v2）；
#   4) packet-steering.uc 保留 8s 超时（此前的补丁已打到正确文件）。
echo "---- B5 开机链加固（fw4 时序 + 同步调用 fail-open）----"

# 必须精确定位 rtl9617c 自己的副本：全树 find 会先命中 bcm4908 的
# Broadcom 版 packet-steering.sh（目录字母序更靠前，根本没有 packet-steering.uc
# 调用），导致 sed 不匹配、写后自检误报并终止编译。
PS_SH="$TARGET_DIR/base-files/usr/libexec/platform/packet-steering.sh"
if [ -f "$PS_SH" ] && ! grep -q 'timeout 8 /usr/libexec/network/packet-steering.uc' "$PS_SH"; then
  sed -i 's#^/usr/libexec/network/packet-steering.uc "\$@"$#timeout 8 /usr/libexec/network/packet-steering.uc "$@" || exit 0#' "$PS_SH"
  grep -q 'timeout 8 /usr/libexec/network/packet-steering.uc' "$PS_SH" || {
    echo "::error::packet-steering.uc 超时补丁未落地，终止编译"
    exit 1
  }
  echo "✅ $PS_SH: packet-steering.uc 加 8s 超时（超时即跳过）"
elif [ ! -f "$PS_SH" ]; then
  echo "::error::找不到 $PS_SH，上游 target 目录结构可能已变"
  exit 1
fi

QOS_FEED="feeds/rtl9617c/luci-app-rtl9617c-qos-v2"
QOS_INIT="$QOS_FEED/root/etc/init.d/rtl9617c-qos-v2"
QOS_APPLY="$QOS_FEED/root/usr/libexec/rtl9617c-qos-v2-apply"

if [ ! -f "$QOS_INIT" ] || [ ! -f "$QOS_APPLY" ]; then
  echo "::error::找不到 qos-v2 源码（$QOS_INIT / $QOS_APPLY），无法保证开机链不被 B4 冲突阻塞"
  exit 1
fi

if ! grep -q "tc', 'qdisc', 'del', 'dev', dev, 'clsact'" "$QOS_APPLY"; then
  echo "::warning::qos-v2-apply 中未找到 clsact 删除语句，上游可能已修复，跳过该补丁"
else
  # 只去掉删除 clsact qdisc 的那一行，保留 qos-v2 自己的 pref 10 filter 清理
  sed -i "/run_cmd(tc_with_bin(\['tc', 'qdisc', 'del', 'dev', dev, 'clsact'\]), true);/d" "$QOS_APPLY"
  if grep -q "tc', 'qdisc', 'del', 'dev', dev, 'clsact'" "$QOS_APPLY" || \
     ! grep -q "tc', 'filter', 'del', 'dev', dev, 'ingress', 'pref', '10'" "$QOS_APPLY"; then
    echo "::error::qos-v2-apply 保留 flow block 的补丁未落地，终止编译"
    exit 1
  fi
  echo "✅ rtl9617c-qos-v2-apply: 不再删除 clsact qdisc，保住 B4 的 CLSACT_INGRESS flow block"
fi

if ! grep -q 'timeout 20 "\$APPLY_BIN" apply' "$QOS_INIT"; then
  sed -i 's#^\([[:space:]]*\)"\$APPLY_BIN" apply#\1timeout 20 "$APPLY_BIN" apply || logger -t rtl9617c-qos-v2 "apply timeout, skipped"#' "$QOS_INIT"
fi
if ! grep -q 'timeout 20 "\$APPLY_BIN" apply' "$QOS_INIT"; then
  echo "::error::qos-v2 apply 超时补丁未落地到 $QOS_INIT，终止编译"
  exit 1
fi
echo "✅ rtl9617c-qos-v2: 开机 apply 加 20s 超时（超时即跳过，不拦 S50uhttpd）"

# 4) 启动顺序：fw4 必须在 netifd 之后首次加载
#
# 实机指纹（ARP 正常、ping 回 port-unreachable、22/80 回 RST）说明 fw4 的
# defaults input REJECT 已生效，但 lan zone 的 input ACCEPT 没覆盖入站。
# 上游默认 S19firewall 早于 S20network，fw4 首次生成规则时 netifd 尚未上报
# br-lan，lan zone 的设备列表为空；offload 版叠加 B4 flowtable 与 preinit
# 手工建桥后，ifup 热重载补规则的时序被打乱，入站就一直被 REJECT。
# 把 fw4 挪到 S21（network 之后、qos-v2 之前），首次加载即拿到 br-lan，
# lan zone 规则一次生成到位，不再依赖 ifup 热重载时序。
mkdir -p files/etc/rc.d
cat > files/etc/rc.d/S19firewall <<'NOOP'
#!/bin/sh
# 已由 S21firewall 在 netifd 之后接管（offload 版开机链顺序修复）
exit 0
NOOP
chmod 0755 files/etc/rc.d/S19firewall
ln -sfn ../init.d/firewall files/etc/rc.d/S21firewall
echo "✅ 已把 firewall 启动顺序从 S19 调整到 S21（netifd 之后，确保 lan zone 放行规则生效）"

echo "✅ 已写入 files/etc/sysctl.d/99-rtl-offload.conf"
echo "✅ 已写入 files/etc/modprobe.d/30-rtl-offload.conf"
echo "✅ 已写入 files/etc/uci-defaults/94-rtl-offload（flow_offloading(_hw)=1 / fullcone / steering_flows=65536）"
echo "✅ 已写入 files/usr/share/nftables.d/ruleset-post/95-rtl9617c-l2wan.nft（独立 table，L2 桥接 flow block 绑定）"
echo "=========================================="
echo "diy-offload.sh 完成"
echo "=========================================="
