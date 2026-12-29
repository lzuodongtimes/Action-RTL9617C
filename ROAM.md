# 方案 A 中文无线漫游说明（offload + 802.11k/v/r + DAWN）

本说明对应两条独立构建线：

| 构建 | Release 前缀 | 上游源码 |
|---|---|---|
| `Build ImmortalWrt Offload Roam (rtl9617c)` | `rtl9617c-immortalwrt-offload-roam-` | `crysister/rtl9617c-immortalwrt@master` |
| `Build OpenWrt Offload Roam (rtl9617c)` | `rtl9617c-openwrt-offload-roam-` | `lyq1996/rtl9617c-openwrt@refactor` |

两条线都**完整保留原 offload 版的全部能力**（64K 硬件流表、FE 桥接/路由硬件卸载、FullCone NAT、BBR/fq、QoS v2、L2TP/PPTP VPN、中文 LuCI），只在其上叠加方案 A 的无线漫游功能。

## 1. 方案 A 是什么

**有线回程的多 AP 组网 + 802.11k/v/r 快速漫游 + DAWN 智能漫游引导**。

- 每个 AP 用网线接到主路由/交换机（同一二层网络），设置相同 SSID、相同密码、**相同加密方式（推荐 WPA2-PSK/AES）**；
- **802.11k**：AP 向终端提供邻居 AP 列表和信号测量，缩短扫信道时间；
- **802.11v**：AP 可主动建议终端切换到更合适的 AP（DAWN 的 `kicking=3` 通过 BSS Transition 实现）；
- **802.11r**：终端在 AP 间切换时复用已协商密钥，切换降到几十～一两百毫秒；
- **DAWN**：去中心化漫游控制器，各节点通过 umdns 自动发现、TCP 1026 交换终端信号/负载信息，择机引导终端漫游。

**这不是无线 Mesh**：RTL9617C 平台 rtw89 驱动不开放 `NL80211_IFTYPE_MESH_POINT`，无法建立 802.11s mesh 口。想让终端覆盖无死角，仍然需要给每个 AP 拉网线。

## 2. 新增功能的中文界面

随固件编译进：

- `dawn`（漫游守护进程）
- `luci-app-dawn`（LuCI 管理页）
- `luci-i18n-dawn-zh-cn`（上游完整的简体中文词条）
- `umdns`（DAWN 节点发现）

LuCI 默认语言固定为 `zh_cn`（不使用 auto，避免英文浏览器把界面变成英文）。管理路径：

- **网络 → DAWN**：DAWN 参数（计时器、漫游评分权重、踢出阈值等，全中文）
- **状态 → DAWN → 网络概览 / 接收信号图**：查看各 AP 与终端信号、漫游评分

## 3. 出厂默认漫游参数

首次开机（及恢复出厂）时，无线 AP 接口自动带：

| 参数 | 默认值 | 作用 |
|---|---|---|
| `ieee80211k` | `1` | 开启 802.11k 无线资源测量 |
| `rrm_neighbor_report` / `rrm_beacon_report` | `1` | 邻居报告 / 信标报告 |
| `ieee80211r` | `1` | 开启 802.11r 快速切换 |
| `mobility_domain` | `4f57` | 统一漫游域，所有节点必须一致 |
| `ft_psk_generate_local` | `1` | WPA2-PSK 下各 AP 本地生成 PMK-R1，无需同步密钥 |
| `ft_over_ds` | `0` | 用空口切换（over-the-air），兼容性最好 |
| `bss_transition` | `1` | 开启 802.11v BSS Transition，配合 DAWN 引导 |

DAWN 默认 `kicking=3`（RSSI 对比 + 绝对 RSSI 共同判定，用 802.11v 软引导），并补上 `set_hostapd_nr=1`（静态邻居报告）和 `duration=150`（802.11k BEACON 测量时长）。

保留配置升级时，`96-rtl-roam` **只补缺失项**，不会覆盖你已经手动设定的值。

## 4. 多台设备组网（主路由 + AP 节点）

1. 主路由（刷本固件）负责 PPPoE 拨号、DHCP、DNS、防火墙和 NPU/FE 硬件卸载；
2. 从节点同样刷本固件时，设为 **dumb AP**：关闭 DHCP、关闭 NAT/防火墙、LAN 口接主路由 LAN/交换机；
3. 所有节点的无线设置相同：SSID、密码、加密方式（WPA2-PSK/AES）；`mobility_domain` 保持 `4f57`；
4. 2.4G 用 1/6/11 错开，5G 选互不重叠信道；同频同功率不要叠得太密；
5. 节点间需能互通 mDNS（UDP 5353）与 DAWN TCP 1026，LAN 防火墙保持放行。

## 5. 混搭华硕 / 中兴路由器当 AP

可以，但达不到全同固件那种无感级别：

- 华硕：官方固件「无线接入点 (AP) 模式」会关闭 NAT/防火墙/DHCP，官方固件支持 802.11k/v、不开放 802.11r 开关，AiMesh 只在华硕自家设备间生效；
- 中兴：家用型号常见默认支持 802.11k/v；其完整 802.11k/v/r 是 NetSphere / FTTR 自家体系，不跨品牌开放；
- 混搭时双方都能用 802.11k/v 协同，但 802.11r 缺位会退回完整重关联，走动切换偶尔会顿一下；DAWN 也只管得到刷本固件的节点；
- 注意关闭品牌路由器的 DHCP/NAT，否则双层 NAT 会影响漫游和跨段访问。

## 6. 常见问题（中文）

**部分手机走动时断一下再连上**
个别终端对 802.11r 兼容不佳，可单独关闭 802.11r（保留 k/v + DAWN）：

```sh
uci set wireless.default_radio0.ieee80211r='0'
uci set wireless.default_radio1.ieee80211r='0'
uci commit wireless
wifi reload
```

**DAWN 页面看不到其他 AP**
确认各节点在同一二层、LAN 防火墙放行 UDP 5353 与 TCP 1026、各节点均已开启 dawn（`/etc/init.d/dawn enabled`）。

**加密方式不一致导致切换卡住**
所有 AP 必须统一 WPA2-PSK/AES；不要一边 WPA3-SAE、一边 WPA2，也不要一边 WPA2/WPA3 混合。

**想回到纯 offload 版**
刷回 `rtl9617c-immortalwrt-offload-*` 或 `rtl9617c-openwrt-offload-*` 对应固件即可；本版未改动任何分区布局或硬件卸载机制。
