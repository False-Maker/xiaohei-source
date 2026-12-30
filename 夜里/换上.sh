#!/bin/bash
# 夜里改过电脑助手，收工以后由 brain/night.py 叫：重启它。起不来就换回开工前的那份，再起一次。
#   ./换上.sh 备份目录
cd "$(dirname "$0")/.." || exit 1
back=${1:?"要写备份目录"}
port=$(python3 -I -c 'import json; print(json.load(open("brain/config.json"))["helper_port"])')
note=data/助手/夜里/没换上

who() { lsof -nP -ti "tcp:$port" -sTCP:LISTEN; }   # 正开着的是哪个进程

up() {  # 没连上大脑也算起来了，那是另一回事；要连着十秒都在
  ./停止.sh 只停大脑; ./启动.sh
  for _ in 1 2 3 4 5; do
    [ "$(curl -s --noproxy '*' -m 5 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/status")" = 000 ] && return 1
    sleep 2
  done
}

{
  echo "== $(date '+%m-%d %H:%M:%S') 换上"
  was=$(who)
  up && { [ "$(who)" != "$was" ] || echo "电脑助手没停下来，还是原来那版在跑，得手动重启一次。" > "$note"; exit 0; }
  rsync -a --exclude .venv --exclude __pycache__ brain/ "$back/没起来的brain/"
  # 只退它自己动过的（它收工前写在“动过”里），别的窗口那会儿改的不碰；没写就整份退
  if [ -s "$back/动过" ]; then
    while read -r f; do if [ -e "$back/$f" ]; then cp "$back/$f" "$f"; else rm -f -- "./$f"; fi; done < "$back/动过"
  else
    cp -R "$back/brain/." brain/ && cp "$back/xiaohei" xiaohei
  fi
  up && echo "电脑助手的新版起不来，已经换回开工前那版。没起来的那份在 $back/没起来的brain。" > "$note"
} >> logs/夜里.log 2>&1
