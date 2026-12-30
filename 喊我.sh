#!/bin/bash
# 让小黑主动开口。用法：./喊我.sh "编译完了"
[ -n "$1" ] || { echo '用法：./喊我.sh "要说的话"'; exit 1; }
python3 -I - "$*" <<'P'
import json, sys, urllib.request as u
r = u.Request("http://127.0.0.1:8010/notify", json.dumps({"text": sys.argv[1]}).encode(), {"Content-Type": "application/json"})
try:
    d = json.load(u.build_opener(u.ProxyHandler({})).open(r, timeout=30))
    if d.get("quiet"):
        print("现在是安静时段，只显示在屏幕上，不出声。")
    else:
        print("小黑几秒内会说。" if d["online"] else "机器人不在线，等它上线后会说。")
except OSError as e:
    sys.exit(f"没喊成：{e}。小黑启动了吗？")
P
