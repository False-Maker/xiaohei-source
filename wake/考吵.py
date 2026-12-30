#!/usr/bin/env python3
"""吵的时候考试，几个模型比着看。用法：.venv/bin/python 考吵.py 模型/五版-best.tflite 模型/六版-best.tflite …
喊声两份，都没拿来教过：考题/ 里的样本，和 攒的/分班.json 里“考”的那一半。背景两种，也没教过：旁边有人说话（人声底考/），屋里真录到的杂音（攒的/不准 的一半）。
每格是认出几声；最后看同样的门槛下一小时乱应几次。"""
import re, sys; from pathlib import Path
import numpy as np, soundfile as sf
from microwakeword.inference import Model
import 特征 as t
import json
H = t.H; TH = (0.5, 0.7, 0.8, 0.9, 0.95)
labels = json.loads((H / "labels.json").read_text())
OLD = labels["test"] | labels.get("extra", {})
Q = sf.read(next(iter(sorted((H / "底噪").glob("*.wav")))), dtype="int16")[0].astype(float); rms = lambda x: np.sqrt((x ** 2).mean())
TALK = [sf.read(f, dtype="int16")[0].astype(float) for f in sorted((H / "人声底考").glob("*.wav"))]; ROOM = t.rooms()[1]
def shouts():
    """一声一段：前面 2 秒底噪，再是喊声。返回（声音，喊声从哪到哪，喊声多响）。"""
    out = {"独立测试集": [], "它自己存的，没教过的": []}
    for k, w in OLD.items():
        x = sf.read(H / "考题" / f"{k}.wav", dtype="int16")[0].astype(float)
        for s in w: out["独立测试集"].append(x[max(0, int((s - 0.15) * 16000)): int((s + 0.75) * 16000)])
    for k in t.mine()["考"]:
        x = np.fromfile(H / "攒的" / "真" / f"{k}.pcm", dtype="<i2"); s, e = t.word(x); out["它自己存的，没教过的"].append(x[max(0, int((s - 0.1) * 16000)): int((e + 0.05) * 16000)].astype(float))
    return out
def score(m, x):
    m.model.reset_all_variables(); return np.convolve(np.array(m.predict_clip(np.clip(x, -32767, 32767).astype(np.int16), step_ms=10)), np.ones(5) / 5, "valid")
def main(models):
    S = shouts()
    for f in models:
        m = Model(f, stride=3); print(f"\n== {Path(f).name}　　门槛", *(f"{int(v * 100):>4}" for v in TH), flush=True)
        for title, xs in S.items():
            for name, bank, gap in (("安静", None, 0), ("有人说话，喊声比它响 10 分贝", TALK, 10), ("有人说话，响 5 分贝", TALK, 5), ("有人说话，一样响", TALK, 0), ("屋里真杂音，响 5 分贝", ROOM, 5)):
                n = [0] * len(TH); total = 0
                for i, x in enumerate(xs):
                    for j in range(1 if bank is None else 3):
                        y = np.concatenate([Q[:32000], x, Q[-8000:]])
                        if bank is not None: b = np.roll(np.resize(bank[(i * 3 + j) % len(bank)], len(y)), 7919 * (i + j)); y = y + b * rms(x) / max(1, rms(b)) / 10 ** (gap / 20)
                        p = score(m, y); at = np.arange(len(p)) * 0.03 + 0.15; top = p[(at > 2.1) & (at < 2.4 + len(x) / 16000)].max(); total += 1
                        for h, v in enumerate(TH): n[h] += top > v
                print(f"{title}，{name}", *(f"{100 * v // total:>3}%" for v in n), flush=True)
        for title, kind, names in (("它自己存的真喊，第六版以后，原样放", "真", sorted(p.stem for p in (H / "攒的" / "真").glob("*.pcm") if p.stem not in t.mine()["教"] + t.mine()["考"])), ("电视、旁人说话，没教过的那半，乱应", "乱应", t.wrong()["乱应考"])):
            top = [score(m, np.concatenate([Q[:32000], np.fromfile(H / "攒的" / kind / f"{k}.pcm", dtype="<i2")]))[60:].max() for k in names if (H / "攒的" / kind / f"{k}.pcm").exists()]
            print(f"{title}（{len(top)} 段）", *(f"{sum(p > v for p in top):>4}" for v in TH), flush=True)
        long = np.concatenate(TALK); q = score(m, long); fs = sorted((H / "dl/fleurs").rglob("*.wav")); import random; random.Random(0).shuffle(fs); r = np.concatenate([sf.read(f, dtype="int16")[0] for f in fs[len(fs) * 85 // 100:]]).astype(float); q2 = score(m, r)
        def times(p, v):
            n, last = 0, -99
            for i in np.flatnonzero(p > v):
                if i - last > 33: n += 1
                last = i
            return n
        print(f"乱应：几个人同时说话 {len(long) / 960000:.0f} 分钟", *(f"{times(q, v):>4}" for v in TH)); print(f"乱应：一个人说话 {len(r) / 960000:.0f} 分钟", *(f"{times(q2, v):>4}" for v in TH), flush=True)
if __name__ == "__main__": main(sys.argv[1:])
