#!/bin/bash
# ./听写验.sh 每类最多几个(0=全部) [只看哪些目录…]    断网、限 3 核，不占满电脑
cd "$(dirname "$0")"
# Mac 重启后 Docker 不一定开着：没开就开起来，最多等一分钟
docker info >/dev/null 2>&1 || { open -ga OrbStack; for _ in $(seq 30); do docker info >/dev/null 2>&1 && break; sleep 2; done; }
docker run --rm --cpus 3 -e OMP_NUM_THREADS=3 --network none -v "$PWD/../server/models/SenseVoiceSmall/model.pt:/opt/xiaozhi-esp32-server/models/SenseVoiceSmall/model.pt:ro" \
  -v "$PWD/声音:/r" -v "$PWD/听写验.py:/a.py:ro" --entrypoint python ghcr.nju.edu.cn/xinnan-tech/xiaozhi-esp32-server:server_latest /a.py "$@" 2>&1 | grep -E "RESULT|^[A-Za-z]*Error"
