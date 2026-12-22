#!/bin/bash
#
# DIY script part 1（feeds update 之前运行，cwd = openwrt 根目录）
# 拉取官方 feed 里缺界面/本体的附加插件；上游已自带时自动跳过防撞车。
#
set -o pipefail
echo "=========================================="
echo "拉取可选插件 (diy-part1.sh - RTL9617C)"
echo "=========================================="

# ---------------------------------------------------------------
# 目标板名归一（2026-12-22）
# 上游 crysister/rtl9617c-immortalwrt 在 commit d9d9316 里把
# target/linux/rtl9617c 改名为 target/linux/taurus，同时 BOARD 改成 taurus。
# 本流水线的 .config、机型白名单、Release 命名都按 rtl9617c 组织；若沿用
# taurus，workflow 写入的 CONFIG_TARGET_rtl9617c 会成为未知符号，
# make defconfig 回落到默认 target（mediatek/filogic），连带把
# DEPENDS 里带 @TARGET_rtl9617c 的原生包（rtl9617c-pon-control、
# rtl9617c-pe-offload、luci-app-rtl9617c-pon/-pe/-qos-v2）全部丢弃，
# 最终在「校验关键包」一步失败。
# feed 侧已按 @(TARGET_taurus||TARGET_rtl9617c) 双兼容，因此这里在树内
# 把目录与 BOARD 统一回 rtl9617c；OpenWrt 主树本来就叫 rtl9617c，不受影响。
# ---------------------------------------------------------------
LEGACY_TARGET="target/linux/rtl9617c"
RENAMED_TARGET="target/linux/taurus"
if [ -d "$RENAMED_TARGET" ] && [ ! -d "$LEGACY_TARGET" ]; then
  mv "$RENAMED_TARGET" "$LEGACY_TARGET"
  sed -i 's/^BOARD:=taurus$/BOARD:=rtl9617c/' "$LEGACY_TARGET/Makefile"
  if grep -q '^BOARD:=rtl9617c$' "$LEGACY_TARGET/Makefile"; then
    echo "✅ 已将 target/linux/taurus 归一为 rtl9617c（BOARD:=rtl9617c）"
  else
    echo "::error::$LEGACY_TARGET/Makefile 里 BOARD 未改成 rtl9617c，上游结构可能又变了"
    exit 1
  fi
  # 目标目录内部若残留 TARGET_taurus 引用，一并改为 TARGET_rtl9617c
  for f in $(grep -rl 'TARGET_taurus' "$LEGACY_TARGET" 2>/dev/null); do
    sed -i 's/TARGET_taurus/TARGET_rtl9617c/g' "$f"
    echo "   ↳ 已替换 TARGET_taurus -> TARGET_rtl9617c: $f"
  done
elif [ -d "$LEGACY_TARGET" ]; then
  echo "ℹ️ 目标目录本就是 rtl9617c，跳过归一"
else
  echo "::error::target/linux 下既没有 rtl9617c 也没有 taurus，上游目标名可能又变了"
  exit 1
fi

# 修正上游 image/Makefile 里的包名拼写：conntrack-tools 并不存在，
# 只产出 conntrack / conntrackd；PER_DEVICE_ROOTFS=y 下会让 apk 组装 rootfs 报缺包。
IMG_MK="target/linux/rtl9617c/image/Makefile"
if [ -f "$IMG_MK" ] && grep -qw 'conntrack-tools' "$IMG_MK"; then
  sed -i 's/\bconntrack-tools\b/conntrack/g' "$IMG_MK"
  echo "✅ 已修正 $IMG_MK 中的 conntrack-tools -> conntrack"
fi

PKG_DIR="package/custom"
mkdir -p "$PKG_DIR"
clone() {  # clone <url> <dir> [branch]
  local url="$1" dir="$2" br="$3"
  [ -d "$dir" ] && { echo "已存在，跳过: $dir"; return 0; }
  echo "--- git clone $url -> $dir ---"
  if [ -n "$br" ]; then
    git clone --depth 1 -b "$br" "$url" "$dir" 2>&1 | tail -3
  else
    git clone --depth 1 "$url" "$dir" 2>&1 | tail -3
  fi
  [ -d "$dir" ] && { echo "✅ 克隆成功: $dir"; return 0; }
  echo "::error::克隆失败: $url"
  return 1
}

