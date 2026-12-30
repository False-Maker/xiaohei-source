#!/bin/bash
# 给主控板刷机。用数据线接上主控板再运行。
#   ./刷机.sh 备份      把板子里现有的固件完整存下来（第一次必须先做）
#   ./刷机.sh 刷        刷入小黑固件（保留 Wi-Fi 设置）
#   ./刷机.sh 还原      刷回第一次备份的原机固件
#   ./刷机.sh 日志      看板子运行时的输出，Ctrl+C 退出
set -euo pipefail
cd "$(dirname "$0")"
PORT=$(ls /dev/cu.usbmodem* /dev/cu.usbserial* /dev/cu.wchusbserial* 2>/dev/null | head -1 || true)
[ -n "$PORT" ] || { echo "没找到主控板。换一根能传数据的线，或者换板子上另一个 Type-C 口再试。"; exit 1; }
echo "主控板在 $PORT"
esp() { uvx --from 'esptool>=5,<6' esptool --chip esp32s3 --port "$PORT" --baud 921600 "$@"; }
FIRST=backup/原机固件.bin
case "${1:-}" in
  备份)
    mkdir -p backup
    [ -e "$FIRST" ] && { echo "已经备份过：firmware/$FIRST，不覆盖。"; exit 0; }
    esp read-flash 0 0x1000000 backup/tmp.bin
    [ "$(stat -f %z backup/tmp.bin)" = 16777216 ] || { echo "备份大小不对，没有保存。"; exit 1; }
    mv backup/tmp.bin "$FIRST"; shasum -a 256 "$FIRST" | tee backup/sha256.txt; echo "备份好了：firmware/$FIRST" ;;
  刷)
    [ -e "$FIRST" ] || { echo "还没备份原机固件，先运行：./刷机.sh 备份"; exit 1; }
    [ -e out/flash_args ] || { echo "还没编译，先运行：./build.sh"; exit 1; }
    cd out && esp write-flash "@flash_args" && echo "刷好了，板子会自己重启。" ;;
  还原)
    [ -e "$FIRST" ] || { echo "没有原机备份。"; exit 1; }
    shasum -a 256 -c backup/sha256.txt && esp write-flash 0 "$FIRST" && echo "已还原成卖家的固件。" ;;
  日志) uvx --from pyserial pyserial-miniterm "$PORT" 115200 ;;
  *) sed -n '2,7p' "$0"; exit 1 ;;
esac
