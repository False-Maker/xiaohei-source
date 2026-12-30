#!/bin/bash
# 把小黑的大脑装到云上那台，或者更新它。只装，不切换：小黑和电脑还连着家里的，切换看 切换.sh。
#   ./部署.sh root@1.2.3.4            第一次装、以后更新都用它
#   ./部署.sh root@1.2.3.4 马上       不等他说完话，现在就换
#   ./部署.sh 打包 目录 地址          只把要传的东西放到一个目录里，不碰服务器
# 传上去的：程序、待办、提醒、记得的事、记事本、豆包的 Key。云上聊天的 secrets.env 单独保留，不从 Mac 带。
# 不传的：聊天原话、录音、电脑里那个小黑的对话和记忆、根证书的私钥。
set -euo pipefail
cd "$(dirname "$0")/.."
PORT=9443

pack() {  # 目录 地址
  local to=$1 ip=$2
  umask 077
  mkdir -p "$to"/{brain,cloud/certs,server/data,data,firmware/out}
  openssl x509 -in cloud/certs/server.crt -noout -ext subjectAltName 2>/dev/null | grep -q "Address:$ip$" || ./cloud/证书.sh "$ip"
  rsync -a --delete --exclude .venv --exclude __pycache__ --exclude 'test_*' --exclude '人设-旧.md' brain/ "$to/brain/"
  python3 -I cloud/打包.py "$to/brain"   # Win小黑的小助手来取新版
  rsync -a --exclude __pycache__ server/xiaohei_llm server/xiaohei_asr server/xiaohei_tts "$to/server/"
  cp cloud/compose.yml cloud/nginx.conf "$to/cloud/"
  cp cloud/certs/server.crt cloud/certs/server.key "$to/cloud/certs/"
  chmod 644 "$to/cloud/nginx.conf"
  [ -f firmware/out/xiaozhi.bin ] && cp firmware/out/xiaozhi.bin "$to/firmware/out/"
  for f in .config.yaml doubao.key 画图.key 声音.json; do [ -f "server/data/$f" ] && cp "server/data/$f" "$to/server/data/"; done
  for f in 待办.json 提醒.json 记忆.md 认识的人.md 机器人.txt 连线口令.txt 机器人口令.txt 工作状态.json 网站.json 记事本 记事; do [ -e "data/$f" ] && cp -R "data/$f" "$to/data/"; done
  python3 -I - "$to" "https://$ip:$PORT" <<'P'
import json, sys
from pathlib import Path
to, public = Path(sys.argv[1]), sys.argv[2]
(to / "cloud/config.json").write_text(json.dumps({"cloud": True, "behind_proxy": True, "proxy": "", "public": public}, indent=2))
P
  find "$to" -name '._*' -delete
  chmod 755 "$to"
}

word() {  # 机器人口令：没有就先做一个，两边用同一个
  [ -f data/机器人口令.txt ] || (umask 077; python3 -I -c 'import secrets; print(secrets.token_urlsafe(32))' > data/机器人口令.txt)
}

if [ "${1:-}" = 打包 ]; then word; pack "$2" "$3"; exit 0; fi

