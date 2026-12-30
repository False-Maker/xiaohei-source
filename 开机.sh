#!/bin/bash
# 登录后马上、以后每五分钟，系统叫它一次：电脑助手没开就开起来。自己用 ./停止.sh 停的不管，等 ./启动.sh。
#   ./开机.sh 装     登记到系统里，重复运行没关系
#   ./开机.sh 拆     不要了
# 借 Orca 的终端来开，不直接开：系统直接拉起来的程序没有“文稿、下载、桌面”的权限，一碰就卡在授权框上。
cd "$(dirname "$0")" || exit 1
name=org.example.xiaohei-helper; plist=~/Library/LaunchAgents/$name.plist
orca=/Applications/Orca.app/Contents/Resources/bin/orca

case "${1:-}" in
装)
  cat > "$plist" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$name</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$PWD/开机.sh</string></array>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>300</integer>
  <key>StandardOutPath</key><string>$PWD/logs/开机.log</string>
  <key>StandardErrorPath</key><string>$PWD/logs/开机.log</string>
</dict></plist>
P
  launchctl bootout "gui/$(id -u)/$name" 2>/dev/null
  launchctl bootstrap "gui/$(id -u)" "$plist" && echo "装好了：$plist"; exit;;
拆)
  launchctl bootout "gui/$(id -u)/$name" 2>/dev/null; rm -f "$plist"; echo "拆了"; exit;;
esac

[ -e data/停着 ] && exit 0
pgrep -f "[.]venv/bin/python helper.py" >/dev/null && exit 0
ready() { "$orca" status 2>/dev/null | grep -q "runtimeReachable: true"; }
echo "$(date '+%m-%d %H:%M:%S') 电脑助手没开，开起来"
ready || open -ga Orca
for _ in $(seq 60); do ready && break; sleep 2; done
cd brain && .venv/bin/python -c 'import asyncio, sys, agents; asyncio.run(agents.open_tab(sys.argv[1], "电脑助手", "./启动.sh; exit"))' "${PWD%/brain}" || echo "Orca 没开成终端，五分钟后再来"
