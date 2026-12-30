#!/bin/bash
# 给Win小黑（Windows 的 WSL）打安装包，放在 pc/xiaohei-pc.zip。装好以后它自己更新：改了程序跑一遍 部署.sh 就行，不用再来这儿。
#   ./Win安装包.sh root@1.2.3.4            第一次装、重装、换电脑：带一个只能用一次的新口令，已经装着的要用这个包重装才连得上
#   ./Win安装包.sh root@1.2.3.4 旧口令     装过、口令还在，只换程序
set -euo pipefail
cd "$(dirname "$0")/.."
PORT=9443 root=/opt/xiaohei
target=${1:?"用法：./Win安装包.sh root@服务器地址 [旧口令]"}; ip=${target#*@}
umask 077
word=用已经换好的
if [ "${2:-}" != 旧口令 ]; then
  word=once-$(python3 -I -c 'import secrets; print(secrets.token_urlsafe(32))')
  printf '%s\n' "$word" | ssh ${SSH_OPTS:-} -o ConnectTimeout=15 "$target" "set -e; umask 077; cat > $root/data/另一台口令.txt; chown 1000:1000 $root/data/另一台口令.txt"
fi
tmp=$(mktemp -d); trap 'rm -r "$tmp"' EXIT
python3 -I cloud/打包.py "$tmp"
python3 -I - "$tmp/pc-bundle.zip" "$word" "wss://$ip:$PORT/helper" <<'P'
import hashlib, json, sys, zipfile
from pathlib import Path
src, word, url = sys.argv[1:]
out = Path("pc/xiaohei-pc.zip"); out.unlink(missing_ok=True)
with zipfile.ZipFile(src) as a, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for n in a.namelist(): z.writestr(f"xiaohei-pc/{n}", a.read(n))
    z.writestr("xiaohei-pc/version", hashlib.sha256(Path(src).read_bytes()).hexdigest() + "\n")
    z.writestr("xiaohei-pc/setup.json", json.dumps({"brain_url": url, "brain_cert": "ca.crt", "word": word, "port": 18010}, indent=2))
print(f"{out.resolve()}，{out.stat().st_size // 1024} KB")
P