target=${1:?"用法：./部署.sh root@服务器地址"}; ip=${target#*@}; root=/opt/xiaohei
word
SSH="ssh ${SSH_OPTS:-} -o ConnectTimeout=15 -o ServerAliveInterval=15"

echo "== 看看服务器"
arch=$($SSH "$target" "bash -s" <<'R'
set -e
[ "$(id -u)" = 0 ] || { echo "要用 root 登录" >&2; exit 1; }
. /etc/os-release; echo "系统 ${PRETTY_NAME}，内存 $(free -m | awk '/Mem/{print $2}')M，硬盘剩 $(df -h / | awk 'NR==2{print $4}')" >&2
if ! swapon --show | grep -q .; then fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile && echo "/swapfile none swap sw 0 0" >> /etc/fstab || true; fi
if ! docker compose version >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >&2; apt-get install -y -qq docker.io docker-compose-v2 rsync >/dev/null 2>&1; systemctl enable --now docker >&2
fi
[ -s /opt/xiaohei/cloud/secrets.env ] || { echo "请先在服务器上单独配置 /opt/xiaohei/cloud/secrets.env（聊天接口），不会拿电脑干活的 Key 顶上" >&2; exit 1; }
command -v rsync >/dev/null || apt-get install -y -qq rsync >/dev/null
docker compose version >&2
dpkg --print-architecture
R
)
echo "== 传镜像（已经有的不传）"
[ -n "$(docker images -q "xiaohei-brain:$arch")" ] || ./cloud/做镜像.sh "$arch"
docker image inspect "nginx-gate:$arch" >/dev/null 2>&1 || { docker pull -q --platform "linux/$arch" nginx:1.29-alpine; docker tag nginx:1.29-alpine "nginx-gate:$arch"; }
for image in "xiaohei-brain:$arch" "nginx-gate:$arch"; do
  id=$(docker image inspect -f '{{.Id}}' "$image")
  $SSH "$target" "grep -qs '$id' $root/images/${image//:/-}" && continue
  docker save --platform "linux/$arch" "$image" | gzip -1 | $SSH "$target" "gunzip | docker load && mkdir -p $root/images && echo '$id' > $root/images/${image//:/-}"
done

if [ "${2:-}" != 马上 ]; then   # 重启会掐断正说着的话、正在记的会议
  $SSH "$target" "bash -s" <<R || exit 1
f=$root/data/刚聊过的.json   # 每说完一句就存一次
for n in \$(seq 0 40); do
  if [ -e "$root/server/data/正在开会.json" ]; then
    why="小黑还在记会议"
    [ "\$n" = 0 ] && echo "小黑正在记会议，等散会再换"
  elif [ -e "\$f" ] && [ \$((\$(date +%s) - \$(stat -c %Y "\$f"))) -lt 90 ]; then
    why="他还在聊"
    [ "\$n" = 0 ] && echo "他正跟小黑说着话，等他停一分半再换"
  else
    exit 0
  fi
  [ "\$n" = 40 ] && break
  sleep 15
done
echo "等了十分钟，\${why}，没换。过会儿再跑，或者后面加“马上”。"; exit 1
R
fi
echo "== 传程序"
python3 -I cloud/查语法.py "$PWD/brain" "$arch" || { echo "没传，云上还是原来那版。"; exit 1; }
$SSH "$target" "cd $root 2>/dev/null && [ -d brain ] && rm -rf brain.prev && cp -a brain brain.prev || true"
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
pack "$tmp" "$ip"
echo "ARCH=$arch" > "$tmp/cloud/.env"
rsync -a --delete --exclude='/cloud/secrets.env' -e "$SSH" "$tmp/brain" "$tmp/cloud" "$target:$root/"
rsync -a -e "$SSH" "$tmp/server" "$tmp/firmware" "$target:$root/"
rsync -rlt --ignore-existing --omit-dir-times -e "$SSH" "$tmp/data" "$target:$root/"   # 云上已经有的不盖：装好以后以云上的为准。不用 -a：它连目录归谁都改，重启前那几秒大脑读不到记忆

echo "== 开起来"
$SSH "$target" "bash -s" <<R
set -e
cd $root/cloud
# 大脑在容器里用 1000 这个号：程序只能看，数据能改；Key 和证书只有 root 能看
cd $root; chown -R root:root brain cloud firmware server; chmod -R go-rwx cloud server data; chmod -R a+rX brain firmware
chmod 644 cloud/config.json cloud/nginx.conf; chown -R 1000:1000 data server/data; cd cloud
docker compose pull -q speech
docker compose up -d --remove-orphans
docker compose restart brain speech >/dev/null 2>&1   # 程序是挂进去的，改了要重启才算数
docker compose exec -T gate cat /etc/nginx/nginx.conf 2>/dev/null </dev/null | cmp -s - nginx.conf || docker compose restart gate >/dev/null 2>&1   # 入口的设置改了才动它。</dev/null 别去掉：不然它把这段脚本剩下的吞了
for _ in \$(seq 60); do
  if docker compose ps brain --format '{{.Status}}' | grep -q Restarting && [ -d ../brain.prev ]; then   # 新版起不来：换回上一版，别让小黑一直断着
    docker compose logs brain --tail 8; rm -rf ../brain; cp -a ../brain.prev ../brain; docker compose restart brain >/dev/null 2>&1
    echo "新版起不来，已经换回上一版。"; exit 1
  fi
  curl -sk -o /dev/null -w '%{http_code}' https://127.0.0.1:$PORT/ota/ | grep -q 403 && docker compose logs speech --since 5m 2>&1 | grep -q "Websocket地址\|websocket" && break
  sleep 2
done
docker compose ps --format 'table {{.Service}}\t{{.Status}}'
docker compose logs brain --tail 5
free -m | head -2
R
echo "== 从这台电脑连连看（口令对的该过，不对的该拒）"
for w in "$(cat data/机器人口令.txt)" 不对; do
  curl -s --noproxy '*' --cacert cloud/certs/ca.crt -m 10 -o /dev/null -w "%{http_code} 握手 %{time_appconnect} 秒，全程 %{time_total} 秒\n" -H "Authorization: Bearer $w" "https://$ip:$PORT/ota/" || echo "连不上：防火墙的 $PORT 开了没有？"
done
