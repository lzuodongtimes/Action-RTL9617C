# RTL9617C offload 版说明

目标：对齐 `PonWrt-Offload-Tuned` 的三条硬优化（桥接硬件卸载 / 64K 流表 / FullCone NAT），
但载体差异必须说清楚：**Airoha 的 PPE 补丁在 Realtek RTL9617C 上不适用，也不需要**。

## 一、两条新 build

| 工作流 | 上游 | Release 前缀 |
|---|---|---|
| `build-openwrt-offload.yml` | `lyq1996/rtl9617c-openwrt@refactor` | `rtl9617c-openwrt-offload-` |
| `build-immortalwrt-offload.yml` | `crysister/rtl9617c-immortalwrt@master` | `rtl9617c-immortalwrt-offload-` |

两条都只手动触发（默认不挂 cron，省额度），编排复用 `.github/workflows/rtl9617c-pipeline.yml`。
原有 `build-openwrt.yml` / `build-immortalwrt.yml` **未改一行**，前缀、缓存、Release 清理全部隔离。

## 二、三条优化的真实落地点

### 1. 桥接/路由硬件卸载 —— 内核已内建，关键是运行期开关

`target/linux/rtl9617c/config-6.18` 已固定：

```
CONFIG_RTL9617C_FE=y    # Flow engine：routed + bridged 两类流都交给 FE
CONFIG_RTL9617C_NI=y    # 多队列网口 + 硬件 RSS
CONFIG_RTL9617C_PON=y
CONFIG_RTL9617C_RPS=y
```

驱动 Kconfig 原文：*"Offload routed and bridged flows to the RTL9617C flow engine
through the flow block API (tc flower, netfilter flowtable)"*。
根本没东西可补，**缺的是把开关打开**（OpenWrt 默认 `flow_offloading=0`）。
`diy-offload.sh` 通过 `/etc/uci-defaults/94-rtl-offload` 写成默认值：

```
firewall.@defaults[0].flow_offloading='1'
firewall.@defaults[0].flow_offloading_hw='1'
firewall.@defaults[0].fullcone='1'
network.@globals[0].steering_flows='65536'
```

### 2. 64K 流表 —— 驱动默认就是 65536，改为闸门锁死

```c
/* target/linux/rtl9617c/files-6.18/.../fe/fe_hw.h */
#define RTL_FE_HASH_ENTRIES 65536
#define RTL_FE_HASH_BUCKET  32
```

所以不做扩表补丁，而是在构建期卡住：`diy-offload.sh` 读 `fe_hw.h`，
`RTL_FE_HASH_ENTRIES != 65536` 直接 `::error::` 中止 —— 上游后来改小也跑不掉。

### 3. FullCone NAT

`configs/rtl9617c-offload.config` 打开 `CONFIG_PACKAGE_kmod-nft-fullcone=y`；
本树自带 fw4 fullcone 补丁与 nftables fullcone 表达式支持。路由模式下一对一全锥；
桥接模式（上级路由拨号）下不经过本机 NAT，该功能不参与转发，不影响。

## 三、“测速上传掉速”到底在修什么

场景：**桥接模式、上级路由拨号**，即 LAN ↔ PON 二层转发。

平台自带 `target/linux/rtl9617c/base-files/usr/libexec/platform/packet-steering.sh`
里写得很直白：

> When hardware offload is disabled, LAN ports bypass L2FE directly to CPU0 (rx0),
> so software RPS must steer softirqs off CPU0 even though 4 RX IRQs exist.

换成中文：**卸载没开 → 全部流量涌到 CPU0 单核 → 2.5G 口上传必掉**。
本版把方向修正为：

1. `flow_offloading(_hw)=1` → FE 接管 + 硬件 RSS 生效；脚本检测到后会把软件 RPS **归零**，
   不再跨核 IPI 互相倒腾（这是反向拖累带宽的根源）。
2. `steering_flows=65536`，RFS 条目与 64K 硬件表对齐。
3. `net.bridge.bridge-nf-call-* = 0`，L2 帧不进 netfilter（br_netfilter 在也不生效）。
4. conntrack 上限 64K / backlog 8192 / BBR+fq。

**边界声明**：以上是把驱动与平台脚本明确推荐的组合配到位，属工程对齐，
不是“已实测修复”。若你的链路仍有上传掉速，按下面命令取证据再定位：

```sh
# 1) FE 是否真的 enabled
cat /sys/kernel/debug/*ethernet*/state
# 2) 硬件流表用量（当前/65536）
cat /sys/kernel/debug/*ethernet*/fe 2>/dev/null || true
# 3) 卸载开关的战时值
uci show firewall | grep flow_offloading
# 4) 硬件流表实例
nft list flowtables
# 5) RPS 是否已归零（应该有四队列 IRQ、RPS=0）
for q in /sys/class/net/lan*/queues/rx-*/rps_cpus; do echo "$q: $(cat $q)"; done
cat /proc/interrupts | grep rtl9617c
# 6) 看丢包在哪一段
ethtool -S lan1 | head -40
```

## 四、继续保留的约束

- 四个插件不编：homeproxy、frp(frpc)、集客 AC(gecoosac)、zerotier
  （`!` 前缀在主清单里，offload 版同样跑这套校验）。
- 系统 → 插件菜单仍然隐藏（`diy-part2.sh` 不变）。
- Rust 探测顺序修正（`diy-part1.sh`）不变，`rtl9617c-pon-control` 的 OMCI 静态库照常过。
