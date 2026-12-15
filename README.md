# Action--rtl9617c-OpenWrt

用 GitHub Actions 编译 **Realtek RTL9617C（Taurus）** 10G-PON 光猫固件，两条独立构建线，编完发布到本仓库 Release；每 6 小时巡检上游源码，有变动立即自动编译。

## 两条构建线

| Workflow | 源码树 | 分支 | Release tag 前缀 |
| --- | --- | --- | --- |
| `build-openwrt.yml` | [lyq1996/rtl9617c-openwrt](https://github.com/lyq1996/rtl9617c-openwrt) | `refactor` | `rtl9617c-openwrt-` |
| `build-immortalwrt.yml` | [crysister/rtl9617c-immortalwrt](https://github.com/crysister/rtl9617c-immortalwrt) | `master` | `rtl9617c-immortalwrt-` |

两棵树都通过 feed 引入共享插件源 [crysister/rtl9617c-packages](https://github.com/crysister/rtl9617c-packages)（`main`）；巡检同时盯这个 feed，feed 变动会触发两条构建一起重编。

> 说明：`rtl9617c-packages` 是解耦的 LuCI/后端插件 feed 聚合仓，本身不能直接出固件；可编译的整机源码树是上面两棵。

## 自动巡检与触发

- `update-checker.yml`：cron `0 */6 * * *`（UTC，每 6 小时一次）。
- 用 `git ls-remote` 取三棵上游最新 SHA，与 `.ci/upstream-state.json` 里的记录比对：
  - OpenWrt 树变动 → 触发 `build-openwrt.yml`
  - ImmortalWrt 树变动 → 触发 `build-immortalwrt.yml`
  - packages feed 变动 → 两条构建都触发
- 每次触发前，编译 workflow 都会**全新 clone 上游最新提交**（不沿用旧源码缓存），编译完把新 SHA 回写到状态文件。

## 手动触发

Actions 页面选对应 workflow → **Run workflow**：

- `profile`：机型，默认 `youhua_pt1500_h10_2p5g`；`all` = 全部机型。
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
| `.github/workflows/build-openwrt.yml` | OpenWrt 树固件编译 + Release |
| `.github/workflows/build-immortalwrt.yml` | ImmortalWrt 树固件编译 + Release |
| `.github/workflows/update-checker.yml` | 6 小时巡检，变动触发编译 |
| `.github/actions/build-env/action.yml` | 编译环境依赖（apt + Rust musl target + LLVM） |
| `.github/scripts/toolchain-fingerprint.sh` | 工具链缓存指纹（两条构建共用） |
| `.github/required-packages.txt` | defconfig 后必须生效 / 必须禁用的包校验清单 |
| `configs/rtl9617c.config` | 基准配置（原生套件 + 中文 LuCI + 附加插件） |
| `configs/release.config` | 追加的网络增强包（BBR / cake / tproxy / wireguard 等） |
| `diy-part1.sh` | feeds update 前拉取官方 feed 缺的插件 |
| `diy-part2.sh` | 配置加载后设定默认时区等 |
| `.ci/upstream-state.json` | 巡检记录的上次已构建 SHA |

## 产物

- Actions Artifact：`OpenWrt_firmware_<机型>_<时间>` / `ImmortalWrt_firmware_<机型>_<时间>`。
- Release：`sysupgrade.itb` / `-recovery.itb`，tag 带日期时间；默认只保留最新 3 个 Release。
