#!/bin/bash
# 让小黑换个大脑用。先用 部署.sh 装好云上那台，小黑也得先刷上会连云的固件。
#   ./切换.sh 上云 root@1.2.3.4     小黑和电脑都改连云上，家里的大脑停掉
#   ./切换.sh 回家 root@1.2.3.4     搬回来，云上的待办、提醒、记事本一起带回来
# 上云时以家里的数据为准，回家时以云上的为准；两边原来的都先留一份在 备份/ 里。
set -euo pipefail
cd "$(dirname "$0")/.."
PORT=9443 root=/opt/xiaohei
to=${1:-}; target=${2:-}; ip=${target#*@}
[[ "$to" =~ ^(上云|回家)$ && -n "$target" ]] || { sed -n 2,5p "$0"; exit 1; }
SSH="ssh ${SSH_OPTS:-} -o ConnectTimeout=15"
KEEP=(待办.json 提醒.json 记忆.md 认识的人.md 机器人.txt 工作状态.json 网站.json 互派.json 记事本 记事)
save="备份/$(date +%m%d-%H%M)-${to}前"

api() { curl -s --noproxy '*' -m 35 "http://127.0.0.1:8010/$1" "${@:2}"; }
robot() {  # 小黑在线就打印它连的是不是云（0 或 1），不在线什么都不打印
  api status | python3 -I -c '
import json, sys
try: ds = json.load(sys.stdin)["devices"].values()
except Exception: ds = []
for d in ds:
    if d["last_poll_seconds_ago"] is not None and d["last_poll_seconds_ago"] < 30: print(d["health"].get("cloud", "旧固件"))' | head -1
}
setting() {  # 改 brain/config.json 里连哪个大脑；不给地址就是用家里的
  python3 -I - "${1:-}" <<'P'
import json, sys
from pathlib import Path
f = Path("brain/config.json"); c = json.loads(f.read_text(encoding="utf-8"))
for k in ("brain_url", "brain_cert"): c.pop(k, None)
if sys.argv[1]: c |= {"brain_url": sys.argv[1], "brain_cert": "../cloud/certs/ca.crt"}
t = f.with_suffix(".tmp"); t.write_text(json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"); t.replace(f)
P
}
tell_robot() {  # 地址 口令：都空着就是回家
  python3 -I -c 'import json, sys; print(json.dumps({"name": "cloud.config", "args": {"url": sys.argv[1], "token": sys.argv[2]}}))' "$1" "$2" \
    | api command -H 'Content-Type: application/json' --data-binary @- | grep -q '"ok"'
}
wait_robot() {
  for _ in $(seq 40); do [ "$(robot)" = "$1" ] && return 0; sleep 3; done
  return 1
}

if [ "$to" = 上云 ]; then
  $SSH "$target" "cd $root/cloud && docker compose up -d" >/dev/null 2>&1 || true   # 上次回家时把它停了
  for _ in $(seq 15); do
    code=$(curl -s --noproxy '*' --cacert cloud/certs/ca.crt -m 10 -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $(cat data/机器人口令.txt)" "https://$ip:$PORT/ota/" || true)
    [ "$code" = 200 ] && break; sleep 2
  done
  [ "$code" = 200 ] || { echo "云上那台没通（${code}），没切。先看 部署.sh"; exit 1; }
  now=$(robot)
  [ "$now" = 0 ] || { echo "没切：小黑$([ -z "$now" ] && echo 不在线 || { [ "$now" = 1 ] && echo 已经设成连云了 || echo 还是旧固件，不会连云; })"; exit 1; }
  mkdir -p "$save"; for f in "${KEEP[@]}"; do [ -e "data/$f" ] && cp -R "data/$f" "$save/"; done
  cp brain/config.json "$save/"
  (cd "$save" && COPYFILE_DISABLE=1 tar --no-mac-metadata --no-xattrs --exclude config.json -cf - .) | $SSH "$target" \
    "set -e; cd $root/cloud; docker compose stop -t 15 brain; tar -xf - -C ../data; chown -R 1000:1000 ../data; docker compose up -d brain" 2>/dev/null
  tell_robot "https://$ip:$PORT" "$(cat data/机器人口令.txt)" || { echo "没叫动小黑，没切"; exit 1; }
  sleep 8  # 等它来取走这条指令
  setting "wss://$ip:$PORT/helper"
  ./停止.sh; ./启动.sh
  wait_robot 1 && echo "切好了，小黑连上云了" || { echo "两分钟了小黑还没连上云。退回来就跑：./切换.sh 回家 $target"; exit 1; }
else
  tell_robot "" "" && sleep 8 || echo "没叫到小黑（它不在线，或者云断了）。云断了的话它会自己找家里的；要是云还通，等它上线再跑一遍"
  mkdir -p "$save"; for f in "${KEEP[@]}"; do [ -e "data/$f" ] && cp -R "data/$f" "$save/"; done
  cp brain/config.json "$save/"
  ./停止.sh
  if $SSH "$target" "cd $root/cloud && docker compose stop -t 15 brain >/dev/null 2>&1; cd ../data && tar -cf - $(printf "'%s' " "${KEEP[@]}") 2>/dev/null" > "$save/云上的.tar" || [ -s "$save/云上的.tar" ]; then
    tar -xf "$save/云上的.tar" -C data; echo "云上的数据搬回来了"
  else
    echo "云上连不上，用的是家里上次的数据"
  fi
  setting
  ./启动.sh
  for _ in $(seq 40); do
    case "$(robot)" in
      0) echo "回来了，小黑连着家里的"; exit 0;;
      1) tell_robot "" "" || true; sleep 8;;  # 云断了它自己摸回来的，告诉它以后别再找云了
    esac
    sleep 3
  done
  echo "小黑还没连上来：给它断一下电"
fi
