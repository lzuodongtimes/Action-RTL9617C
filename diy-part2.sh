#!/bin/bash
#
# DIY script part 2（.config 加载之后运行，cwd = openwrt 根目录）
#   1) 默认时区 Asia/Shanghai (CST-8)
#   2) 若带了 files/www/iptv.m3u8 则校验（本仓库默认不带）
#
# 除下面这两项，其余保持上游默认：不改 LAN 地址、不改主机名、不改主题、不加版本后缀。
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
