# 云上那台的大脑。只装环境，程序从旁边的 brain/ 挂进来，改程序不用重做镜像。
FROM node:24-bookworm-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
      python3 python3-venv ffmpeg fonts-wqy-zenhei tzdata ca-certificates procps >/dev/null \
    && rm -rf /var/lib/apt/lists/*
ARG CLAUDE=2.1.357
RUN npm install -g --no-fund --no-audit @anthropic-ai/claude-code@${CLAUDE} && npm cache clean --force && claude --version
RUN python3 -m venv /venv && /venv/bin/pip install -q --no-cache-dir aiohttp==3.14.5 edge-tts==7.4.2 pillow==13.0.0
ENV TZ=Asia/Shanghai PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/home/node \
    DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
USER node
WORKDIR /app/brain
CMD ["/venv/bin/python", "brain.py"]
