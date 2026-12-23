#!/bin/bash
#
# DIY script part 2（.config 加载之后运行，cwd = openwrt 根目录）
#   1) 默认时区 Asia/Shanghai (CST-8)
#   2) 若带了 files/www/iptv.m3u8 则校验（本仓库默认不带）
#   3) 隐藏 系统 → 插件（admin/system/plugins）内置 Plugins 菜单
#   4) 对齐 luci-app-wol 与 luci-base 的 HostHints 前端 API
#
# 在线软件源保持上游默认（含 luci 源），“软件包”页可在线搜索安装界面插件；
# 常用 LuCI 应用已随钉点源码同源编译进固件（见 configs/rtl9617c.config 第 7 节），
# 以降低在线滚动源与镜像底座版本错位的概率。
#
# 除下面这几项，其余保持上游默认：不改 LAN 地址、不改主机名、不改主题、不加版本后缀。
set -euo pipefail
echo "=========================================="
echo "默认值定制：时区 (diy-part2.sh)"
echo "=========================================="

CFG="package/base-files/files/bin/config_generate"
if [ -f "$CFG" ]; then
  sed -i "s/option timezone.*/option timezone 'CST-8'/" "$CFG"
  sed -i "s/option zonename.*/option zonename 'Asia\/Shanghai'/" "$CFG"
  echo "✅ config_generate 默认时区 -> CST-8 / Asia/Shanghai"
else
  echo "::warning::未找到 $CFG，跳过默认值修改"
fi

# ---------------------------------------------------------------
# 隐藏 系统 → 插件（admin/system/plugins，上游 luci-mod-system 内置
# “Plugins”页）：该页在本固件没有注册任何插件，在实机上还会卡在
# “加载视图中…”。从 luci feed 的 menu.d 里删掉该条目，侧边栏不再显示；
# 安装/卸载软件包仍走“软件包”页，不受影响。
# ---------------------------------------------------------------
PLUGIN_MENU_KEY="admin/system/plugins"
MENU_FILES="$(grep -rl --include='*.json' "$PLUGIN_MENU_KEY" feeds package 2>/dev/null || true)"
if [ -n "$MENU_FILES" ]; then
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    python3 - "$f" "$PLUGIN_MENU_KEY" <<'PY'
import json, sys
path, key = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8") as fh:
    data = json.load(fh)
if key in data:
    del data[key]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent="\t")
        fh.write("\n")
    print(f"✅ 已移除菜单条目 {key}: {path}")
else:
    print(f"ℹ️ {path} 不含 {key}，跳过")
PY
  done <<< "$MENU_FILES"
else
  echo "ℹ️ 未找到定义 $PLUGIN_MENU_KEY 的 menu.d 文件（上游结构可能已变）"
fi

# ---------------------------------------------------------------
# luci-app-wol 前端 API 对齐：新版 wol.js 的 load() 调
# network.fetchHostHints()，若同一份 luci feed 的 luci-base 里
# network.js 还没提供该方法，实机打开“服务 → 网络唤醒”会直接报
# TypeError: network.fetchHostHints is not a function。
# 只在“调用方有、base 无”时把调用回退成 getHostHints()；
# 两边都新（base 已有 fetchHostHints）则不动，不阻碍以后跟随上游。
# ---------------------------------------------------------------
WOL_JS="feeds/luci/applications/luci-app-wol/htdocs/luci-static/resources/view/wol.js"
NET_JS="feeds/luci/modules/luci-base/htdocs/luci-static/resources/network.js"
if [ -f "$WOL_JS" ] && [ -f "$NET_JS" ]; then
  if grep -q 'network\.fetchHostHints(' "$WOL_JS" && ! grep -q 'fetchHostHints' "$NET_JS"; then
    sed -i 's/network\.fetchHostHints()/network.getHostHints()/g' "$WOL_JS"
    echo "✅ luci-app-wol: fetchHostHints -> getHostHints（luci-base 无该 API）"
  else
    echo "ℹ️ luci-app-wol / luci-base 的 HostHints API 已一致，跳过"
  fi
else
  echo "ℹ️ 未找到 wol.js 或 network.js，跳过 HostHints 对齐"
fi

IPTV="files/www/iptv.m3u8"
if [ -f "$IPTV" ]; then
  if head -n 1 "$IPTV" | grep -q '^#EXTM3U'; then
    echo "✅ IPTV 列表已带入: /www/iptv.m3u8 ($(grep -c '^#EXTINF' "$IPTV") 个频道, $(wc -c < "$IPTV") 字节)"
  else
    echo "::error::$IPTV 首行不是 #EXTM3U，文件可能损坏"
    exit 1
  fi
else
  echo "ℹ️ files/www/iptv.m3u8 不存在，固件不含 IPTV 列表"
fi

echo "=========================================="
echo "diy-part2.sh 完成"
echo "=========================================="
