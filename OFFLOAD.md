# RTL9617C offload 版说明

目标：对齐 `PonWrt-Offload-Tuned` 的三条硬优化（桥接硬件卸载 / 64K 流表 / FullCone NAT），
但载体差异必须说清楚：**Airoha 的 PPE 补丁在 Realtek RTL9617C 上不适用，也不需要**。

## 一、两条新 build

| 工作流 | 上游 | Release 前缀 | 6h 轮询 |
|---|---|---|---|
| `build-openwrt-offload.yml` | `lyq1996/rtl9617c-openwrt@refactor` | `rtl9617c-openwrt-offload-` | `25 */6` |
| `build-immortalwrt-offload.yml` | `crysister/rtl9617c-immortalwrt@master` | `rtl9617c-immortalwrt-offload-` | `55 */6` |

节奏与原有两条完全一致（原有：`10 */6` / `40 */6`，四条错开 10/25/40/55）：
每 6 小时探测上游 HEAD，与上次 Release body 里的 `upstream_sha` / `pk_sha` 比对，
**有变更才编，没变更 check 直接跳过**；也可以随时手动 Run workflow（手动一律编）。

编排复用 `.github/workflows/rtl9617c-pipeline.yml`。
原有 `build-openwrt.yml` / `build-immortalwrt.yml` **未改一行**，前缀、缓存、Release 清理全部隔离。

### 一个容易踩的坑：`trigger_event`

可复用工作流里的 `github.event_name` 不可靠（可能不是 `schedule`）。若直接用，
定时轮询会退化成“每 6 小时都全量重编一次”。所以流水线加了一个 `trigger_event` 输入，
由调用方传 `${{ github.event_name }}`，check 里以它为准：

```bash
EVENT="${TRIGGER_EVENT:-${{ github.event_name }}}"
```

传空了就当作手动触发（宁可多编一次，不能误跳）。

## 二、Release 里到底有什么

每个成功固件的 Release 同时挂上：

- 固件产物：`*.squashfs-sysupgrade.itb`、`*-initramfs-recovery.itb`、`sha256sums` 等（`firmware/*`）
- 源码快照：`openwrt-src.tar.gz`（主树，含 .git）+ `packages-src.tar.gz`（rtl9617c feed，含 submodule）
- body 里的比对锥点：`upstream_sha: <40位>` / `pk_sha: <40位>`

上游删库或不可达时，check 会把 `source_mode` 切到 `mirror`，直接从同前缀最后一份 Release 里的
两份源码快照补编一次；连快照也没有就冻结本轮，保留最后一版固件。旧版本清理只删同前缀的，
保留最新 3 份。

## 三、三条优化的真实落地点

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

## 四、“测速上传掉速”到底在修什么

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

## 五、继续保留的约束

- 四个插件不编：homeproxy、frp(frpc)、集客 AC(gecoosac)、zerotier
  （`!` 前缀在主清单里，offload 版同样跑这套校验）。
- 系统 → 插件菜单仍然隐藏（`diy-part2.sh` 不变）。
- Rust 探测顺序修正（`diy-part1.sh`）不变，`rtl9617c-pon-control` 的 OMCI 静态库照常过。
