#!/bin/bash
# 不用喊名字，直接叫醒小黑（约 3 秒内应一声“在呢”）。快捷键 Control+Option+Command+H 调的就是它。
r=$(curl -s --noproxy '*' -m 5 -X POST -H 'Content-Type: application/json' -d '{"name":"chat.start"}' http://127.0.0.1:8010/command) \
  || { echo "没连上小黑的程序，先运行 ./启动.sh"; exit 1; }
case "$r" in *'"ok"'*) echo "叫了，等它应声。";; *) echo "小黑不在线。"; exit 1;; esac