# 2026-12-19 按需求移除四个插件（homeproxy / frp / 集客AC控制器 / zerotier）：
# 对应源码不再拉取；frpc 来自 rtl9617c feed，靠 .config 关闭即可。
ADD_GECOOSAC=false
ADD_HOMEPROXY=false
ADD_ZEROTIER_LUCI=false
USES_IMMORTAL_LUCI=false
if [ -f feeds.conf.default ] && grep -qi 'immortalwrt/luci' feeds.conf.default; then
  USES_IMMORTAL_LUCI=true
  echo "ℹ️ 检测到上游 feeds 使用 immortalwrt/luci（自带 homeproxy / zerotier LuCI）"
fi

# homeproxy（immortalwrt/homeproxy：UI + 守护进程，依赖 sing-box-tiny）
if [ "$ADD_HOMEPROXY" = "true" ]; then
  if [ "$USES_IMMORTAL_LUCI" = "true" ]; then
    echo "⏭️ 跳过 clone homeproxy（immortalwrt/luci feed 已自带）"
  else
    if ! clone https://github.com/immortalwrt/homeproxy "$PKG_DIR/luci-app-homeproxy" master; then
      echo "::error::luci-app-homeproxy 拉取失败，后续 defconfig 会静默剔除该包"
      exit 1
    fi
    [ -f "$PKG_DIR/luci-app-homeproxy/Makefile" ] || { echo "::error::$PKG_DIR/luci-app-homeproxy/Makefile 不存在"; exit 1; }
    rm -rf "$PKG_DIR/luci-app-homeproxy/.git"
    echo "✅ 已就绪: luci-app-homeproxy"
  fi
fi

# luci-app-zerotier（官方 OpenWrt luci 无此包，从 immortalwrt/luci 稀疏拉取）
if [ "$ADD_ZEROTIER_LUCI" = "true" ]; then
  if [ "$USES_IMMORTAL_LUCI" = "true" ]; then
    echo "⏭️ 跳过 clone luci-app-zerotier（immortalwrt/luci feed 已自带）"
  else
    ZT_TMP="$(mktemp -d)/immortal-luci"
    if git clone --depth 1 --filter=blob:none --sparse -b master https://github.com/immortalwrt/luci "$ZT_TMP" 2>&1 | tail -3 \
       && git -C "$ZT_TMP" sparse-checkout set applications/luci-app-zerotier \
       && [ -f "$ZT_TMP/applications/luci-app-zerotier/Makefile" ]; then
      rm -rf "$PKG_DIR/luci-app-zerotier"
      cp -r "$ZT_TMP/applications/luci-app-zerotier" "$PKG_DIR/luci-app-zerotier"
      sed -i 's|include \./\.\./luci\.mk|include $(TOPDIR)/feeds/luci/luci.mk|' "$PKG_DIR/luci-app-zerotier/Makefile"
      if grep -q '\.\./\.\./luci\.mk' "$PKG_DIR/luci-app-zerotier/Makefile"; then
        echo "::error::luci-app-zerotier Makefile 里的 ../../luci.mk 替换失败"
        exit 1
      fi
      echo "✅ 已就绪: luci-app-zerotier（luci.mk 路径已修正）"
    else
      echo "::error::luci-app-zerotier 拉取失败"
      rm -rf "$ZT_TMP"
      exit 1
    fi
    rm -rf "$ZT_TMP"
  fi
fi

