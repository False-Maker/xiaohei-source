#!/usr/bin/env python3
"""把 录音/*.raw 里像喊声的地方全找出来。用法：.venv/bin/python 看声.py 模型.tflite 段名…"""
import sys; from pathlib import Path
import numpy as np; from scipy.signal import butter, lfilter
from microwakeword.inference import Model
H = Path(__file__).parent; m = Model(sys.argv[1], stride=3); b, a = butter(4, [250 / 8000, 3500 / 8000], "band"); hb, ha = butter(2, 120 / 8000, "high")
for k in sys.argv[2:]:
    x = np.frombuffer((H / "录音" / f"{k}.raw").read_bytes(), dtype="<i4") / 4096; x = x - x.mean(); y = lfilter(b, a, x); e = np.sqrt((y[: len(y) // 800 * 800].reshape(-1, 800) ** 2).mean(1)); fl = np.sort(e[4:])[len(e) // 4]
    m.model.reset_all_variables(); h = np.clip(lfilter(hb, ha, x), -32767, 32767).astype(np.int16); p = np.convolve(np.array(m.predict_clip(np.concatenate([h, h[-8000:]]), step_ms=10)), np.ones(5) / 5, "valid"); hit = []
    for i in np.flatnonzero(p > 0.5):
        t = (i + 5) * 0.03
        if not hit or t - hit[-1][0] > 0.9: hit.append([round(t, 1), 0])
        hit[-1][1] = max(hit[-1][1], round(float(p[i]), 2))
    seg = []; on = None
    for i, v in enumerate(list(e[4:]) + [0]):
        if v > fl * 2 and on is None: on = i
        if v <= fl * 2 and on is not None:
            if i - on >= 3: seg.append((round((on + 4) / 20, 2), round((i - on) / 20, 2), int(e[on + 4:i + 4].max())))
            on = None
    print(k, "底", int(fl), "峰", int(np.abs(x).max()), "\n   响的", seg, "\n   四版", hit, flush=True)
