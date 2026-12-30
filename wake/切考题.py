#!/usr/bin/env python3
"""从 录音/*.raw 里切出主角色的喊声当考题，存到 考题/。只考，不拿去训练。"""
import sys; from pathlib import Path
import numpy as np, soundfile as sf; from scipy.signal import butter, lfilter
H = Path(__file__).parent; out = H / "考题"; out.mkdir(exist_ok=True); b, a = butter(2, 120 / 8000, "high")
for stem in sys.argv[1:]:
    x = np.frombuffer((H / "录音" / f"{stem}.raw").read_bytes(), dtype="<i4") / 4096; y = np.clip(lfilter(b, a, x - x.mean()), -32767, 32767)
    sf.write(out / f"{stem}.wav", y.astype(np.int16), 16000)
    e = np.sqrt((y[: len(y) // 800 * 800].reshape(-1, 800) ** 2).mean(1)); print(stem, "每 0.05 秒", " ".join(str(int(v)) for v in e))
