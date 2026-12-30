#!/bin/bash
# 在临时目录准备固定版本的上游源码，所有本地改动来自本仓库。
set -euo pipefail
cd "$(dirname "$0")"
OUT=${1:-out}
case "$OUT" in out|out-*) ;; *) echo "输出目录请使用 out 或 out-名称" >&2; exit 2 ;; esac
[[ "$OUT" != */* ]] || exit 2
[ -f xiaohei-bot/ca.pem ] || ../cloud/证书.sh
rev=caf76ef1b4d2f449da0a525ee3cacde3b103c429
cache=$PWD/.upstream
if [ ! -d "$cache" ]; then git init --bare -q "$cache"; fi
if ! git -C "$cache" cat-file -e "$rev^{commit}" 2>/dev/null; then
  git -C "$cache" fetch --no-tags --depth=1 "${XIAOHEI_UPSTREAM:-https://github.com/78/xiaozhi-esp32.git}" "$rev"
fi
tmp=$(mktemp -d "$PWD/.build.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
export COPYFILE_DISABLE=1
if [ "$(uname -s)" = Darwin ]; then
    git -C "$cache" archive "$rev" | tar --no-mac-metadata --no-xattrs -xf - -C "$tmp"
else
    git -C "$cache" archive "$rev" | tar -xf - -C "$tmp"
fi
cp -R xiaohei-bot "$tmp/main/boards/xiaohei-bot"
python3 -I patch.py "$tmp"
if [ "${XIAOHEI_CHECK_ONLY:-0}" = 1 ]; then
  (cd "$tmp" && python3 scripts/build.py --list-boards | grep -F xiaohei-bot)
  exit
fi
mkdir -p "$OUT"
docker run --rm -v "$tmp:/src:ro" -v xiaohei-source-build:/work -v "$PWD/$OUT:/out" \
    -e HTTP_PROXY="${XIAOHEI_DOCKER_PROXY:-}" -e HTTPS_PROXY="${XIAOHEI_DOCKER_PROXY:-}" \
    espressif/idf:release-v6.1 bash -ec '
    cd /work
    # 仅在这个项目专用的构建卷里缓存依赖和构建结果。
    cp -R /src/. .
    python scripts/build.py xiaohei-bot --name xiaohei-bot --language zh-CN --wake-word nihaoxiaohei
    cd build
    python -m esptool --chip esp32s3 merge-bin -o /out/xiaohei.bin @flash_args
    awk "/^0x/ {print \$2}" flash_args | while read -r f; do install -D "$f" "/out/$f"; done
    cp flash_args /out/
    '
ls -la "$OUT"
