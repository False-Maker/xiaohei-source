#!/bin/bash
# 在 Mac 上跑固件里那份 ear.cc，不用刷机就知道它跟 Python 那份一不一样。
# 用法：./试固件.sh [门槛] [再听还要几成] 段.pcm…（16000Hz、16 位、单声道）。头一次要下两个乐鑫的组件，版本跟 firmware/patch.py 里的一样
set -euo pipefail
H=$(cd "$(dirname "$0")" && pwd); W=$H/dl/试固件; mkdir -p "$W"
get() { [ -d "$W/$2" ] || { curl -sfL -m 120 "https://components-file.espressif.com/components/$1" -o "$W/$2.zip"; mkdir "$W/$2"; unzip -q "$W/$2.zip" -d "$W/$2"; rm "$W/$2.zip"; }; }
get espressif/esp-tflite-micro/1.4.4/espressif__esp-tflite-micro-v1.4.4.zip tflm
get esphome/esp-micro-speech-features/1.2.3/esphome__esp-micro-speech-features-v1.2.3.zip msf
M=$W/tflm/tensorflow/lite
INC="-I$W/tflm -I$W/tflm/third_party/flatbuffers/include -I$W/tflm/third_party/gemmlowp -I$W/tflm/third_party/ruy -I$W/tflm/third_party/kissfft -I$W/msf/include -I$W/msf/src"
FLAGS="-O2 -w -DTF_LITE_STATIC_MEMORY -DTF_LITE_DISABLE_X86_NEON -DNDEBUG"
if [ ! -f "$W/lib.a" ]; then
  rm -rf "$W/o"; mkdir "$W/o"
  { ls "$W"/msf/src/*.c
    ls "$M"/micro/*.cc "$M"/micro/arena_allocator/*.cc "$M"/micro/memory_planner/*.cc "$M"/micro/tflite_bridge/*.cc "$M"/core/c/*.cc "$M"/core/api/*.cc "$M"/kernels/internal/*.cc "$M"/kernels/internal/reference/*.cc "$M"/kernels/kernel_util.cc "$M"/kernels/internal/*/portable_*.cc "$M"/micro/kernels/*.cc "$M"/micro/kernels/internal/*.cc "$M"/micro/kernels/internal/reference/*.cc 2>/dev/null || true   # 有的目录这个版本没有
  } | sort -u | grep -vE "_test|test_helper|mock_|fake_|/esp|recording_|detection_postprocess|hexdump" > "$W/list"
  export FLAGS INC W
  xargs -P 8 -n 1 sh -c 'case $1 in *.cc) c="clang++ -std=c++17";; *) c=clang;; esac; $c $FLAGS $INC -c "$1" -o "$W/o/$(echo "$1" | md5 -q).o" 2>/dev/null || echo "没编过（多半用不上）：$1" >&2' _ < "$W/list"
  ar rcs "$W/lib.a" "$W"/o/*.o
fi
clang++ -std=c++17 $FLAGS $INC -I"$H/../firmware/xiaohei-bot" "$H/试固件.cc" "$H/../firmware/xiaohei-bot/ear.cc" "$W/lib.a" -o "$W/试固件"
"$W/试固件" "$@"