# gecoosac（集客 AC 控制器，laipeng668 的 JS 增强版）
if [ "$ADD_GECOOSAC" = "true" ]; then
  GECO_TMP="$(mktemp -d)/gecoosac"
  if clone https://github.com/laipeng668/luci-app-gecoosac "$GECO_TMP" main \
     && [ -f "$GECO_TMP/gecoosac/Makefile" ] \
     && [ -f "$GECO_TMP/luci-app-gecoosac/Makefile" ] \
     && [ -f "$GECO_TMP/LICENSE" ]; then
    rm -rf "$PKG_DIR/gecoosac" "$PKG_DIR/luci-app-gecoosac"
    cp -r "$GECO_TMP/gecoosac" "$PKG_DIR/"
    cp -r "$GECO_TMP/luci-app-gecoosac" "$PKG_DIR/"
    cp -f "$GECO_TMP/LICENSE" "$PKG_DIR/gecoosac/LICENSE"
    sed -i 's|\.\./LICENSE|$(CURDIR)/LICENSE|' "$PKG_DIR/gecoosac/Makefile"
    if grep -q '\.\./LICENSE' "$PKG_DIR/gecoosac/Makefile"; then
      echo "::error::gecoosac Makefile 里的 ../LICENSE 没替换成功，上游结构可能变了"
      exit 1
    fi
    echo "   gecoosac 版本: $(grep -m1 '^PKG_VERSION' "$PKG_DIR/gecoosac/Makefile" 2>/dev/null)"
  else
    echo "::error::gecoosac 拉取失败或仓库结构变化（需要 gecoosac/ 与 luci-app-gecoosac/ 两个子目录）"
    exit 1
  fi
  rm -rf "$GECO_TMP"
fi

# 校验：默认开启的插件必须拉到，否则 defconfig 会静默剔除
if [ "$ADD_GECOOSAC" = "true" ]; then
  for d in gecoosac luci-app-gecoosac; do
    [ -f "$PKG_DIR/$d/Makefile" ] || { echo "::error::$d 未拉到，config 里的 =y 会被 defconfig 剔除"; exit 1; }
  done
fi
if [ "$USES_IMMORTAL_LUCI" != "true" ]; then
  if [ "$ADD_HOMEPROXY" = "true" ] && [ ! -f "$PKG_DIR/luci-app-homeproxy/Makefile" ]; then
    echo "::error::luci-app-homeproxy 未拉到"; exit 1
  fi
  if [ "$ADD_ZEROTIER_LUCI" = "true" ] && [ ! -f "$PKG_DIR/luci-app-zerotier/Makefile" ]; then
    echo "::error::luci-app-zerotier 未拉到"; exit 1
  fi
fi

# ---------------------------------------------------------------
# 修复 OpenWrt 编译失败：rtl9617c-pon-control 的 OMCI Rust 静态库
# （error[E0463]: can't find crate for `core`，target aarch64-unknown-linux-musl）。
#
# OpenWrt 主树会顺带构建 tools/rust host 工具链，在
# staging_dir/host/bin 落下一套只含 host 目标的 cargo/rustc；feed
# Makefile 的 cargo 探测顺序把 staging host cargo 排在 rustup cargo
# 之前，于是选中了这套缺 musl 目标 std 的工具链。Build/Compile 里的
# `rustup target add` 只写 rustup 工具链 sysroot，补不到 staging host
# rustc 的 sysroot，故仍报 E0463。这里把探测顺序改为：优先 rustup
# cargo（$HOME/.cargo/bin，build-env 已装好 musl target std），再回退
# staging host cargo；与 ImmortalWrt 侧的成功路径一致。
# ---------------------------------------------------------------
PON_CTRL_MK="/workdir/packages-src/rtl9617c-pon-control/Makefile"
if [ -f "$PON_CTRL_MK" ]; then
  PON_CONTENT="$(cat "$PON_CTRL_MK")"
  PON_OLD='$(STAGING_DIR_HOSTPKG)/bin/cargo $(STAGING_DIR_HOST)/bin/cargo $(HOME)/.cargo/bin/cargo'
  PON_NEW='$(HOME)/.cargo/bin/cargo $(STAGING_DIR_HOSTPKG)/bin/cargo $(STAGING_DIR_HOST)/bin/cargo'
  if [[ "$PON_CONTENT" == *"$PON_OLD"* ]]; then
    PON_CONTENT="${PON_CONTENT//$PON_OLD/$PON_NEW}"
    printf '%s\n' "$PON_CONTENT" > "$PON_CTRL_MK"
    echo "✅ pon-control Makefile：cargo 探测顺序已改为 rustup(\$HOME/.cargo/bin) 优先"
  else
    echo "ℹ️ pon-control Makefile 探测顺序结构有变或已调整，跳过"
  fi
else
  echo "::warning::$PON_CTRL_MK 不存在，跳过 Rust cargo 顺序调整"
fi

echo "=========================================="
echo "diy-part1.sh 完成"
echo "=========================================="
