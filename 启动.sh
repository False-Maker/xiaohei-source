#!/bin/bash
# 启动小黑：听和说（Docker）+ 大脑 + 电脑助手。重复运行没关系。
# 大脑在云上时（brain/config.json 里有 brain_url），这台电脑上只开电脑助手。
cd "$(dirname "$0")"
mkdir -p logs; rm -f data/停着
cloud=$(python3 -I -c 'import json; print(json.load(open("brain/config.json")).get("brain_url") or "")')
running() { pgrep -f "[.]venv/bin/python $1" >/dev/null; }

if [ -z "$cloud" ]; then
  if ! docker info >/dev/null 2>&1; then echo "Docker 没开，先打开 Docker Desktop 再运行。"; exit 1; fi
  (cd server && docker compose up -d) || exit 1
  # caffeinate：小黑开着时 Mac 不自动睡眠（合上盖子仍会睡）
  running brain.py || (cd brain; nohup caffeinate -i .venv/bin/python brain.py >> ../logs/brain.log 2>&1 &)
fi
running helper.py || (cd brain; nohup .venv/bin/python helper.py >> ../logs/helper.log 2>&1 &)

for _ in $(seq 40); do  # 电脑助手连上了大脑，这个才会通
  curl -sf --noproxy '*' -m 1 http://127.0.0.1:8010/status >/dev/null && { echo "小黑已就绪。日志在 logs/ 里：brain.log 是大脑，helper.log 是电脑助手"; exit 0; }
  sleep 0.5
done
echo "没起来，看日志："; [ -z "$cloud" ] && tail -5 logs/brain.log; tail -5 logs/helper.log; exit 1
