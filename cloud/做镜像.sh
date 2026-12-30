#!/bin/bash
# 在这台 Mac 上做好云上要用的镜像。国内服务器拉 Docker Hub 常拉不动，所以做好了传过去。
#   ./做镜像.sh [amd64|arm64]     服务器一般是 amd64；arm64 是在 Mac 上试跑用的
set -euo pipefail
cd "$(dirname "$0")"
arch=${1:-amd64}
claude=$(claude --version | cut -d' ' -f1)   # 跟这台 Mac 上用的是同一版
docker build --platform "linux/$arch" --build-arg "CLAUDE=$claude" \
  --build-arg HTTP_PROXY="${XIAOHEI_DOCKER_PROXY:-}" --build-arg HTTPS_PROXY="${XIAOHEI_DOCKER_PROXY:-}" \
  -t "xiaohei-brain:$arch" .
