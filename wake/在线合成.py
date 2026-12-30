#!/usr/bin/env python3
"""微软在线语音 + Mac 自带的声音。只把“小黑”这类词发给微软，不发录音。用法：.venv/bin/python 在线合成.py [每个嗓音几遍]"""
import os, asyncio, random, subprocess, sys, tempfile
from pathlib import Path
import numpy as np, soundfile as sf
from 合成 import CALLS, NEAR, CHAT, HERE
def save(kind, src, who, i, text, path):
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True).stdout
    x = np.frombuffer(pcm, dtype="<f4")
    if len(x) < 1600: return 0
    on = np.flatnonzero(np.abs(x) > 0.03 * np.abs(x).max()); x = x[max(0, on[0] - 800): on[-1] + 800]
    f = HERE / "声音" / kind / src / f"{who}-{i:02d}-{text.strip('！？')}.wav"; f.parent.mkdir(parents=True, exist_ok=True)
    sf.write(f, 0.7 * x / np.abs(x).max(), 16000, subtype="PCM_16"); return 1
async def main(times):
    import edge_tts
    r = random.Random(1); px = os.getenv("HTTPS_PROXY") or None; tmp = tempfile.mkdtemp(); gate = asyncio.Semaphore(4); n = [0, 0]
    voices = [v["ShortName"] for v in await edge_tts.list_voices(proxy=px) if v["ShortName"].startswith("zh-") and "HK" not in v["ShortName"]]
    jobs = [(k, v, i, t) for v in voices for i, (k, t) in enumerate([("喊", r.choice(CALLS)) for _ in range(times)] + [("混", w) for w in r.sample(NEAR, min(times, len(NEAR)))] + [("混", w) for w in r.sample(CHAT, min(times // 3 + 1, len(CHAT)))])]
    async def one(k, v, i, t):
        async with gate:
            p = f"{tmp}/{v}-{i}.mp3"
            try:
                await edge_tts.Communicate(t, v, rate=f"{r.randint(-25, 45):+d}%", pitch=f"{r.randint(-25, 25):+d}Hz", proxy=px).save(p); n[0] += save(k, "微软", v, i, t, p)
            except Exception as e: n[1] += 1; n.append(f"{type(e).__name__} {e}"[:80]) if len(n) < 4 else None
    await asyncio.gather(*(one(*j) for j in jobs)); print("微软", len(voices), "个嗓音，合成", n)
    vs = [l.split("  ")[0].strip() for l in subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout.splitlines() if "zh_CN" in l or "zh_TW" in l]; m = 0
    for v in vs:
        for i, (k, t) in enumerate([("喊", r.choice(CALLS)) for _ in range(times)] + [("混", w) for w in r.sample(NEAR, min(times, len(NEAR)))]):
            p = f"{tmp}/s.aiff"; subprocess.run(["say", "-v", v, "-r", str(r.randint(140, 280)), "-o", p, t.strip("！？")]); m += save(k, "Mac", v.split(" ")[0] + ("台" if "台" in v else ""), i, t, p)
    print("Mac", len(vs), "个嗓音，合成", m)
asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 20))
