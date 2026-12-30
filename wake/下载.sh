#!/bin/bash
# ./下载.sh 小     开工必需的，一个一个下（办公室网慢）
# ./下载.sh 大     约 12G 的闲聊和杂音，连着家里 Wi-Fi 时再跑
# 全部直连国内镜像，不走代理；断了重跑会接着下
cd "$(dirname "$0")"; mkdir -p dl tts neg
unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY
H=https://hf-mirror.com
get(){ [ -f "$1.ok" ] && return 0; curl -sfL --retry 5 --retry-delay 3 -C - -o "$1" "$2"; c=$?; if [ $c = 0 ] || [ $c = 33 ]; then touch "$1.ok"; else echo "没下成 $c $1"; return 1; fi; }
model(){ mkdir -p "tts/$2"
  curl -sL "$H/api/models/$1/tree/main?recursive=1" | python3 -c "
import json,sys
for a in json.load(sys.stdin):
    if a['type']=='file': print(a['path'])" | while read -r f; do mkdir -p "tts/$2/$(dirname "$f")"; get "tts/$2/$f" "$H/$1/resolve/main/$f"; done; echo "好了 $2"; }
feat(){ get dl/$1.zip $H/datasets/kahrendt/microwakeword/resolve/main/$1.zip && unzip -qo dl/$1.zip -d neg && echo "好了 $1"; }
fleurs(){ get dl/fleurs_$1.tar.gz $H/datasets/google/fleurs/resolve/main/data/cmn_hans_cn/audio/$1.tar.gz && mkdir -p dl/fleurs && tar -xzf dl/fleurs_$1.tar.gz -C dl/fleurs && echo "好了 fleurs $1"; }
case "$1" in
  小) model csukuangfj/vits-zh-hf-fanchen-C fanchen; fleurs dev; feat dinner_party_eval; model csukuangfj/kokoro-multi-lang-v1_1 kokoro;;
  大) fleurs test; feat dinner_party; feat no_speech; feat speech; model csukuangfj/vits-zh-hf-theresa theresa
      get dl/thchs30.tgz https://openslr.magicdatatech.com/resources/18/data_thchs30.tgz && tar -xzf dl/thchs30.tgz -C dl && echo "好了 thchs30";;
  *) echo "用法：./下载.sh 小|大";;
esac
