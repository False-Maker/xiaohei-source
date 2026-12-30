#!/usr/bin/env python3
"""从真人闲聊里切出一小截一小截的话，当“安静之后突然有人说话”的反例。只切训练用的那 7 成，考试的不碰。→ 声音/混/真人/"""
import random; from pathlib import Path
import numpy as np, soundfile as sf
H = Path(__file__).parent; out = H / "声音/混/真人"; out.mkdir(parents=True, exist_ok=True)
fs = sorted((H / "dl/fleurs").rglob("*.wav")); random.Random(0).shuffle(fs); r = random.Random(5); n = 0   # 洗牌的种子和 特征.py 一样
for i, f in enumerate(fs[: len(fs) * 7 // 10]):
    x = sf.read(f, dtype="float32")[0]; e = np.sqrt((x[: len(x) // 160 * 160].reshape(-1, 160) ** 2).mean(1)); top = np.percentile(e, 95)
    on = [k for k in range(8, len(e) - 40) if e[k - 6: k].max() < 0.12 * top and e[k + 2: k + 8].mean() > 0.25 * top] or [r.randrange(len(e) - 40)]
    for j in range(9):
        k = r.choice(on) if j < 6 else r.randrange(max(1, len(e) - 40)); y = x[max(0, k - 4) * 160:][: int(r.uniform(0.3, 1.8) * 16000)].copy()
        if len(y) < 4800 or np.abs(y).max() < 1e-3: continue
        y[-160:] *= np.linspace(1, 0, 160); sf.write(out / f"{i:03d}-{j:02d}-闲聊.wav", 0.7 * y / np.abs(y).max(), 16000, subtype="PCM_16"); n += 1
print("切了", n, "截")
