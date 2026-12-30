#!/bin/bash
cd "$(dirname "$0")"
touch data/停着   # 自己停的，开机.sh 就别再拉起来；启动.sh 会划掉
stop() {   # -a：夜里收工是助手自己叫的这个脚本，不带它会跳过上级进程，停不掉助手。Mac 的 pkill 不认 -a，所以先找编号
  local pids; pids=$(pgrep -a -f "^[.]venv/bin/python $1") || return
  kill -TERM $pids
  for _ in $(seq 40); do pgrep -a -f "^[.]venv/bin/python $1" >/dev/null || break; sleep 0.25; done
  pgrep -a -f "^[.]venv/bin/python $1" >/dev/null && echo "$2没停下来，请看 logs/" || echo "$2已停"
}
stop helper.py 电脑助手
stop brain.py 大脑
[ "$1" = 只停大脑 ] || (cd server && docker compose stop)
