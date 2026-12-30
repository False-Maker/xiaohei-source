#!/bin/bash
# 接上（或换掉）主角色手机上的 Bark：微信发不出去时推到手机上，点开云上那一页就能回。
#   ./手机.sh root@1.2.3.4 https://api.day.app/xxxx/     接上，印出进那一页的口令，再推一条试试
#   ./手机.sh root@1.2.3.4 关                            关掉，那一页也跟着没了
set -euo pipefail
target=${1:?"用法：./手机.sh root@服务器地址 Bark链接"}; link=${2:?"把 Bark 首页那条链接带上，或者写“关”"}
f=/opt/xiaohei/data/手机.json
if [ "$link" = 关 ]; then ssh "$target" "rm -f $f"; echo "关了。"; exit 0; fi
[[ "$link" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9_-]{8,}(/.*)?$ ]] || { echo "这不像 Bark 的链接：应该是 https://api.day.app/一串字母数字/"; exit 1; }
word=$(python3 -I -c 'import secrets; print("-".join("".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(4)) for _ in range(3)))')
printf '{"bark": "%s", "word": "%s", "seen": []}' "$link" "$word" | ssh "$target" "umask 077; cat > $f.new && chown 1000:1000 $f.new && mv $f.new $f"
key=$(python3 -I -c 'import sys; from urllib.parse import urlsplit; print(urlsplit(sys.argv[1]).path.strip("/").split("/")[0])' "$link"); host=$(python3 -I -c 'import sys; from urllib.parse import urlsplit; print(urlsplit(sys.argv[1]).netloc)' "$link")
printf '{"device_key": "%s", "title": "小黑", "body": "接上了。微信发不出去的时候，我从这儿叫你。", "group": "小黑", "url": "https://%s:9443/me"}' "$key" "${target#*@}" | ssh "$target" "curl -s -m 15 -H 'Content-Type: application/json' --data-binary @- https://$host/push"
echo; echo "口令：$word"
