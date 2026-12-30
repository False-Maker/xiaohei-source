#!/bin/bash
# 只生成缺少的本地文件，不安装服务、不接入账号。
set -euo pipefail
cd "$(dirname "$0")"
umask 077
mkdir -p data logs server/data server/models/SenseVoiceSmall
create() {
  if [ ! -e "$2" ] && [ ! -L "$2" ]; then cp -n "$1" "$2"; fi
}
create brain/config.example.json brain/config.json
create brain/others.example.json brain/others.json
create brain/persona.example.md brain/人设.md
create server/config.example.yaml server/data/.config.yaml
echo "本地文件已就绪。请按 README.md 配置模型、语音服务和授权范围。"
