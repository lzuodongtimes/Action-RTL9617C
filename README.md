# Action--rtl9617c-OpenWrt

用 GitHub Actions 编译 **Realtek RTL9617C（Taurus）** 10G-PON 光猫固件，两条独立构建线，编完发布到本仓库 Release；每 6 小时巡检上游源码，有变动先同步镜像快照再自动编译。

## 两条构建线

| Workflow | 源码树 | 分支 | Release tag 前缀 |
| --- | --- | --- | --- |
| `build-openwrt.yml` | [lyq1996/rtl9617c-openwrt](https://github.com/lyq1996/rtl9617c-openwrt) | `refactor` | `rtl9617c-openwrt-` |
| `build-immortalwrt.yml` | [crysister/rtl9617c-immortalwrt](https://github.com/crysister/rtl9617c-immortalwrt) | `master` | `rtl9617c-immortalwrt-` |

两棵树都通过 feed 引入共享插件源 [crysister/rtl9617c-packages](https://github.com/crysister/rtl9617c-packages)（`main`，含 10 个 submodule）；巡检同时盯这个 feed，feed 变动会触发两条构建一起重编。

> 说明：`rtl9617c-packages` 是解耦的 LuCI/后端插件 feed 聚合仓，本身不能直接出固件；可编译的整机源码树是上面两棵。

## 源码镜像（快照兜底）

三棵上游源码在本仓库各存一份镜像快照 Release，资产为源码 tar.gz，正文记录 `upstream_sha`、镜像时间与状态：

| 镜像 Release | 资产 | 对应上游 |
| --- | --- | --- |
| `mirror-rtl9617c-openwrt` | `openwrt-src.tar.gz` | `lyq1996/rtl9617c-openwrt` @ `refactor` |
| `mirror-rtl9617c-immortalwrt` | `immortalwrt-src.tar.gz` | `crysister/rtl9617c-immortalwrt` @ `master` |
| `mirror-rtl9617c-packages` | `packages-src.tar.gz` | `crysister/rtl9617c-packages` @ `main`（submodule 一并落地） |

- **编译一律从本仓库快照解包**，主树与 feed 都不直连上游；快照保留浅 `.git`，版本信息可用。
- 巡检发现上游有更新时，先把最新提交打成新快照覆盖旧资产，再从快照编译。
- 上游不可达（含删库、网络中断）时**冻结在最后一次镜像快照**，不再触发新编译；已发布到 Releases 的固件产物不受影响。
- 官方 OpenWrt/ImmortalWrt feed 按固定 SHA 拉取，不在镜像范围内；`diy-part1.sh` 里的附加插件（homeproxy、zerotier LuCI、gecoosac）仍在线拉取。

## 自动巡检与触发

- `update-checker.yml`：cron `0 */6 * * *`（UTC，每 6 小时一次），也可手动 Run workflow。
- `git ls-remote` 取三棵上游最新 SHA，与镜像快照正文记录的 `upstream_sha` 比对：
  - OpenWrt 树变动 → 刷新快照后触发 `build-openwrt.yml`
  - ImmortalWrt 树变动 → 刷新快照后触发 `build-immortalwrt.yml`
  - packages feed 变动 → 刷新 feed 快照，两棵树都触发重编
- 任一上游不可达：对应快照标记 `frozen`，不再触发编译；上游恢复后下一轮巡检自动刷新。

## 手动触发

Actions 页面选对应 workflow → **Run workflow**：

- `profile`：机型，默认 `all`（全部机型）；也可下拉选单个机型。
- `profile_custom`：自定义机型，填了覆盖下拉选择。
- `upload_release`：是否发布到 Release（默认 `true`）。
- `reuse_toolchain`：是否复用工具链缓存（默认 `true`）。

### 支持机型

| profile | 型号 |
| --- | --- |
| `youhua_pt1500_h10_2p5g` | 友华 PT1500-H10（2.5G，含 FXS 电话口） |
| `youhua_pt1500_h01_2p5g` | 友华 PT1500-H01（2.5G，无电话口） |
| `youhua_pt1570_h10_cu_2p5g` | 友华 PT1570-H10-CU（2.5G） |
| `tianyi_tyfza1_2p5g` | 天邑 TYFZA1（2.5G） |
| `tianyi_tyfza1_4ge` | 天邑 TYFZA1（4GE） |
| `tianyi_tyfza1_2p5g_asic` | 天邑 TYFZA1（2.5G ASIC） |
| `tianyi_tyfza1_4ge_asic` | 天邑 TYFZA1（4GE ASIC） |
| `tianyi_tyfca1_2p5g` | 天邑 TYFCA1（2.5G，仅 ImmortalWrt 树） |
| `youhua_pt1570_r10_4ge` | 友华 PT1570-R10（4GE） |
| `all` | 全部机型 |

机型专属包（FXS、rtw89 Wi-Fi、WFO 等）由上游 `target/linux/rtl9617c/image/Makefile` 的 `DEVICE_PACKAGES` 按机型自动并入。

## 目录说明

| 路径 | 作用 |
| --- | --- |
| `.github/workflows/build-openwrt.yml` | OpenWrt 树固件编译 + Release（从快照解包） |
| `.github/workflows/build-immortalwrt.yml` | ImmortalWrt 树固件编译 + Release（从快照解包） |
| `.github/workflows/update-checker.yml` | 6 小时巡检、刷新镜像快照、变动触发编译 |
| `.github/actions/build-env/action.yml` | 编译环境依赖（apt + Rust musl target + LLVM） |
| `.github/scripts/toolchain-fingerprint.sh` | 工具链缓存指纹（两条构建共用） |
| `.github/required-packages.txt` | defconfig 后必须生效 / 必须禁用的包校验清单 |
| `configs/rtl9617c.config` | 基准配置（原生套件 + 中文 LuCI + 附加插件） |
| `configs/release.config` | 追加的网络增强包（BBR / cake / tproxy / wireguard 等） |
| `diy-part1.sh` | feeds update 前拉取官方 feed 缺的插件 |
| `diy-part2.sh` | 配置加载后设定默认时区等 |

## 产物

- Actions Artifact：`OpenWrt_firmware_<机型>_<时间>` / `ImmortalWrt_firmware_<机型>_<时间>`。
- Release：`sysupgrade.itb` / `-recovery.itb`，tag 带日期时间；默认只保留最新 3 个固件 Release（镜像快照 Release 不在清理范围）。
