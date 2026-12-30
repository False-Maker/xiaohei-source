#!/bin/bash
# 开着小助手，它退了就再拉起来。重复运行没关系。停掉：./run.sh stop
# ./run.sh boot：Windows 开了机、还没人登录时计划任务 xiaohei-boot 这么叫它。这么起来的开不了窗口、叫不动桌面上的程序，等有人登录了就让位给登录后起来的那个
cd "$(dirname "$0")" || exit 1
mkdir -p data
if [ "${1:-}" = stop ]; then
  [ -f data/pid ] && kill "$(cat data/pid)" 2>/dev/null
  for _ in $(seq 40); do flock -n data/lock true && { echo "停了"; exit 0; }; sleep 0.25; done
  echo "没停下来，看 data/log.txt"; exit 1
fi
[ "${1:-}" != boot ] || touch data/boot.txt   # 那个计划任务最近一回叫动我是什么时候
exec 9>data/lock
if ! flock -n 9; then
  [ "${1:-}" = boot ] || [ ! -f data/没登录 ] || touch data/让位   # 有人登录了，占着的是没登录时起来的：叫它手上没活就让开（pc.py 的 give_way）
  exit 0
fi
rm -f data/没登录 data/让位
[ "${1:-}" != boot ] || { touch data/没登录; echo "$(date '+%m-%d %H:%M:%S') 开了机还没人登录，先顶着，代理 ${https_proxy:-没读到}" >> data/log.txt; }
echo $$ > data/pid
trap 'kill "$child" 2>/dev/null; wait "$child"; exit 0' TERM INT HUP
while :; do
  [ "$(stat -c %s data/log.txt 2>/dev/null || echo 0)" -gt 5000000 ] && mv data/log.txt data/log.old.txt
  venv/bin/python pc.py >> data/log.txt 2>&1 9>&- & child=$!
  wait "$child"
  if [ -f data/让位 ]; then
    rm -f data/没登录 data/让位
    flock -u 9
    /mnt/c/Windows/System32/schtasks.exe /Run /TN xiaohei < /dev/null > /dev/null 2>&1   # 登录着的那个计划任务，叫它马上来接，不等下一个五分钟
    exit 0
  fi
  sleep 5 9>&- & child=$!
  wait "$child"
done
